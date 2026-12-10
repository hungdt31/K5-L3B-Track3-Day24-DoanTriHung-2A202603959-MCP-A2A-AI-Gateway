from __future__ import annotations

import asyncio
import copy
import json
import sys
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

from ag_ui.core import BaseEvent, EventType, RunAgentInput

from student_agent.resilience import ResilientGateway, RetryPolicy

sys.path.insert(0, str(Path(__file__).resolve().parent))
from app import stream_agui_events  # noqa: E402

REPO_ROOT = Path(__file__).resolve().parents[2]


class _FakeEvidenceSource:
    """In-memory mock MCP source supporting simulated transient 503 retries."""

    def __init__(self, *, fail_once_tool: str | None = None) -> None:
        self._fail_once_tool = fail_once_tool
        self._failed_once = False
        self._seq = 0

    async def list_tools(self) -> list[str]:
        return ["get_order", "get_order_items", "get_shipment", "get_policy"]

    async def call(self, tool_name: str, *, case_id: str, **arguments: str) -> dict[str, Any]:
        if tool_name == self._fail_once_tool and not self._failed_once:
            self._failed_once = True
            raise RuntimeError("503 service unavailable, try again")

        self._seq += 1
        ref = f"ev_MOCK_aguitest{self._seq:02d}_0123456789abcdef"
        if tool_name == "get_order":
            data = {
                "order_id": arguments["order_id"],
                "customer_id": "cust_1",
                "order_status": "delivered",
                "order_delivered_carrier_date": "2017-05-04 11:36:47",
                "order_delivered_customer_date": "2017-05-17 09:30:02",
                "order_estimated_delivery_date": "2017-05-12 00:00:00",
            }
            domain = "order"
        elif tool_name == "get_order_items":
            data = {
                "order_id": arguments["order_id"],
                "found": True,
                "items": [
                    {
                        "item_id": f"{arguments['order_id']}#1",
                        "seller_id": "seller_abc",
                        "shipping_limit_date": "2017-04-26 21:01:54",
                        "price": 32.49,
                        "freight_value": 32.65,
                    }
                ],
            }
            domain = "item"
        elif tool_name == "get_shipment":
            data = {
                "shipment_id": "shp_11877dc23be99ccb",
                "order_id": arguments["order_id"],
                "carrier_id": "carrier_jadlog",
                "handed_to_carrier_at": "2017-05-04 11:36:47",
                "shipping_limit_date": "2017-04-26 21:01:54",
                "estimated_delivery_date": "2017-05-12 00:00:00",
                "delivered_at": "2017-05-18 18:30:02",
                "status": "delivered",
            }
            domain = "shipment"
        elif tool_name == "get_policy":
            data = {"topic": arguments["topic"], "rule": "mock_policy"}
            domain = "policy"
        else:
            raise ValueError(f"unexpected tool {tool_name}")

        return {
            "schema_version": "day24-mcp-evidence-v1",
            "evidence_ref": ref,
            "result_hash": "sha256:" + ("a" * 64),
            "domain": domain,
            "data": data,
        }


def _apply_json_patch(state: dict[str, Any], ops: list[Any]) -> None:
    for raw_op in ops:
        op = raw_op.model_dump() if hasattr(raw_op, "model_dump") else raw_op
        if op["op"] == "add" and op["path"] == "/timeline/-":
            state["timeline"].append(op["value"])
        elif op["op"] == "replace" and op["path"] == "/output":
            state["output"] = op["value"]
        elif op["op"] == "replace" and op["path"] == "/status":
            state["status"] = op["value"]
        else:
            raise AssertionError(f"unsupported patch op: {op}")


async def _collect(
    run_input: RunAgentInput,
    *,
    thread_store: dict[str, dict[str, Any]],
    tmp_path: Path,
    fail_once_tool: str | None = None,
    solver: Any | None = None,
) -> list[BaseEvent]:
    async def _gw_factory() -> AsyncIterator[ResilientGateway]:
        src = _FakeEvidenceSource(fail_once_tool=fail_once_tool)
        async def _no_sleep(_sec: float) -> None:
            return None
        yield ResilientGateway(src, policy=RetryPolicy(max_attempts=3), sleep=_no_sleep)

    kwargs: dict[str, Any] = {
        "root": REPO_ROOT,
        "thread_store": thread_store,
        "gateway_factory": _gw_factory,
        "trace_path": tmp_path / "agui-trace.jsonl",
    }
    if solver is not None:
        kwargs["solver"] = solver

    events: list[BaseEvent] = []
    async for ev in stream_agui_events(run_input, **kwargs):
        events.append(ev)
    return events


