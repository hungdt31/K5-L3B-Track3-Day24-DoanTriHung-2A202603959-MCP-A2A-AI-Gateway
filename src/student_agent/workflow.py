from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Any

from . import OUTPUT_SCHEMA_VERSION
from .resilience import ResilientGateway
from .trace import TraceWriter


def _round_brl(value: float) -> float:
    return round(float(value), 2)


def _unique(items: list[str]) -> list[str]:
    return list(dict.fromkeys(item for item in items if item))


def _parse_dt(value: str | None) -> datetime | None:
    """Parse ISO-8601 or Olist 'YYYY-MM-DD HH:MM:SS' timestamps as naive UTC datetimes."""
    if not value:
        return None
    cleaned = value.strip().replace("Z", "")
    try:
        dt = datetime.fromisoformat(cleaned)
        return dt.replace(tzinfo=None)
    except ValueError:
        return None


def _parse_date(value: str | None) -> date | None:
    dt = _parse_dt(value)
    return dt.date() if dt is not None else None


@dataclass
class OrderReport:
    order_id: str | None
    found: bool
    order_data: dict[str, Any] = field(default_factory=dict)
    items: list[dict[str, Any]] = field(default_factory=list)
    item_ids: list[str] = field(default_factory=list)
    seller_ids: list[str] = field(default_factory=list)
    expected_total_brl: float = 0.0
    total_freight_brl: float = 0.0
    latest_shipping_limit: datetime | None = None
    evidence_refs: list[str] = field(default_factory=list)


@dataclass
class PaymentReport:
    found: bool
    payments: list[dict[str, Any]] = field(default_factory=list)
    captured_payments: list[dict[str, Any]] = field(default_factory=list)
    payment_references: list[str] = field(default_factory=list)
    captured_total_brl: float = 0.0
    duplicate_captures: list[dict[str, Any]] = field(default_factory=list)
    duplicate_refund_brl: float = 0.0
    overcharge_brl: float = 0.0
    detected_issue: str | None = None
    evidence_refs: list[str] = field(default_factory=list)


@dataclass
class RefundReport:
    found: bool
    refunds: list[dict[str, Any]] = field(default_factory=list)
    failed_refunds: list[dict[str, Any]] = field(default_factory=list)
    pending_refunds: list[dict[str, Any]] = field(default_factory=list)
    payment_references: list[str] = field(default_factory=list)
    detected_issue: str | None = None
    within_sla: bool = True
    evidence_refs: list[str] = field(default_factory=list)


@dataclass
class ShipmentReport:
    found: bool
    shipment_id: str | None = None
    carrier_id: str | None = None
    shipment_data: dict[str, Any] = field(default_factory=dict)
    data_conflicts: list[dict[str, Any]] = field(default_factory=list)
    detected_issue: str | None = None
    late_days: int = 0
    evidence_refs: list[str] = field(default_factory=list)


@dataclass
class PolicyReport:
    topics: list[str] = field(default_factory=list)
    policies: dict[str, dict[str, Any]] = field(default_factory=dict)
    evidence_refs: list[str] = field(default_factory=list)


def _emit_assign(trace: TraceWriter, case_id: str, target: str, decision_code: str) -> None:
    trace.emit(
        case_id=case_id,
        event_type="task_assigned",
        actor="coordinator",
        target=target,
        decision_code=decision_code[:80],
    )


def _emit_consumed(
    trace: TraceWriter, case_id: str, actor: str, tool_name: str, evidence: dict[str, Any]
) -> None:
    trace.emit(
        case_id=case_id,
        event_type="tool_result_consumed",
        actor=actor,
        tool_name=tool_name,
        evidence_refs=[evidence["evidence_ref"]],
    )


def _emit_handoff(
    trace: TraceWriter,
    case_id: str,
    actor: str,
    decision_code: str,
    target: str = "coordinator",
) -> None:
    trace.emit(
        case_id=case_id,
        event_type="handoff",
        actor=actor,
        target=target,
        decision_code=decision_code[:80],
    )


