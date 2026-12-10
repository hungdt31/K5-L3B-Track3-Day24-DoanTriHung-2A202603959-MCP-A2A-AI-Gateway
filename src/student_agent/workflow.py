from __future__ import annotations

import json
from typing import Any

from .resilience import ResilientGateway
from .trace import TraceWriter


async def solve_case(
    case: dict[str, Any], gateway: ResilientGateway, trace: TraceWriter
) -> dict[str, Any]:
    """Implement the L3A coordinator and specialist-agent workflow here.

    The starter kit intentionally does not generate a fallback answer: submitting an
    invented answer or evidence reference would violate the evidence contract.

    ``gateway`` is idempotent and retries transient failures (see resilience.py):
    - ``await gateway.call(...)`` raises ``GatewayError`` when a source stays unreachable;
      the CLI then writes an ``insufficient_evidence`` fallback for the case.
    - ``await gateway.try_call(...)`` returns a ``ToolOutcome`` instead, so an agent can
      degrade (e.g. ``needs_investigation``) while keeping the evidence it did receive.
    An optional LLM goes through ``llm_gateway.build_llm_gateway_from_env()`` and must always
    be given a rule-based ``fallback``.
    """
    del trace
    cid = case["case_id"]
    order_id = case["referenced_order_ids"][0] if case.get("referenced_order_ids") else ""

    order = await gateway.call("get_order", case_id=cid, order_id=order_id)
    payments = await gateway.call("get_payments", case_id=cid, order_id=order_id)
    shipment = await gateway.call("get_shipment", case_id=cid, order_id=order_id)

    print(f"=== {cid} / order_id={order_id} ===")
    print("get_order:", json.dumps(order, ensure_ascii=False, indent=2))
    print("get_payments:", json.dumps(payments, ensure_ascii=False, indent=2))
    print("get_shipment:", json.dumps(shipment, ensure_ascii=False, indent=2))

    raise NotImplementedError("Implement the L3A multi-agent workflow in solve_case()")
