"""Bonus 2: AG-UI backend streaming ``solve_case`` execution and grounded follow-up chat over SSE.

Wraps ``ResilientGateway`` and ``TraceWriter`` without modifying ``student_agent/workflow.py``.
Writes demo traces to ``traces/agui-trace.jsonl`` so submission traces remain untouched.
"""

from __future__ import annotations

import asyncio
import contextlib
import copy
import json
import re
import secrets
from collections.abc import AsyncIterator, Awaitable, Callable
from pathlib import Path
from typing import Any

import uvicorn
from ag_ui.core import (
    BaseEvent,
    EventType,
    RunAgentInput,
    RunErrorEvent,
    RunFinishedEvent,
    RunStartedEvent,
    StateDeltaEvent,
    StateSnapshotEvent,
    StepFinishedEvent,
    StepStartedEvent,
    TextMessageContentEvent,
    TextMessageEndEvent,
    TextMessageStartEvent,
    ToolCallArgsEvent,
    ToolCallEndEvent,
    ToolCallResultEvent,
    ToolCallStartEvent,
)
from ag_ui.encoder import EventEncoder
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import HTMLResponse, JSONResponse, StreamingResponse
from starlette.routing import Route

from student_agent.cases import CASE_ID_PATTERN, load_case_set
from student_agent.config import Settings
from student_agent.contracts import Contracts
from student_agent.mcp_gateway import connect_gateway
from student_agent.resilience import GatewayError, ResilientGateway, ToolOutcome
from student_agent.trace import TraceWriter
from student_agent.workflow import solve_case

ROOT = Path(__file__).resolve().parents[2]
INDEX_HTML_PATH = Path(__file__).with_name("index.html")
CASE_ID_IN_TEXT = re.compile(r"\bL3A_MOCK_\d{3}\b")

SolverFn = Callable[[dict[str, Any], Any, Any], Awaitable[dict[str, Any]]]


class ObservingGateway:
    """Wrapper around ``ResilientGateway`` that pushes AG-UI TOOL_CALL_* events onto a queue."""

    def __init__(self, inner: ResilientGateway, queue: asyncio.Queue[BaseEvent | None]) -> None:
        self._inner = inner
        self._queue = queue

    @property
    def stats(self) -> Any:
        return self._inner.stats

    async def list_tools(self) -> list[str]:
        return await self._inner.list_tools()

    def forget_case(self, case_id: str) -> None:
        self._inner.forget_case(case_id)

    async def call(self, tool_name: str, *, case_id: str, **arguments: str) -> dict[str, Any]:
        tcid = f"tc_{secrets.token_hex(6)}"
        retries_before = self._inner.stats.retries
        safe_args = {"case_id": case_id, **arguments}

        self._queue.put_nowait(
            ToolCallStartEvent(
                type=EventType.TOOL_CALL_START,
                tool_call_id=tcid,
                tool_call_name=tool_name,
            )
        )
        self._queue.put_nowait(
            ToolCallArgsEvent(
                type=EventType.TOOL_CALL_ARGS,
                tool_call_id=tcid,
                delta=json.dumps(safe_args, sort_keys=True, ensure_ascii=False),
            )
        )
        try:
            evidence = await self._inner.call(tool_name, case_id=case_id, **arguments)
        except GatewayError as exc:
            retries_used = self._inner.stats.retries - retries_before
            self._queue.put_nowait(
                ToolCallEndEvent(type=EventType.TOOL_CALL_END, tool_call_id=tcid)
            )
            self._queue.put_nowait(
                ToolCallResultEvent(
                    type=EventType.TOOL_CALL_RESULT,
                    message_id=f"msg_{tcid}",
                    tool_call_id=tcid,
                    role="tool",
                    content=json.dumps(
                        {
                            "error": str(exc.kind),
                            "attempts": exc.attempts,
                            "retries": retries_used,
                        }
                    ),
                )
            )
            raise

        retries_used = self._inner.stats.retries - retries_before
        summary = {
            "evidence_ref": evidence["evidence_ref"],
            "domain": evidence["domain"],
            "found": evidence.get("data", {}).get("found", True),
            "retries": retries_used,
        }
        self._queue.put_nowait(ToolCallEndEvent(type=EventType.TOOL_CALL_END, tool_call_id=tcid))
        self._queue.put_nowait(
            ToolCallResultEvent(
                type=EventType.TOOL_CALL_RESULT,
                message_id=f"msg_{tcid}",
                tool_call_id=tcid,
                role="tool",
                content=json.dumps(summary, ensure_ascii=False),
            )
        )
        return evidence

    async def try_call(self, tool_name: str, *, case_id: str, **arguments: str) -> ToolOutcome:
        try:
            evidence = await self.call(tool_name, case_id=case_id, **arguments)
        except GatewayError as exc:
            return ToolOutcome(False, None, exc.kind, str(exc), exc.idempotency_key)
        return ToolOutcome(True, evidence, None, None, f"ok_{tool_name}")