async def run_order_agent(
    case: dict[str, Any], gateway: ResilientGateway, trace: TraceWriter
) -> OrderReport:
    """Order/Item specialist agent: fetches order record and order items."""
    cid = case["case_id"]
    ref_orders = case.get("referenced_order_ids") or []
    order_id = ref_orders[0] if ref_orders else None

    _emit_assign(trace, cid, "order-agent", "LOOKUP_ORDER")
    if not order_id:
        _emit_handoff(trace, cid, "order-agent", "NO_ORDER_ID")
        return OrderReport(order_id=None, found=False)

    order_ev = await gateway.call("get_order", case_id=cid, order_id=order_id)
    _emit_consumed(trace, cid, "order-agent", "get_order", order_ev)
    order_data = order_ev["data"]
    refs = [order_ev["evidence_ref"]]

    if order_data.get("found") is False:
        _emit_handoff(trace, cid, "order-agent", "ORDER_NOT_FOUND")
        return OrderReport(
            order_id=order_id,
            found=False,
            order_data=order_data,
            evidence_refs=refs,
        )

    items_ev = await gateway.call("get_order_items", case_id=cid, order_id=order_id)
    _emit_consumed(trace, cid, "order-agent", "get_order_items", items_ev)
    refs.append(items_ev["evidence_ref"])
    items = items_ev["data"].get("items") or []

    item_ids = _unique([str(item["item_id"]) for item in items if item.get("item_id")])
    seller_ids = _unique([str(item["seller_id"]) for item in items if item.get("seller_id")])
    expected_total = _round_brl(
        sum(float(item.get("price", 0.0)) + float(item.get("freight_value", 0.0)) for item in items)
    )
    total_freight = _round_brl(sum(float(item.get("freight_value", 0.0)) for item in items))

    limit_dates = [
        dt for item in items if (dt := _parse_dt(item.get("shipping_limit_date"))) is not None
    ]
    latest_limit = max(limit_dates) if limit_dates else None

    status = str(order_data.get("order_status") or "unknown").upper()
    _emit_handoff(trace, cid, "order-agent", f"ORDER_FOUND_{status}")
    return OrderReport(
        order_id=order_id,
        found=True,
        order_data=order_data,
        items=items,
        item_ids=item_ids,
        seller_ids=seller_ids,
        expected_total_brl=expected_total,
        total_freight_brl=total_freight,
        latest_shipping_limit=latest_limit,
        evidence_refs=_unique(refs),
    )


async def run_refund_agent(
    case: dict[str, Any],
    order_report: OrderReport,
    gateway: ResilientGateway,
    trace: TraceWriter,
) -> RefundReport:
    """Refund specialist agent: checks existing refund status and SLA."""
    cid = case["case_id"]
    order_id = order_report.order_id
    assert order_id is not None

    _emit_assign(trace, cid, "refund-agent", "CHECK_REFUNDS")
    refund_ev = await gateway.call("get_refunds", case_id=cid, order_id=order_id)
    _emit_consumed(trace, cid, "refund-agent", "get_refunds", refund_ev)
    refund_data = refund_ev["data"]
    refs = [refund_ev["evidence_ref"]]

    refunds = refund_data.get("refunds") or []
    found = refund_data.get("found", True) is not False and len(refunds) > 0
    pay_refs = _unique(
        [str(r["payment_reference"]) for r in refunds if r.get("payment_reference")]
    )

    failed = [r for r in refunds if str(r.get("status") or "").lower() == "failed"]
    pending = [r for r in refunds if str(r.get("status") or "").lower() == "pending"]

    received_dt = _parse_dt(case.get("received_at"))
    within_sla = True
    for r in pending:
        expected_dt = _parse_dt(r.get("expected_by"))
        if received_dt and expected_dt and received_dt > expected_dt:
            within_sla = False

    detected_issue: str | None = None
    if failed:
        detected_issue = "refund_failed"
    elif pending:
        detected_issue = "refund_pending"

    decision_code = detected_issue.upper() if detected_issue else "NO_REFUND_RECORD"
    _emit_handoff(trace, cid, "refund-agent", decision_code)
    return RefundReport(
        found=found,
        refunds=refunds,
        failed_refunds=failed,
        pending_refunds=pending,
        payment_references=pay_refs,
        detected_issue=detected_issue,
        within_sla=within_sla,
        evidence_refs=_unique(refs),
    )


