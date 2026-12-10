"""Bonus 1: MCP Apps server ``case-review`` for human-in-the-loop case review.

Read-only over ``outputs/`` and ``traces/``; writes operator flags only to ``review/flags.jsonl``.
Never touches Evidence Gateway or modifies ``outputs/``.
"""

from __future__ import annotations

import json
import re
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from mcp.server.apps import Apps
from mcp.server.mcpserver import MCPServer
from mcp.types import CallToolResult, TextContent

from student_agent.cases import CASE_ID_PATTERN

UI_RESOURCE_URI = "ui://case-review/review.html"
REASON_CODE_PATTERN = re.compile(r"^[A-Z][A-Z0-9_]{2,79}$")
UI_HTML_PATH = Path(__file__).with_name("review.html")


def _validate_case_id(case_id: str) -> str:
    if not isinstance(case_id, str) or not CASE_ID_PATTERN.fullmatch(case_id):
        raise ValueError(f"invalid case_id: {case_id!r}")
    return case_id


def _validate_reason_code(reason_code: str) -> str:
    if not isinstance(reason_code, str) or not REASON_CODE_PATTERN.fullmatch(reason_code):
        raise ValueError(
            f"invalid reason_code {reason_code!r}: must match {REASON_CODE_PATTERN.pattern}"
        )
    return reason_code


def _load_flags(flags_path: Path) -> list[dict[str, Any]]:
    if not flags_path.is_file():
        return []
    entries: list[dict[str, Any]] = []
    for line in flags_path.read_text(encoding="utf-8").splitlines():
        if line.strip():
            entries.append(json.loads(line))
    return entries


def _load_trace_for_case(trace_path: Path, case_id: str) -> list[dict[str, Any]]:
    if not trace_path.is_file():
        return []
    events: list[dict[str, Any]] = []
    for line in trace_path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        ev = json.loads(line)
        if ev.get("case_id") == case_id:
            events.append(ev)
    return events