class ObservingTrace:
    """Wrapper around ``TraceWriter`` emitting AG-UI STEP_* and STATE_DELTA events."""

    def __init__(self, inner: TraceWriter, queue: asyncio.Queue[BaseEvent | None]) -> None:
        self._inner = inner
        self._queue = queue
        self._open_steps: list[str] = []

    def emit(self, **kwargs: Any) -> dict[str, Any]:
        event = self._inner.emit(**kwargs)
        event_type = event["event_type"]
        actor = event["actor"]
        target = event.get("target")

        if event_type == "task_assigned" and target:
            self._open_steps.append(target)
            self._queue.put_nowait(
                StepStartedEvent(type=EventType.STEP_STARTED, step_name=target)
            )
        elif event_type == "handoff":
            step_name = actor
            if step_name in self._open_steps:
                self._open_steps.remove(step_name)
                self._queue.put_nowait(
                    StepFinishedEvent(type=EventType.STEP_FINISHED, step_name=step_name)
                )

        # Safe observable trace projection for frontend timeline (never PII / prompts / CoT).
        timeline_item = {
            "event_type": event_type,
            "actor": actor,
            "target": target,
            "tool_name": event.get("tool_name"),
            "decision_code": event.get("decision_code"),
            "occurred_at": event["occurred_at"],
            "evidence_refs": event.get("evidence_refs") or [],
        }
        self._queue.put_nowait(
            StateDeltaEvent(
                type=EventType.STATE_DELTA,
                delta=[{"op": "add", "path": "/timeline/-", "value": timeline_item}],
            )
        )
        return event


def _format_case_summary(output: dict[str, Any]) -> str:
    cid = output["case_id"]
    a = output["assessment"]
    fin = output["financial_resolution"]
    parties = output["root_cause_analysis"]["responsible_parties"]
    party_str = ", ".join(
        f"{p['party_type']}" + (f" ({p['party_id']})" if p.get("party_id") else "")
        for p in parties
    ) or "unknown"
    conflicts = output.get("data_conflicts") or []
    return (
        f"Hoàn tất điều tra {cid}: kết luận `{a['primary_issue']}` "
        f"(trạng thái: {a['case_status']}, confidence: {a['confidence']}). "
        f"Đề xuất hoàn tiền: R$ {fin['recommended_refund_brl']:.2f} BRL. "
        f"Bên chịu trách nhiệm: {party_str}. "
        f"Số evidence_refs: {len(output['evidence_refs'])}, xung đột dữ liệu: {len(conflicts)}."
    )