async def run_payment_agent(
    case: dict[str, Any],
    order_report: OrderReport,
    gateway: ResilientGateway,
    trace: TraceWriter,
) -> PaymentReport:
    """Payment specialist agent: detects duplicate, mismatch, split, or paid canceled orders."""
    cid = case["case_id"]
    order_id = order_report.order_id
    assert order_id is not None

    _emit_assign(trace, cid, "payment-agent", "CHECK_PAYMENTS")
    pay_ev = await gateway.call("get_payments", case_id=cid, order_id=order_id)
    _emit_consumed(trace, cid, "payment-agent", "get_payments", pay_ev)
    pay_data = pay_ev["data"]
    refs = [pay_ev["evidence_ref"]]

    payments = pay_data.get("payments") or []
    found = pay_data.get("found", True) is not False and len(payments) > 0
    captured = [p for p in payments if p.get("status") == "captured"]
    pay_refs = _unique(
        [str(p["payment_reference"]) for p in (captured or payments) if p.get("payment_reference")]
    )
    captured_total = _round_brl(sum(float(p.get("payment_value", 0.0)) for p in captured))

    # Duplicate capture: two or more captures with the same authorization_id and payment_value.
    seen_auth_amount: dict[tuple[str, float], list[dict[str, Any]]] = {}
    for p in captured:
        auth_id = p.get("authorization_id")
        if auth_id:
            key = (str(auth_id), _round_brl(float(p.get("payment_value", 0.0))))
            seen_auth_amount.setdefault(key, []).append(p)

    duplicate_captures: list[dict[str, Any]] = []
    for group in seen_auth_amount.values():
        if len(group) >= 2:
            duplicate_captures.extend(group[1:])
    duplicate_refund = _round_brl(
        sum(float(p.get("payment_value", 0.0)) for p in duplicate_captures)
    )

    order_status = str(order_report.order_data.get("order_status") or "").lower()
    expected_total = order_report.expected_total_brl
    has_items = len(order_report.items) > 0
    overcharge = _round_brl(captured_total - expected_total) if has_items else 0.0

    detected_issue: str | None = None
    if duplicate_captures:
        detected_issue = "duplicate_charge"
    elif order_status == "canceled" and captured_total > 0:
        detected_issue = "canceled_order_paid"
    elif order_status == "unavailable" and captured_total > 0:
        detected_issue = "unavailable_order_paid"
    elif has_items and overcharge > 0.01:
        detected_issue = "payment_mismatch"
    elif has_items and len(captured) >= 2 and abs(captured_total - expected_total) <= 0.01:
        detected_issue = "valid_split_payment"

    decision_code = detected_issue.upper() if detected_issue else "NO_PAYMENT_ISSUE"
    _emit_handoff(trace, cid, "payment-agent", decision_code)
    return PaymentReport(
        found=found,
        payments=payments,
        captured_payments=captured,
        payment_references=pay_refs,
        captured_total_brl=captured_total,
        duplicate_captures=duplicate_captures,
        duplicate_refund_brl=duplicate_refund,
        overcharge_brl=max(0.0, overcharge),
        detected_issue=detected_issue,
        evidence_refs=_unique(refs),
    )


async def run_shipment_agent(
    case: dict[str, Any],
    order_report: OrderReport,
    gateway: ResilientGateway,
    trace: TraceWriter,
) -> ShipmentReport:
    """Shipment specialist agent: verifies delivery dates, data conflicts, and handoff SLA."""
    cid = case["case_id"]
    order_id = order_report.order_id
    assert order_id is not None

    _emit_assign(trace, cid, "shipment-agent", "CHECK_SHIPMENT")
    ship_ev = await gateway.call("get_shipment", case_id=cid, order_id=order_id)
    _emit_consumed(trace, cid, "shipment-agent", "get_shipment", ship_ev)
    ship_data = ship_ev["data"]
    refs = [ship_ev["evidence_ref"]]

    if ship_data.get("found") is False:
        _emit_handoff(trace, cid, "shipment-agent", "SHIPMENT_NOT_FOUND")
        return ShipmentReport(found=False, shipment_data=ship_data, evidence_refs=refs)

    shipment_id = str(ship_data["shipment_id"]) if ship_data.get("shipment_id") else None
    carrier_id = str(ship_data["carrier_id"]) if ship_data.get("carrier_id") else None

    # Check source conflict between order record and carrier tracking (shipment).
    conflicts: list[dict[str, Any]] = []
    order_delivered_raw = order_report.order_data.get("order_delivered_customer_date")
    ship_delivered_raw = ship_data.get("delivered_at")
    if order_delivered_raw and ship_delivered_raw and order_delivered_raw != ship_delivered_raw:
        conflicts.append(
            {
                "field": "delivered_at",
                "sources": ["order", "shipment"],
                "selected_source": "shipment",
                "resolution_code": "AUTHORITATIVE_CARRIER_TRACKING",
            }
        )

    # Carrier tracking (shipment) is authoritative over the order record.
    delivered_raw = ship_delivered_raw or order_delivered_raw
    estimated_raw = (
        ship_data.get("estimated_delivery_date")
        or order_report.order_data.get("order_estimated_delivery_date")
    )
    delivered_day = _parse_date(delivered_raw)
    estimated_day = _parse_date(estimated_raw)

    detected_issue: str | None = None
    late_days = 0
    if delivered_day is not None and estimated_day is not None:
        late_days = (delivered_day - estimated_day).days
        if late_days > 0:
            # Seller vs logistics: compare exact timestamps (date AND time).
            handed_dt = _parse_dt(
                ship_data.get("handed_to_carrier_at")
                or order_report.order_data.get("order_delivered_carrier_date")
            )
            shipping_limit = (
                order_report.latest_shipping_limit
                or _parse_dt(ship_data.get("shipping_limit_date"))
            )
            if handed_dt is not None and shipping_limit is not None and handed_dt > shipping_limit:
                detected_issue = "late_delivery_seller"
            else:
                detected_issue = "late_delivery_logistics"
        else:
            # Delivered on or before the estimated date -> customer claim is contradicted.
            detected_issue = "unsupported_claim"

    decision_code = detected_issue.upper() if detected_issue else "SHIPMENT_INCONCLUSIVE"
    _emit_handoff(trace, cid, "shipment-agent", decision_code)
    return ShipmentReport(
        found=True,
        shipment_id=shipment_id,
        carrier_id=carrier_id,
        shipment_data=ship_data,
        data_conflicts=conflicts,
        detected_issue=detected_issue,
        late_days=max(0, late_days),
        evidence_refs=_unique(refs),
    )


