from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path

from mcp import Client

sys.path.insert(0, str(Path(__file__).resolve().parent))
from server import UI_RESOURCE_URI, build_server  # noqa: E402


def _write_fixture(tmp_path: Path) -> None:
    (tmp_path / "outputs").mkdir(parents=True)
    (tmp_path / "traces").mkdir(parents=True)

    output = {
        "schema_version": "day24-l3a-output-v2",
        "case_id": "L3A_MOCK_022",
        "assessment": {
            "primary_issue": "late_delivery_seller",
            "case_status": "action_required",
            "confidence": 0.92,
        },
        "affected_entities": {
            "order_ids": ["ord_1"],
            "item_ids": ["ord_1#1"],
            "seller_ids": ["seller_1"],
            "payment_references": [],
            "shipment_ids": ["shp_1"],
        },
        "root_cause_analysis": {
            "ranked_causes": [{"cause_code": "SELLER_LATE_CARRIER_HANDOFF", "rank": 1}],
            "responsible_parties": [{"party_type": "seller", "party_id": "seller_1"}],
        },
        "evidence_refs": [
            "ev_MOCK_linkedRef123456789012345678",
            "ev_MOCK_unlinkedRef9876543210987654",
        ],
        "data_conflicts": [
            {
                "field": "delivered_at",
                "sources": ["order", "shipment"],
                "selected_source": "shipment",
                "resolution_code": "AUTHORITATIVE_CARRIER_TRACKING",
            }
        ],
        "financial_resolution": {
            "currency": "BRL",
            "recommended_refund_brl": 32.65,
            "refund_lines": [
                {
                    "reason_code": "LATE_DELIVERY_FREIGHT_REFUND",
                    "amount_brl": 32.65,
                    "entity_id": "ord_1",
                }
            ],
        },
        "resolution_actions": ["REFUND_SHIPPING_FEE"],
    }
    (tmp_path / "outputs" / "L3A_MOCK_022.json").write_text(
        json.dumps(output), encoding="utf-8"
    )

    trace_events = [
        {
            "schema_version": "day24-trace-event-v1",
            "event_id": "evt_1234567890123456",
            "case_id": "L3A_MOCK_022",
            "event_type": "case_received",
            "occurred_at": "2026-12-10T10:00:00Z",
            "actor": "coordinator",
        },
        {
            "schema_version": "day24-trace-event-v1",
            "event_id": "evt_1234567890123457",
            "case_id": "L3A_MOCK_022",
            "event_type": "tool_result_consumed",
            "occurred_at": "2026-12-10T10:00:01Z",
            "actor": "shipment-agent",
            "tool_name": "get_shipment",
            "evidence_refs": ["ev_MOCK_linkedRef123456789012345678"],
        },
    ]
    (tmp_path / "traces" / "trace.jsonl").write_text(
        "\n".join(json.dumps(ev) for ev in trace_events) + "\n",
        encoding="utf-8",
    )


def test_tools_metadata_and_ui_resource(tmp_path: Path) -> None:
    _write_fixture(tmp_path)
    server = build_server(tmp_path)

    async def _run() -> None:
        async with Client(server) as client:
            tools_res = await client.list_tools()
            by_name = {tool.name: tool for tool in tools_res.tools}

            assert {"review_case", "flag_case", "list_cases", "list_flagged"} <= set(by_name)
            review_meta = by_name["review_case"].meta or {}
            assert review_meta["ui"]["resourceUri"] == UI_RESOURCE_URI

            flag_meta = by_name["flag_case"].meta or {}
            assert flag_meta["ui"]["visibility"] == ["app"]

            res = await client.read_resource(UI_RESOURCE_URI)
            assert len(res.contents) == 1
            item = res.contents[0]
            assert item.mime_type == "text/html;profile=mcp-app"
            assert "ui/initialize" in item.text
            assert "event.source !== window.parent" in item.text
            assert "innerHTML" not in item.text
            assert "cdn." not in item.text.lower()

    asyncio.run(_run())


def test_review_case_detects_unlinked_evidence(tmp_path: Path) -> None:
    _write_fixture(tmp_path)
    server = build_server(tmp_path)

    async def _run() -> None:
        async with Client(server) as client:
            res = await client.call_tool("review_case", {"case_id": "L3A_MOCK_022"})
            assert not res.is_error
            assert res.content and "L3A_MOCK_022" in res.content[0].text
            sc = res.structured_content
            assert sc["case_id"] == "L3A_MOCK_022"
            assert sc["unlinked_evidence_refs"] == ["ev_MOCK_unlinkedRef9876543210987654"]
            by_ref = {e["evidence_ref"]: e for e in sc["evidence_refs"]}
            assert by_ref["ev_MOCK_linkedRef123456789012345678"]["linked"] is True
            assert by_ref["ev_MOCK_linkedRef123456789012345678"]["actors"] == ["shipment-agent"]
            assert by_ref["ev_MOCK_unlinkedRef9876543210987654"]["linked"] is False
            assert by_ref["ev_MOCK_unlinkedRef9876543210987654"]["status"] == "không liên kết"

    asyncio.run(_run())


def test_rejects_path_traversal_and_bad_reason(tmp_path: Path) -> None:
    _write_fixture(tmp_path)
    server = build_server(tmp_path)

    async def _run() -> None:
        async with Client(server) as client:
            bad_review = await client.call_tool("review_case", {"case_id": "../secrets"})
            assert bad_review.is_error

            bad_flag_id = await client.call_tool(
                "flag_case", {"case_id": "../secrets", "reason_code": "DATA_CONFLICT_REVIEW"}
            )
            assert bad_flag_id.is_error

            bad_reason = await client.call_tool(
                "flag_case", {"case_id": "L3A_MOCK_022", "reason_code": "lowercase_bad"}
            )
            assert bad_reason.is_error

    asyncio.run(_run())


def test_flag_case_is_idempotent_and_readonly_on_outputs(tmp_path: Path) -> None:
    _write_fixture(tmp_path)
    output_before = (tmp_path / "outputs" / "L3A_MOCK_022.json").read_text(encoding="utf-8")
    server = build_server(tmp_path)

    async def _run() -> None:
        async with Client(server) as client:
            first = await client.call_tool(
                "flag_case",
                {"case_id": "L3A_MOCK_022", "reason_code": "DATA_CONFLICT_REVIEW"},
            )
            assert not first.is_error
            assert first.structured_content["already_flagged"] is False

            second = await client.call_tool(
                "flag_case",
                {"case_id": "L3A_MOCK_022", "reason_code": "DATA_CONFLICT_REVIEW"},
            )
            assert not second.is_error
            assert second.structured_content["already_flagged"] is True

            flags_lines = (tmp_path / "review" / "flags.jsonl").read_text(
                encoding="utf-8"
            ).splitlines()
            assert len(flags_lines) == 1

            listed = await client.call_tool("list_flagged", {})
            assert listed.structured_content["count"] == 1
            cases_res = await client.call_tool("list_cases", {})
            assert cases_res.structured_content["count"] == 1
            assert cases_res.structured_content["cases"][0]["flags"] == ["DATA_CONFLICT_REVIEW"]

    asyncio.run(_run())
    assert (tmp_path / "outputs" / "L3A_MOCK_022.json").read_text(encoding="utf-8") == output_before