def answer_followup(question: str, output: dict[str, Any]) -> str:
    """Answer follow-up questions strictly from the already-computed case output."""
    q = question.lower()
    cid = output["case_id"]
    a = output["assessment"]
    fin = output["financial_resolution"]
    parties = output["root_cause_analysis"]["responsible_parties"]
    causes = output["root_cause_analysis"]["ranked_causes"]
    refs = output["evidence_refs"]
    conflicts = output.get("data_conflicts") or []
    actions = output.get("resolution_actions") or []

    if any(k in q for k in ("hoàn", "bao nhiêu", "tiền", "refund", "amount", "brl", "cost")):
        total = fin["recommended_refund_brl"]
        lines = fin.get("refund_lines") or []
        if not lines:
            return (
                f"[{cid}] Không đề xuất hoàn tiền (R$ {total:.2f} BRL), "
                f"vì kết luận là `{a['primary_issue']}` ({a['case_status']})."
            )
        detail = "; ".join(
            f"{ln['reason_code']}: R$ {ln['amount_brl']:.2f} (entity: {ln['entity_id']})"
            for ln in lines
        )
        return f"[{cid}] Đề xuất hoàn R$ {total:.2f} BRL. Chi tiết dòng hoàn: {detail}."

    if any(k in q for k in ("ai", "chịu trách nhiệm", "responsible", "party", "bên nào", "lỗi ai")):
        party_str = ", ".join(
            f"{p['party_type']}" + (f" ({p['party_id']})" if p.get("party_id") else "")
            for p in parties
        ) or "unknown"
        cause_str = ", ".join(c["cause_code"] for c in causes)
        return f"[{cid}] Bên chịu trách nhiệm: {party_str} (nguyên nhân: {cause_str})."

    if any(k in q for k in ("bằng chứng", "evidence", "ref", "chứng minh")):
        if not refs:
            return f"[{cid}] Không có evidence_ref nào được trích dẫn."
        return f"[{cid}] Có {len(refs)} evidence_refs được trích dẫn: " + ", ".join(refs) + "."

    if any(k in q for k in ("xung đột", "conflict", "lệch", "nguồn")):
        if not conflicts:
            return f"[{cid}] Không phát hiện xung đột dữ liệu (data_conflicts = [])."
        desc = "; ".join(
            f"trường `{c['field']}` lệch giữa {c['sources']} -> chọn `{c['selected_source']}` "
            f"({c['resolution_code']})"
            for c in conflicts
        )
        return f"[{cid}] Phát hiện {len(conflicts)} xung đột dữ liệu: {desc}."

    if any(k in q for k in ("hành động", "action", "làm gì", "tiếp theo")):
        return (
            f"[{cid}] Trạng thái `{a['case_status']}`, hành động khuyến nghị: "
            + ", ".join(actions)
            + "."
        )

    return _format_case_summary(output)


def _extract_last_user_text(run_input: RunAgentInput) -> str:
    for msg in reversed(run_input.messages or []):
        role = getattr(msg, "role", None)
        if role == "user":
            content = getattr(msg, "content", "")
            if isinstance(content, str):
                return content
            if isinstance(content, list):
                parts = [getattr(p, "text", "") for p in content if hasattr(p, "text")]
                return " ".join(parts)
    return ""


def _resolve_case_id(run_input: RunAgentInput, user_text: str) -> str | None:
    props = run_input.forwarded_props or {}
    if isinstance(props, dict) and props.get("case_id"):
        cid = str(props["case_id"]).strip()
        if not CASE_ID_PATTERN.fullmatch(cid):
            raise ValueError(f"invalid case_id: {cid!r}")
        return cid
    match = CASE_ID_IN_TEXT.search(user_text)
    return match.group(0) if match else None