def test_event_ordering_and_state_patch_and_followup(tmp_path: Path) -> None:
    thread_store: dict[str, dict[str, Any]] = {}
    run_input = RunAgentInput(
        thread_id="thr_test_1",
        run_id="run_test_1",
        state={},
        messages=[],
        tools=[],
        context=[],
        forwarded_props={"mode": "investigate", "case_id": "L3A_MOCK_022"},
    )
    events = asyncio.run(
        _collect(
            run_input,
            thread_store=thread_store,
            tmp_path=tmp_path,
            fail_once_tool="get_shipment",
        )
    )

    # 1. Start and finish ordering
    assert events[0].type == EventType.RUN_STARTED
    assert events[-1].type == EventType.RUN_FINISHED
    assert all(ev.type != EventType.RUN_ERROR for ev in events)

    # 2. Tool call lifecycle: every toolCallId has START -> ARGS -> END -> RESULT, summary only
    tc_seq: dict[str, list[EventType]] = {}
    saw_retry = False
    for ev in events:
        if ev.type in {
            EventType.TOOL_CALL_START,
            EventType.TOOL_CALL_ARGS,
            EventType.TOOL_CALL_END,
            EventType.TOOL_CALL_RESULT,
        }:
            tc_seq.setdefault(ev.tool_call_id, []).append(ev.type)
            if ev.type == EventType.TOOL_CALL_RESULT:
                payload = json.loads(ev.content)
                assert set(payload) == {"evidence_ref", "domain", "found", "retries"}
                if payload["retries"] >= 1:
                    saw_retry = True
    assert tc_seq, "expected MCP tool calls"
    assert saw_retry, "expected retry count to be surfaced in TOOL_CALL_RESULT"
    for seq in tc_seq.values():
        assert seq == [
            EventType.TOOL_CALL_START,
            EventType.TOOL_CALL_ARGS,
            EventType.TOOL_CALL_END,
            EventType.TOOL_CALL_RESULT,
        ]

    # 3. STEP_STARTED / STEP_FINISHED pairs match stepName
    step_stack: list[str] = []
    for ev in events:
        if ev.type == EventType.STEP_STARTED:
            step_stack.append(ev.step_name)
        elif ev.type == EventType.STEP_FINISHED:
            assert step_stack and step_stack[-1] == ev.step_name
            step_stack.pop()
    assert not step_stack

    # 4. TEXT_MESSAGE_START -> CONTENT+ -> END share messageId
    msg_seq: dict[str, list[EventType]] = {}
    for ev in events:
        if ev.type in {
            EventType.TEXT_MESSAGE_START,
            EventType.TEXT_MESSAGE_CONTENT,
            EventType.TEXT_MESSAGE_END,
        }:
            msg_seq.setdefault(ev.message_id, []).append(ev.type)
    assert len(msg_seq) == 1
    for seq in msg_seq.values():
        assert seq[0] == EventType.TEXT_MESSAGE_START
        assert seq[-1] == EventType.TEXT_MESSAGE_END
        assert len(seq) >= 3 and all(t == EventType.TEXT_MESSAGE_CONTENT for t in seq[1:-1])

    # 5. STATE_SNAPSHOT + STATE_DELTA yields status=done, output, and 5+ trace event types
    reconstructed: dict[str, Any] = {}
    for ev in events:
        if ev.type == EventType.STATE_SNAPSHOT:
            reconstructed = copy.deepcopy(ev.snapshot)
        elif ev.type == EventType.STATE_DELTA:
            _apply_json_patch(reconstructed, ev.delta)
    assert reconstructed["status"] == "done"
    assert reconstructed["output"]["case_id"] == "L3A_MOCK_022"
    assert reconstructed["output"]["assessment"]["primary_issue"] == "late_delivery_seller"
    tl_types = {item["event_type"] for item in reconstructed["timeline"]}
    assert {
        "case_received",
        "task_assigned",
        "tool_result_consumed",
        "handoff",
        "verification_completed",
        "case_finalized",
    } <= tl_types

    # 6. Follow-up question in the same threadId answered from stored output
    followup_input = RunAgentInput(
        thread_id="thr_test_1",
        run_id="run_test_2",
        state={},
        messages=[{"id": "u1", "role": "user", "content": "Hoàn bao nhiêu?"}],
        tools=[],
        context=[],
        forwarded_props={"mode": "chat"},
    )
    chat_events = asyncio.run(
        _collect(followup_input, thread_store=thread_store, tmp_path=tmp_path)
    )
    assert chat_events[0].type == EventType.RUN_STARTED
    assert chat_events[-1].type == EventType.RUN_FINISHED
    text = "".join(
        ev.delta for ev in chat_events if ev.type == EventType.TEXT_MESSAGE_CONTENT
    )
    assert "32.65" in text and "L3A_MOCK_022" in text


def test_solver_exception_produces_terminal_run_error(tmp_path: Path) -> None:
    async def _broken_solver(_case: Any, _gw: Any, _trace: Any) -> dict[str, Any]:
        raise NotImplementedError("solver exploded")

    run_input = RunAgentInput(
        thread_id="thr_err",
        run_id="run_err",
        state={},
        messages=[],
        tools=[],
        context=[],
        forwarded_props={"mode": "investigate", "case_id": "L3A_MOCK_022"},
    )
    events = asyncio.run(
        _collect(run_input, thread_store={}, tmp_path=tmp_path, solver=_broken_solver)
    )
    assert events[0].type == EventType.RUN_STARTED
    assert events[-1].type == EventType.RUN_ERROR
    assert "NotImplementedError" in events[-1].message
    assert all(ev.type != EventType.RUN_FINISHED for ev in events)