def build_server(root: Path | None = None) -> MCPServer:
    """Create the ``case-review`` MCPServer bound to repository ``root``."""
    base = (root or Path.cwd()).resolve()
    outputs_dir = base / "outputs"
    trace_path = base / "traces" / "trace.jsonl"
    flags_path = base / "review" / "flags.jsonl"

    apps = Apps()
    apps.add_html_resource(
        UI_RESOURCE_URI,
        UI_HTML_PATH.read_text(encoding="utf-8"),
        name="case_review_ui",
        title="Case Review UI",
        description="Human-in-the-loop review panel for Day 24 case outputs and traces.",
        prefers_border=True,
    )

    @apps.tool(
        resource_uri=UI_RESOURCE_URI,
        name="review_case",
        title="Review Case",
        description="Inspect a case's conclusion, refund, trace timeline, and evidence linkage.",
    )
    def review_case(case_id: str) -> CallToolResult:
        cid = _validate_case_id(case_id)
        output_file = (outputs_dir / f"{cid}.json").resolve()
        if output_file.parent != outputs_dir.resolve() or not output_file.is_file():
            raise ValueError(f"output for case {cid} not found")

        output = json.loads(output_file.read_text(encoding="utf-8"))
        trace_events = _load_trace_for_case(trace_path, cid)

        # Map each evidence_ref to actors/tools that emitted tool_result_consumed for it.
        consumed_by: dict[str, list[str]] = {}
        consumed_tools: dict[str, list[str]] = {}
        for ev in trace_events:
            if ev.get("event_type") == "tool_result_consumed":
                actor = str(ev.get("actor") or "")
                tool_name = str(ev.get("tool_name") or "")
                for ref in ev.get("evidence_refs") or []:
                    consumed_by.setdefault(ref, [])
                    if actor and actor not in consumed_by[ref]:
                        consumed_by[ref].append(actor)
                    consumed_tools.setdefault(ref, [])
                    if tool_name and tool_name not in consumed_tools[ref]:
                        consumed_tools[ref].append(tool_name)

        evidence_details: list[dict[str, Any]] = []
        unlinked_refs: list[str] = []
        for ref in output.get("evidence_refs") or []:
            actors = consumed_by.get(ref, [])
            tools = consumed_tools.get(ref, [])
            linked = len(actors) > 0
            if not linked:
                unlinked_refs.append(ref)
            evidence_details.append(
                {
                    "evidence_ref": ref,
                    "linked": linked,
                    "actors": actors,
                    "tools": tools,
                    "status": ", ".join(actors) if linked else "không liên kết",
                }
            )

        timeline = [
            {
                "occurred_at": ev.get("occurred_at"),
                "actor": ev.get("actor"),
                "event_type": ev.get("event_type"),
                "target": ev.get("target"),
                "tool_name": ev.get("tool_name"),
                "decision_code": ev.get("decision_code"),
                "evidence_refs": ev.get("evidence_refs") or [],
            }
            for ev in trace_events
        ]

        case_flags = [f for f in _load_flags(flags_path) if f.get("case_id") == cid]
        assessment = output.get("assessment") or {}
        financial = output.get("financial_resolution") or {}
        parties = (output.get("root_cause_analysis") or {}).get("responsible_parties") or []
        conflicts = output.get("data_conflicts") or []

        structured = {
            "case_id": cid,
            "assessment": assessment,
            "financial_resolution": financial,
            "responsible_parties": parties,
            "data_conflicts": conflicts,
            "resolution_actions": output.get("resolution_actions") or [],
            "timeline": timeline,
            "evidence_refs": evidence_details,
            "unlinked_evidence_refs": unlinked_refs,
            "flags": case_flags,
        }

        summary = (
            f"Case {cid}: {assessment.get('primary_issue')} "
            f"({assessment.get('case_status')}, confidence={assessment.get('confidence')}), "
            f"refund=R$ {financial.get('recommended_refund_brl', 0):.2f}, "
            f"evidence={len(evidence_details)} ({len(unlinked_refs)} unlinked), "
            f"conflicts={len(conflicts)}, trace_events={len(timeline)}."
        )
        return CallToolResult(
            content=[TextContent(type="text", text=summary)],
            structuredContent=structured,
        )

    @apps.tool(
        resource_uri=UI_RESOURCE_URI,
        visibility=["app"],
        name="flag_case",
        title="Flag Case",
        description="Idempotently flag a case for operator review in review/flags.jsonl (UI-only).",
    )
    def flag_case(case_id: str, reason_code: str) -> CallToolResult:
        cid = _validate_case_id(case_id)
        reason = _validate_reason_code(reason_code)
        output_file = (outputs_dir / f"{cid}.json").resolve()
        if output_file.parent != outputs_dir.resolve() or not output_file.is_file():
            raise ValueError(f"output for case {cid} not found")

        existing = _load_flags(flags_path)
        for entry in existing:
            if entry.get("case_id") == cid and entry.get("reason_code") == reason:
                case_flags = [f for f in existing if f.get("case_id") == cid]
                return CallToolResult(
                    content=[
                        TextContent(
                            type="text",
                            text=f"Case {cid} already flagged with {reason} (idempotent).",
                        )
                    ],
                    structuredContent={
                        "case_id": cid,
                        "reason_code": reason,
                        "already_flagged": True,
                        "record": entry,
                        "flags": case_flags,
                    },
                )

        record = {
            "case_id": cid,
            "reason_code": reason,
            "flagged_at": datetime.now(UTC).isoformat().replace("+00:00", "Z"),
        }
        flags_path.parent.mkdir(parents=True, exist_ok=True)
        with flags_path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(record, ensure_ascii=False) + "\n")

        updated_case_flags = [f for f in existing if f.get("case_id") == cid] + [record]
        return CallToolResult(
            content=[
                TextContent(type="text", text=f"Flagged case {cid} with {reason}.")
            ],
            structuredContent={
                "case_id": cid,
                "reason_code": reason,
                "already_flagged": False,
                "record": record,
                "flags": updated_case_flags,
            },
        )

    server = MCPServer("case-review", extensions=[apps])

    @server.tool(
        name="list_cases",
        title="List Cases",
        description="List available solved cases from outputs/ for review.",
    )
    def list_cases() -> CallToolResult:
        flags_by_case: dict[str, list[str]] = {}
        for entry in _load_flags(flags_path):
            flags_by_case.setdefault(str(entry["case_id"]), []).append(str(entry["reason_code"]))

        cases: list[dict[str, Any]] = []
        if outputs_dir.is_dir():
            for path in sorted(outputs_dir.glob("*.json")):
                cid = path.stem
                if not CASE_ID_PATTERN.fullmatch(cid):
                    continue
                data = json.loads(path.read_text(encoding="utf-8"))
                assessment = data.get("assessment") or {}
                financial = data.get("financial_resolution") or {}
                cases.append(
                    {
                        "case_id": cid,
                        "primary_issue": assessment.get("primary_issue"),
                        "case_status": assessment.get("case_status"),
                        "confidence": assessment.get("confidence"),
                        "recommended_refund_brl": financial.get("recommended_refund_brl", 0.0),
                        "data_conflicts_count": len(data.get("data_conflicts") or []),
                        "flags": flags_by_case.get(cid, []),
                    }
                )
        return CallToolResult(
            content=[TextContent(type="text", text=f"{len(cases)} case(s) available for review.")],
            structuredContent={"cases": cases, "count": len(cases)},
        )

    @server.tool(
        name="list_flagged",
        title="List Flagged Cases",
        description="List all cases flagged by operators in review/flags.jsonl.",
    )
    def list_flagged() -> CallToolResult:
        flagged = _load_flags(flags_path)
        return CallToolResult(
            content=[TextContent(type="text", text=f"{len(flagged)} flag(s) recorded.")],
            structuredContent={"flags": flagged, "count": len(flagged)},
        )

    return server


if __name__ == "__main__":
    build_server().run(transport="streamable-http")