async def stream_agui_events(
    run_input: RunAgentInput,
    *,
    root: Path,
    thread_store: dict[str, dict[str, Any]],
    solver: SolverFn = solve_case,
    gateway_factory: Callable[[], AsyncIterator[ResilientGateway]] | None = None,
    trace_path: Path | None = None,
) -> AsyncIterator[BaseEvent]:
    """Core AG-UI event generator (usable directly in unit tests and by HTTP SSE)."""
    thread_id = run_input.thread_id
    run_id = run_input.run_id
    user_text = _extract_last_user_text(run_input)
    props = run_input.forwarded_props if isinstance(run_input.forwarded_props, dict) else {}
    mode = str(props.get("mode") or "").lower()

    yield RunStartedEvent(type=EventType.RUN_STARTED, thread_id=thread_id, run_id=run_id)

    # Decide between follow-up chat vs new investigation.
    existing_output = thread_store.get(thread_id)
    if (
        existing_output is None
        and isinstance(run_input.state, dict)
        and run_input.state.get("output")
    ):
        existing_output = run_input.state["output"]

    try:
        requested_case_id = _resolve_case_id(run_input, user_text)
    except ValueError as exc:
        yield RunErrorEvent(type=EventType.RUN_ERROR, message=str(exc), code="INVALID_CASE_ID")
        return

    is_followup = (
        mode == "chat"
        or (existing_output is not None and requested_case_id is None and bool(user_text.strip()))
    )

    if is_followup:
        if existing_output is None:
            yield RunErrorEvent(
                type=EventType.RUN_ERROR,
                message=(
                    "Chưa có kết quả điều tra trong thread này. "
                    "Hãy chạy điều tra một case trước."
                ),
                code="NO_CASE_OUTPUT",
            )
            return
        reply = answer_followup(user_text, existing_output)
        msg_id = f"msg_{secrets.token_hex(6)}"
        yield TextMessageStartEvent(
            type=EventType.TEXT_MESSAGE_START, message_id=msg_id, role="assistant"
        )
        yield TextMessageContentEvent(
            type=EventType.TEXT_MESSAGE_CONTENT, message_id=msg_id, delta=reply
        )
        yield TextMessageEndEvent(type=EventType.TEXT_MESSAGE_END, message_id=msg_id)
        yield RunFinishedEvent(type=EventType.RUN_FINISHED, thread_id=thread_id, run_id=run_id)
        return

    if not requested_case_id:
        yield RunErrorEvent(
            type=EventType.RUN_ERROR,
            message=(
                "Thiếu case_id để điều tra "
                "(truyền forwardedProps.case_id hoặc nhập mã L3A_MOCK_xxx)."
            ),
            code="MISSING_CASE_ID",
        )
        return

    try:
        case_file = (root / "inputs" / f"{requested_case_id}.json").resolve()
        if case_file.parent != (root / "inputs").resolve() or not case_file.is_file():
            raise ValueError(f"case input not found: {requested_case_id}")
        case = json.loads(case_file.read_text(encoding="utf-8"))
        contracts = Contracts(root / "contracts" / "schemas")
    except Exception as exc:
        yield RunErrorEvent(
            type=EventType.RUN_ERROR,
            message=f"{type(exc).__name__}: {exc}",
            code=type(exc).__name__,
        )
        return

    # Emit initial state snapshot before running the solver.
    yield StateSnapshotEvent(
        type=EventType.STATE_SNAPSHOT,
        snapshot={
            "case_id": requested_case_id,
            "status": "running",
            "timeline": [],
            "output": None,
        },
    )

    demo_trace_path = trace_path or (root / "traces" / "agui-trace.jsonl")
    raw_trace = TraceWriter(demo_trace_path, contracts)
    queue: asyncio.Queue[BaseEvent | None] = asyncio.Queue()
    obs_trace = ObservingTrace(raw_trace, queue)

    async def _default_gateway_cm() -> AsyncIterator[ResilientGateway]:
        settings = Settings.load(root)
        async with connect_gateway(settings.mcp_endpoint, settings.team_api_key, contracts) as raw:
            yield ResilientGateway(raw)

    gw_iter_fn = gateway_factory or _default_gateway_cm
    gw_iter = gw_iter_fn()

    try:
        resilient_gw = await anext(gw_iter)
    except Exception as exc:
        yield RunErrorEvent(
            type=EventType.RUN_ERROR,
            message=f"{type(exc).__name__}: {exc}",
            code=type(exc).__name__,
        )
        return

    obs_gw = ObservingGateway(resilient_gw, queue)
    result_holder: dict[str, Any] = {}
    error_holder: list[BaseException] = []

    async def _worker() -> None:
        try:
            obs_trace.emit(
                case_id=requested_case_id, event_type="case_received", actor="coordinator"
            )
            output = await solver(case, obs_gw, obs_trace)
            contracts.validate_output(output, f"agui/{requested_case_id}.json")
            obs_trace.emit(
                case_id=requested_case_id, event_type="case_finalized", actor="coordinator"
            )
            result_holder["output"] = output
        except BaseException as exc:
            error_holder.append(exc)
        finally:
            obs_gw.forget_case(requested_case_id)
            queue.put_nowait(None)

    task = asyncio.create_task(_worker())
    try:
        while True:
            item = await queue.get()
            if item is None:
                break
            yield item
        await task
    except asyncio.CancelledError:
        task.cancel()
        raise
    finally:
        # Cleanly close async generator gateway context.
        with contextlib.suppress(StopAsyncIteration):
            await anext(gw_iter)

    if error_holder:
        exc = error_holder[0]
        yield RunErrorEvent(
            type=EventType.RUN_ERROR,
            message=f"{type(exc).__name__}: {exc}",
            code=type(exc).__name__,
        )
        return

    output = result_holder["output"]
    thread_store[thread_id] = copy.deepcopy(output)

    yield StateDeltaEvent(
        type=EventType.STATE_DELTA,
        delta=[
            {"op": "replace", "path": "/output", "value": output},
            {"op": "replace", "path": "/status", "value": "done"},
        ],
    )

    msg_id = f"msg_{secrets.token_hex(6)}"
    summary = _format_case_summary(output)
    yield TextMessageStartEvent(
        type=EventType.TEXT_MESSAGE_START, message_id=msg_id, role="assistant"
    )
    yield TextMessageContentEvent(
        type=EventType.TEXT_MESSAGE_CONTENT, message_id=msg_id, delta=summary
    )
    yield TextMessageEndEvent(type=EventType.TEXT_MESSAGE_END, message_id=msg_id)
    yield RunFinishedEvent(type=EventType.RUN_FINISHED, thread_id=thread_id, run_id=run_id)