async def run_policy_agent(
    case: dict[str, Any],
    topics: list[str],
    gateway: ResilientGateway,
    trace: TraceWriter,
) -> PolicyReport:
    """Policy specialist agent: fetches applicable business policies via MCP."""
    cid = case["case_id"]
    unique_topics = _unique(topics)
    if not unique_topics:
        return PolicyReport()

    _emit_assign(trace, cid, "policy-agent", f"APPLY_POLICY_{unique_topics[0].upper()}")
    policies: dict[str, dict[str, Any]] = {}
    refs: list[str] = []
    for topic in unique_topics:
        ev = await gateway.call("get_policy", case_id=cid, topic=topic)
        _emit_consumed(trace, cid, "policy-agent", "get_policy", ev)
        policies[topic] = ev["data"]
        refs.append(ev["evidence_ref"])

    trace.emit(
        case_id=cid,
        event_type="policy_decided",
        actor="policy-agent",
        decision_code=f"POLICY_{'_'.join(t.upper() for t in unique_topics)}"[:80],
        evidence_refs=_unique(refs)[:20],
    )
    _emit_handoff(trace, cid, "policy-agent", "POLICY_APPLIED")
    return PolicyReport(topics=unique_topics, policies=policies, evidence_refs=_unique(refs))


def run_verifier(
    *,
    case_id: str,
    draft: dict[str, Any],
    issued_refs: set[str],
    known_entities: dict[str, set[str]],
    trace: TraceWriter,
) -> dict[str, Any]:
    """Verifier agent: cross-checks financial math, evidence provenance, entities, and confidence.

    Never calls MCP tools. Downgrades the draft to ``insufficient_evidence`` if any invariant fails.
    """
    violations: list[str] = []

    assessment = draft["assessment"]
    issue = assessment["primary_issue"]
    status = assessment["case_status"]
    confidence = float(assessment["confidence"])
    fin = draft["financial_resolution"]
    refund_total = _round_brl(fin["recommended_refund_brl"])
    refund_lines = fin["refund_lines"]
    lines_sum = _round_brl(sum(float(line["amount_brl"]) for line in refund_lines))

    # 1. Refund arithmetic consistency.
    if abs(lines_sum - refund_total) > 0.01:
        violations.append("REFUND_SUM_MISMATCH")
    if refund_total < 0 or any(float(line["amount_brl"]) < 0 for line in refund_lines):
        violations.append("NEGATIVE_REFUND")

    # 2. Case status vs financial / action consistency.
    if status == "no_action" and (refund_total > 0 or len(refund_lines) > 0):
        violations.append("NO_ACTION_WITH_REFUND")
    if status == "action_required" and not draft["resolution_actions"]:
        violations.append("ACTION_REQUIRED_WITHOUT_ACTIONS")

    # 3. Evidence provenance (every cited ref must be issued by MCP in this case).
    cited_refs = draft["evidence_refs"]
    invalid_refs = [ref for ref in cited_refs if ref not in issued_refs]
    if invalid_refs:
        violations.append("UNISSUED_EVIDENCE_REF")
    if issued_refs and not cited_refs:
        violations.append("MISSING_EVIDENCE_REF")

    # 4. Affected entities must match evidence observed in this case.
    for key in ("order_ids", "item_ids", "seller_ids", "payment_references", "shipment_ids"):
        observed = known_entities.get(key, set())
        if any(eid not in observed for eid in draft["affected_entities"][key]):
            violations.append(f"UNKNOWN_ENTITY_{key.upper()}")

    # 5. Insufficient evidence invariants.
    if issue == "insufficient_evidence" and (
        status != "needs_investigation" or refund_total > 0 or confidence > 0.45
    ):
        violations.append("INVALID_INSUFFICIENT_EVIDENCE_STATE")

    # 6. Confidence bounds.
    if not (0.0 <= confidence <= 1.0):
        violations.append("CONFIDENCE_OUT_OF_RANGE")

    valid_refs = [ref for ref in cited_refs if ref in issued_refs]

    if violations:
        reason = violations[0]
        downgraded = _build_output(
            case_id=case_id,
            primary_issue="insufficient_evidence",
            case_status="needs_investigation",
            confidence=0.2,
            order_ids=[],
            item_ids=[],
            seller_ids=[],
            payment_references=[],
            shipment_ids=[],
            cause_code=f"VERIFIER_{reason}"[:80],
            responsible_parties=[{"party_type": "unknown", "party_id": None}],
            evidence_refs=valid_refs,
            recommended_refund_brl=0.0,
            refund_lines=[],
            resolution_actions=["ESCALATE_TO_MANUAL_REVIEW"],
            data_conflicts=draft.get("data_conflicts") or [],
        )
        trace.emit(
            case_id=case_id,
            event_type="verification_completed",
            actor="verifier",
            decision_code=f"DOWNGRADED_{reason}"[:80],
            evidence_refs=valid_refs[:20],
            attributes={"passed": False, "violation_count": len(violations)},
        )
        return downgraded

    trace.emit(
        case_id=case_id,
        event_type="verification_completed",
        actor="verifier",
        decision_code="PASS",
        evidence_refs=valid_refs[:20],
        attributes={"passed": True, "violation_count": 0},
    )
    return draft