def create_app(
    root: Path | None = None,
    *,
    solver: SolverFn = solve_case,
    gateway_factory: Callable[[], AsyncIterator[ResilientGateway]] | None = None,
) -> Starlette:
    base = (root or ROOT).resolve()
    thread_store: dict[str, dict[str, Any]] = {}
    encoder = EventEncoder()

    async def index(request: Request) -> HTMLResponse:
        html = INDEX_HTML_PATH.read_text(encoding="utf-8")
        snap_cid = request.query_params.get("snapshot")
        if not snap_cid:
            return HTMLResponse(html)
        case_set = load_case_set(base)
        cases_list = [
            {
                "case_id": cid,
                "channel": case_set.cases[cid].get("channel"),
                "customer_message": case_set.cases[cid].get("customer_message"),
            }
            for cid in case_set.case_ids
        ]
        snap_thread = f"thr_demo_{secrets.token_hex(4)}"
        local_store: dict[str, dict[str, Any]] = {}
        replayed: list[dict[str, Any]] = []
        inv_input = RunAgentInput(
            thread_id=snap_thread,
            run_id="run_snap_1",
            state={},
            messages=[],
            tools=[],
            context=[],
            forwarded_props={"mode": "investigate", "case_id": snap_cid},
        )
        async for ev in stream_agui_events(
            inv_input,
            root=base,
            thread_store=local_store,
            solver=solver,
            gateway_factory=gateway_factory,
        ):
            replayed.append(json.loads(ev.model_dump_json(by_alias=True)))

        followups = ["Hoàn bao nhiêu?", "Ai chịu trách nhiệm?", "Bằng chứng nào?"]
        qa_runs: list[dict[str, Any]] = []
        for idx, q in enumerate(followups, start=2):
            chat_in = RunAgentInput(
                thread_id=snap_thread,
                run_id=f"run_snap_{idx}",
                state={},
                messages=[{"id": f"u_{idx}", "role": "user", "content": q}],
                tools=[],
                context=[],
                forwarded_props={"mode": "chat"},
            )
            evs: list[dict[str, Any]] = []
            async for ev in stream_agui_events(
                chat_in,
                root=base,
                thread_store=local_store,
                solver=solver,
                gateway_factory=gateway_factory,
            ):
                evs.append(json.loads(ev.model_dump_json(by_alias=True)))
            qa_runs.append({"question": q, "events": evs})

        preloaded = {
            "thread_id": snap_thread,
            "case_id": snap_cid,
            "cases": cases_list,
            "investigate_events": replayed,
            "qa_runs": qa_runs,
        }
        script = (
            "<script>window.__AGUI_PRELOAD__ = "
            + json.dumps(preloaded, ensure_ascii=False).replace("</", "<\\/")
            + ";</script>"
        )
        return HTMLResponse(html.replace("<script>", script + "\n  <script>", 1))

    async def list_cases(_request: Request) -> JSONResponse:
        case_set = load_case_set(base)
        items = [
            {
                "case_id": cid,
                "channel": case_set.cases[cid].get("channel"),
                "customer_message": case_set.cases[cid].get("customer_message"),
            }
            for cid in case_set.case_ids
        ]
        return JSONResponse({"cases": items})

    async def agui_endpoint(request: Request) -> StreamingResponse:
        body = await request.json()
        run_input = RunAgentInput.model_validate(body)

        async def _sse() -> AsyncIterator[str]:
            async for event in stream_agui_events(
                run_input,
                root=base,
                thread_store=thread_store,
                solver=solver,
                gateway_factory=gateway_factory,
            ):
                yield encoder.encode(event)

        return StreamingResponse(
            _sse(),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )

    return Starlette(
        routes=[
            Route("/", index),
            Route("/api/cases", list_cases),
            Route("/api/agui", agui_endpoint, methods=["POST"]),
        ]
    )


if __name__ == "__main__":
    uvicorn.run(create_app(), host="127.0.0.1", port=8013)