def _build_output(
    *,
    case_id: str,
    primary_issue: str,
    case_status: str,
    confidence: float,
    order_ids: list[str],
    item_ids: list[str],
    seller_ids: list[str],
    payment_references: list[str],
    shipment_ids: list[str],
    cause_code: str,
    responsible_parties: list[dict[str, Any]],
    evidence_refs: list[str],
    recommended_refund_brl: float,
    refund_lines: list[dict[str, Any]],
    resolution_actions: list[str],
    data_conflicts: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    return {
        "schema_version": OUTPUT_SCHEMA_VERSION,
        "case_id": case_id,
        "assessment": {
            "primary_issue": primary_issue,
            "case_status": case_status,
            "confidence": round(confidence, 4),
        },
        "affected_entities": {
            "order_ids": _unique(order_ids)[:20],
            "item_ids": _unique(item_ids)[:20],
            "seller_ids": _unique(seller_ids)[:20],
            "payment_references": _unique(payment_references)[:20],
            "shipment_ids": _unique(shipment_ids)[:20],
        },
        "root_cause_analysis": {
            "ranked_causes": [{"cause_code": cause_code, "rank": 1}],
            "responsible_parties": responsible_parties[:5],
        },
        "evidence_refs": _unique(evidence_refs)[:30],
        "data_conflicts": data_conflicts or [],
        "financial_resolution": {
            "currency": "BRL",
            "recommended_refund_brl": _round_brl(recommended_refund_brl),
            "refund_lines": refund_lines[:10],
        },
        "resolution_actions": _unique(resolution_actions)[:8],
    }


def _is_delivery_complaint(message: str) -> bool:
    text = message.lower()
    keywords = (
        "late",
        "promised date",
        "package",
        "arrived",
        "never received",
        "shipping",
        "deliver",
    )
    return any(kw in text for kw in keywords)


def _is_refund_status_complaint(message: str) -> bool:
    text = message.lower()
    keywords = ("where is the refund", "haven't received my refund", "refund status")
    return any(kw in text for kw in keywords)


async def solve_case(
    case: dict[str, Any], gateway: ResilientGateway, trace: TraceWriter
) -> dict[str, Any]:
    """Full multi-agent L3A workflow: Coordinator, Specialists, Policy, and Verifier."""
    cid = case["case_id"]
    message = str(case.get("customer_message") or "")
    issued_refs: set[str] = set()
    known_entities: dict[str, set[str]] = {
        "order_ids": set(),
        "item_ids": set(),
        "seller_ids": set(),
        "payment_references": set(),
        "shipment_ids": set(),
    }

    # 1. Order / Item agent
    order_report = await run_order_agent(case, gateway, trace)
    issued_refs.update(order_report.evidence_refs)

    if not order_report.found or not order_report.order_id:
        draft = _build_output(
            case_id=cid,
            primary_issue="insufficient_evidence",
            case_status="needs_investigation",
            confidence=0.25,
            order_ids=[],
            item_ids=[],
            seller_ids=[],
            payment_references=[],
            shipment_ids=[],
            cause_code="ORDER_NOT_FOUND",
            responsible_parties=[{"party_type": "unknown", "party_id": None}],
            evidence_refs=order_report.evidence_refs,
            recommended_refund_brl=0.0,
            refund_lines=[],
            resolution_actions=["ESCALATE_TO_MANUAL_REVIEW"],
        )
        return run_verifier(
            case_id=cid,
            draft=draft,
            issued_refs=issued_refs,
            known_entities=known_entities,
            trace=trace,
        )

    order_id = order_report.order_id
    known_entities["order_ids"].add(order_id)
    known_entities["item_ids"].update(order_report.item_ids)
    known_entities["seller_ids"].update(order_report.seller_ids)
    order_status = str(order_report.order_data.get("order_status") or "").lower()

    pay_report: PaymentReport | None = None
    refund_report: RefundReport | None = None
    ship_report: ShipmentReport | None = None
    primary_issue: str | None = None

    # 2. Route to specialist agents based on order state and customer complaint.
    if order_status == "canceled":
        refund_report = await run_refund_agent(case, order_report, gateway, trace)
        issued_refs.update(refund_report.evidence_refs)
        known_entities["payment_references"].update(refund_report.payment_references)
        if refund_report.detected_issue:
            primary_issue = refund_report.detected_issue
        else:
            pay_report = await run_payment_agent(case, order_report, gateway, trace)
            issued_refs.update(pay_report.evidence_refs)
            known_entities["payment_references"].update(pay_report.payment_references)
            primary_issue = pay_report.detected_issue
    elif order_status == "unavailable":
        pay_report = await run_payment_agent(case, order_report, gateway, trace)
        issued_refs.update(pay_report.evidence_refs)
        known_entities["payment_references"].update(pay_report.payment_references)
        primary_issue = pay_report.detected_issue
    elif _is_delivery_complaint(message):
        ship_report = await run_shipment_agent(case, order_report, gateway, trace)
        issued_refs.update(ship_report.evidence_refs)
        if ship_report.shipment_id:
            known_entities["shipment_ids"].add(ship_report.shipment_id)
        primary_issue = ship_report.detected_issue
    elif _is_refund_status_complaint(message):
        refund_report = await run_refund_agent(case, order_report, gateway, trace)
        issued_refs.update(refund_report.evidence_refs)
        known_entities["payment_references"].update(refund_report.payment_references)
        primary_issue = refund_report.detected_issue
    else:
        pay_report = await run_payment_agent(case, order_report, gateway, trace)
        issued_refs.update(pay_report.evidence_refs)
        known_entities["payment_references"].update(pay_report.payment_references)
        primary_issue = pay_report.detected_issue
        if not primary_issue:
            ship_report = await run_shipment_agent(case, order_report, gateway, trace)
            issued_refs.update(ship_report.evidence_refs)
            if ship_report.shipment_id:
                known_entities["shipment_ids"].add(ship_report.shipment_id)
            primary_issue = ship_report.detected_issue

    # 3. Policy agent: consult business policy + data_sources policy on any conflict.
    policy_topics: list[str] = []
    if primary_issue in {"canceled_order_paid", "unavailable_order_paid"}:
        policy_topics.append("refund")
    elif primary_issue in {"duplicate_charge", "payment_mismatch", "valid_split_payment"}:
        policy_topics.append("payments")
    elif primary_issue in {"late_delivery_seller", "late_delivery_logistics", "unsupported_claim"}:
        policy_topics.append("late_delivery")
    elif primary_issue in {"refund_pending", "refund_failed"}:
        policy_topics.append("refund_sla")

    data_conflicts = ship_report.data_conflicts if ship_report else []
    if data_conflicts:
        policy_topics.append("data_sources")

    policy_report = await run_policy_agent(case, policy_topics, gateway, trace)
    issued_refs.update(policy_report.evidence_refs)

    # Collect all consumed evidence refs and entity IDs.
    all_refs = list(order_report.evidence_refs)
    payment_refs: list[str] = []
    shipment_ids: list[str] = []
    if refund_report:
        all_refs.extend(refund_report.evidence_refs)
        payment_refs.extend(refund_report.payment_references)
    if pay_report:
        all_refs.extend(pay_report.evidence_refs)
        payment_refs.extend(pay_report.payment_references)
    if ship_report:
        all_refs.extend(ship_report.evidence_refs)
        if ship_report.shipment_id:
            shipment_ids.append(ship_report.shipment_id)
    all_refs.extend(policy_report.evidence_refs)

    # 4. Assemble draft output per verified policy rules.
    if primary_issue == "duplicate_charge" and pay_report is not None:
        refund_lines = [
            {
                "reason_code": "DUPLICATE_CAPTURE_REFUND",
                "amount_brl": _round_brl(float(p["payment_value"])),
                "entity_id": str(p["payment_reference"]),
            }
            for p in pay_report.duplicate_captures
        ]
        draft = _build_output(
            case_id=cid,
            primary_issue="duplicate_charge",
            case_status="action_required",
            confidence=0.95,
            order_ids=[order_id],
            item_ids=order_report.item_ids,
            seller_ids=order_report.seller_ids,
            payment_references=payment_refs,
            shipment_ids=shipment_ids,
            cause_code="DUPLICATE_PAYMENT_CAPTURE",
            responsible_parties=[{"party_type": "payment_provider", "party_id": None}],
            evidence_refs=all_refs,
            recommended_refund_brl=pay_report.duplicate_refund_brl,
            refund_lines=refund_lines,
            resolution_actions=["REFUND_DUPLICATE_CAPTURE"],
            data_conflicts=data_conflicts,
        )
    elif primary_issue == "canceled_order_paid" and pay_report is not None:
        draft = _build_output(
            case_id=cid,
            primary_issue="canceled_order_paid",
            case_status="action_required",
            confidence=0.95,
            order_ids=[order_id],
            item_ids=order_report.item_ids,
            seller_ids=order_report.seller_ids,
            payment_references=payment_refs,
            shipment_ids=shipment_ids,
            cause_code="CANCELED_ORDER_STILL_CHARGED",
            responsible_parties=[{"party_type": "platform", "party_id": None}],
            evidence_refs=all_refs,
            recommended_refund_brl=pay_report.captured_total_brl,
            refund_lines=[
                {
                    "reason_code": "CANCELED_ORDER_FULL_REFUND",
                    "amount_brl": pay_report.captured_total_brl,
                    "entity_id": order_id,
                }
            ],
            resolution_actions=["ISSUE_FULL_REFUND"],
            data_conflicts=data_conflicts,
        )
    elif primary_issue == "unavailable_order_paid" and pay_report is not None:
        parties = (
            [{"party_type": "seller", "party_id": order_report.seller_ids[0]}]
            if order_report.seller_ids
            else [{"party_type": "platform", "party_id": None}]
        )
        draft = _build_output(
            case_id=cid,
            primary_issue="unavailable_order_paid",
            case_status="action_required",
            confidence=0.95,
            order_ids=[order_id],
            item_ids=order_report.item_ids,
            seller_ids=order_report.seller_ids,
            payment_references=payment_refs,
            shipment_ids=shipment_ids,
            cause_code="UNAVAILABLE_ORDER_STILL_CHARGED",
            responsible_parties=parties,
            evidence_refs=all_refs,
            recommended_refund_brl=pay_report.captured_total_brl,
            refund_lines=[
                {
                    "reason_code": "UNAVAILABLE_ORDER_FULL_REFUND",
                    "amount_brl": pay_report.captured_total_brl,
                    "entity_id": order_id,
                }
            ],
            resolution_actions=["ISSUE_FULL_REFUND"],
            data_conflicts=data_conflicts,
        )
    elif primary_issue == "payment_mismatch" and pay_report is not None:
        entity_id = payment_refs[0] if len(payment_refs) == 1 else order_id
        draft = _build_output(
            case_id=cid,
            primary_issue="payment_mismatch",
            case_status="action_required",
            confidence=0.94,
            order_ids=[order_id],
            item_ids=order_report.item_ids,
            seller_ids=order_report.seller_ids,
            payment_references=payment_refs,
            shipment_ids=shipment_ids,
            cause_code="PAYMENT_OVERCHARGE_MISMATCH",
            responsible_parties=[{"party_type": "payment_provider", "party_id": None}],
            evidence_refs=all_refs,
            recommended_refund_brl=pay_report.overcharge_brl,
            refund_lines=[
                {
                    "reason_code": "OVERCHARGE_DIFFERENCE_REFUND",
                    "amount_brl": pay_report.overcharge_brl,
                    "entity_id": entity_id,
                }
            ],
            resolution_actions=["REFUND_OVERCHARGE_DIFFERENCE"],
            data_conflicts=data_conflicts,
        )
    elif primary_issue == "valid_split_payment" and pay_report is not None:
        draft = _build_output(
            case_id=cid,
            primary_issue="valid_split_payment",
            case_status="no_action",
            confidence=0.95,
            order_ids=[order_id],
            item_ids=order_report.item_ids,
            seller_ids=order_report.seller_ids,
            payment_references=payment_refs,
            shipment_ids=shipment_ids,
            cause_code="VALID_SPLIT_PAYMENT_CONFIRMED",
            responsible_parties=[{"party_type": "customer", "party_id": None}],
            evidence_refs=all_refs,
            recommended_refund_brl=0.0,
            refund_lines=[],
            resolution_actions=["EXPLAIN_VALID_SPLIT_PAYMENT"],
            data_conflicts=data_conflicts,
        )
    elif primary_issue == "refund_failed" and refund_report is not None:
        failed_total = _round_brl(
            sum(float(r.get("amount", 0.0)) for r in refund_report.failed_refunds)
        )
        refund_lines = [
            {
                "reason_code": "FAILED_REFUND_REISSUE",
                "amount_brl": _round_brl(float(r.get("amount", 0.0))),
                "entity_id": str(r.get("refund_id") or order_id),
            }
            for r in refund_report.failed_refunds
        ]
        draft = _build_output(
            case_id=cid,
            primary_issue="refund_failed",
            case_status="action_required",
            confidence=0.95,
            order_ids=[order_id],
            item_ids=order_report.item_ids,
            seller_ids=order_report.seller_ids,
            payment_references=payment_refs,
            shipment_ids=shipment_ids,
            cause_code="REFUND_FAILED_BY_PAYMENT_PROVIDER",
            responsible_parties=[{"party_type": "payment_provider", "party_id": None}],
            evidence_refs=all_refs,
            recommended_refund_brl=failed_total,
            refund_lines=refund_lines,
            resolution_actions=["REISSUE_REFUND"],
            data_conflicts=data_conflicts,
        )
    elif primary_issue == "refund_pending" and refund_report is not None:
        draft = _build_output(
            case_id=cid,
            primary_issue="refund_pending",
            case_status="no_action",
            confidence=0.94 if refund_report.within_sla else 0.75,
            order_ids=[order_id],
            item_ids=order_report.item_ids,
            seller_ids=order_report.seller_ids,
            payment_references=payment_refs,
            shipment_ids=shipment_ids,
            cause_code="REFUND_PENDING_WITHIN_SLA",
            responsible_parties=[{"party_type": "payment_provider", "party_id": None}],
            evidence_refs=all_refs,
            recommended_refund_brl=0.0,
            refund_lines=[],
            resolution_actions=["INFORM_CUSTOMER_REFUND_EXPECTED_DATE"],
            data_conflicts=data_conflicts,
        )
    elif primary_issue == "late_delivery_seller" and ship_report is not None:
        parties = (
            [{"party_type": "seller", "party_id": sid} for sid in order_report.seller_ids[:5]]
            if order_report.seller_ids
            else [{"party_type": "seller", "party_id": None}]
        )
        draft = _build_output(
            case_id=cid,
            primary_issue="late_delivery_seller",
            case_status="action_required",
            confidence=0.92 if data_conflicts else 0.95,
            order_ids=[order_id],
            item_ids=order_report.item_ids,
            seller_ids=order_report.seller_ids,
            payment_references=payment_refs,
            shipment_ids=shipment_ids,
            cause_code="SELLER_LATE_CARRIER_HANDOFF",
            responsible_parties=parties,
            evidence_refs=all_refs,
            recommended_refund_brl=order_report.total_freight_brl,
            refund_lines=[
                {
                    "reason_code": "LATE_DELIVERY_FREIGHT_REFUND",
                    "amount_brl": order_report.total_freight_brl,
                    "entity_id": order_id,
                }
            ],
            resolution_actions=["REFUND_SHIPPING_FEE"],
            data_conflicts=data_conflicts,
        )
    elif primary_issue == "late_delivery_logistics" and ship_report is not None:
        draft = _build_output(
            case_id=cid,
            primary_issue="late_delivery_logistics",
            case_status="action_required",
            confidence=0.92 if data_conflicts else 0.95,
            order_ids=[order_id],
            item_ids=order_report.item_ids,
            seller_ids=order_report.seller_ids,
            payment_references=payment_refs,
            shipment_ids=shipment_ids,
            cause_code="LOGISTICS_TRANSIT_DELAY",
            responsible_parties=[
                {"party_type": "logistics_provider", "party_id": ship_report.carrier_id}
            ],
            evidence_refs=all_refs,
            recommended_refund_brl=order_report.total_freight_brl,
            refund_lines=[
                {
                    "reason_code": "LATE_DELIVERY_FREIGHT_REFUND",
                    "amount_brl": order_report.total_freight_brl,
                    "entity_id": order_id,
                }
            ],
            resolution_actions=["REFUND_SHIPPING_FEE"],
            data_conflicts=data_conflicts,
        )
    elif primary_issue == "unsupported_claim" and ship_report is not None:
        draft = _build_output(
            case_id=cid,
            primary_issue="unsupported_claim",
            case_status="no_action",
            confidence=0.95,
            order_ids=[order_id],
            item_ids=order_report.item_ids,
            seller_ids=order_report.seller_ids,
            payment_references=payment_refs,
            shipment_ids=shipment_ids,
            cause_code="DELIVERY_ON_TIME_CLAIM_UNSUPPORTED",
            responsible_parties=[{"party_type": "customer", "party_id": None}],
            evidence_refs=all_refs,
            recommended_refund_brl=0.0,
            refund_lines=[],
            resolution_actions=["CLOSE_UNSUPPORTED_CLAIM"],
            data_conflicts=data_conflicts,
        )
    else:
        draft = _build_output(
            case_id=cid,
            primary_issue="insufficient_evidence",
            case_status="needs_investigation",
            confidence=0.3,
            order_ids=[order_id],
            item_ids=order_report.item_ids,
            seller_ids=order_report.seller_ids,
            payment_references=payment_refs,
            shipment_ids=shipment_ids,
            cause_code="INSUFFICIENT_EVIDENCE_TO_CONCLUDE",
            responsible_parties=[{"party_type": "unknown", "party_id": None}],
            evidence_refs=all_refs,
            recommended_refund_brl=0.0,
            refund_lines=[],
            resolution_actions=["ESCALATE_TO_MANUAL_REVIEW"],
            data_conflicts=data_conflicts,
        )

    # 5. Verifier cross-check before finalizing.
    return run_verifier(
        case_id=cid,
        draft=draft,
        issued_refs=issued_refs,
        known_entities=known_entities,
        trace=trace,
    )
