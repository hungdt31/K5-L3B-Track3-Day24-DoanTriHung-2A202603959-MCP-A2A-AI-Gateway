# Architecture Record · Day 24 · Track 3

Tài liệu mô tả kiến trúc hệ thống multi-agent điều tra khiếu nại thương mại điện tử cài đặt trong `src/student_agent/workflow.py`, chạy trên hạ tầng MCP Evidence Gateway (`ResilientGateway`, `TraceWriter`, `Contracts`).

## 1. System overview

Luồng xử lý từng case từ `inputs/<case_id>.json` qua các agent chuyên trách, verifier, output và trace:

```mermaid
flowchart TB
    IN[/"inputs/<case_id>.json"/] --> CLI["day24 run (CLI)<br/>case_received / case_finalized"]
    CLI --> COORD["Coordinator (solve_case)<br/>điều phối theo order_status & lời khiếu nại"]

    COORD -- "task_assigned" --> ORD["Order/Item Agent<br/>get_order, get_order_items"]
    ORD -- "handoff (ORDER_NOT_FOUND)" --> VER
    ORD -- "handoff (ORDER_FOUND_*)" --> COORD

    COORD -- "task_assigned" --> REF["Refund Agent<br/>get_refunds"]
    COORD -- "task_assigned" --> PAY["Payment Agent<br/>get_payments"]
    COORD -- "task_assigned" --> SHIP["Shipment Agent<br/>get_shipment"]
    COORD -- "task_assigned" --> POL["Policy Agent<br/>get_policy(topic)"]

    ORD & REF & PAY & SHIP & POL -- "gateway.call()" --> RG["ResilientGateway<br/>idempotency · retry(3) · backoff · timeout(60s)"]
    RG -- "MCP HTTP + Bearer MCP_API_KEY" --> MCP["MCP Evidence Gateway<br/>day24 mock-server"]

    REF & PAY & SHIP & POL -- "handoff + evidence_ref" --> COORD
    COORD -- "draft + issued_refs + known_entities" --> VER["Verifier (run_verifier)<br/>kiểm 6 bất biến, không gọi tool"]
    VER -- "verification_completed (PASS / DOWNGRADED_*)" --> OUT[/"outputs/<case_id>.json & traces/trace.jsonl"/]
```

Nguyên tắc cốt lõi:
- Toàn bộ dữ liệu nghiệp vụ đi qua MCP (`ResilientGateway`); không đọc trực tiếp file của server (`mock-data/world.json`, `audit.jsonl`).
- Coordinator và Verifier không gọi MCP tool trực tiếp; mỗi agent chuyên trách chỉ gọi đúng nhóm tool của miền mình.
- Mọi quyết định điều phối, tiêu thụ bằng chứng, áp chính sách và kiểm chéo đều được ghi thành sự kiện quan sát được trong `traces/trace.jsonl`.

## 2. Agent ownership

| Actor | Input | Trách nhiệm | Tool được phép gọi | Output / Handoff |
| --- | --- | --- | --- | --- |
| `coordinator` | `case` (`case_id`, `customer_message`, `received_at`, `referenced_order_ids`) | Điều phối thứ tự agent theo `order_status` và nội dung khiếu nại; tổng hợp draft output `l3a-output-v2`; chuyển verifier kiểm chéo | Không gọi tool | Emit `task_assigned`; gọi `run_verifier`; trả dict output đã kiểm |
| `order-agent` | `case_id`, `referenced_order_ids[0]` | Tra cứu trạng thái đơn hàng, danh sách item, `seller_ids`, tổng tiền hàng + phí ship (`expected_total_brl`), `total_freight_brl` và `latest_shipping_limit` | `get_order`, `get_order_items` | `OrderReport`; handoff `NO_ORDER_ID`, `ORDER_NOT_FOUND`, hoặc `ORDER_FOUND_<STATUS>` |
| `refund-agent` | `case_id`, `order_id`, `received_at` | Kiểm tra bản ghi hoàn tiền (`failed` vs `pending`) và đối chiếu `received_at` với `expected_by` (SLA 15 ngày) | `get_refunds` | `RefundReport`; handoff `REFUND_FAILED`, `REFUND_PENDING`, hoặc `NO_REFUND_RECORD` |
| `payment-agent` | `case_id`, `OrderReport` | Phân tích các giao dịch `captured`: phát hiện trùng `authorization_id + payment_value`, đơn `canceled`/`unavailable` đã thu tiền, thu thừa (`captured > expected`), hoặc thanh toán tách hợp lệ | `get_payments` | `PaymentReport`; handoff `DUPLICATE_CHARGE`, `CANCELED_ORDER_PAID`, `UNAVAILABLE_ORDER_PAID`, `PAYMENT_MISMATCH`, `VALID_SPLIT_PAYMENT`, hoặc `NO_PAYMENT_ISSUE` |
| `shipment-agent` | `case_id`, `OrderReport` | Kiểm tra vận đơn, phát hiện xung đột `order.order_delivered_customer_date` vs `shipment.delivered_at`, tính giao trễ theo ngày lịch và phân lỗi seller/logistics theo timestamp `handed_to_carrier_at > latest_shipping_limit` | `get_shipment` | `ShipmentReport` (kèm `data_conflicts`); handoff `SHIPMENT_NOT_FOUND`, `LATE_DELIVERY_SELLER`, `LATE_DELIVERY_LOGISTICS`, `UNSUPPORTED_CLAIM`, hoặc `SHIPMENT_INCONCLUSIVE` |
| `policy-agent` | `case_id`, danh sách `topics` cần tra | Lấy luật nghiệp vụ chính thức (`refund`, `payments`, `late_delivery`, `refund_sla`) và luật nguồn ưu tiên (`data_sources` khi có xung đột) | `get_policy` | `PolicyReport`; emit `policy_decided`; handoff `POLICY_APPLIED` |
| `verifier` | `draft`, `issued_refs`, `known_entities` | Kiểm chéo 6 bất biến về toán học hoàn tiền, trạng thái/hành động, nguồn gốc `evidence_ref`, phạm vi entity và ngưỡng confidence; hạ cấp nếu vi phạm | Không gọi tool | Output giữ nguyên (`PASS`) hoặc hạ cấp về `insufficient_evidence` (`DOWNGRADED_<REASON>`); emit `verification_completed` |

## 3. Giao tiếp giữa các agent

- **Correlation & phạm vi**: Mọi lời gọi tool và mọi event trace đều mang `case_id` hiện tại. Kết thúc mỗi case, CLI gọi `gateway.forget_case(case_id)` để xóa cache theo case, đảm bảo dữ liệu và `evidence_ref` không bao giờ rò rỉ chéo case.
- **Message envelope nội bộ**: Coordinator truyền `case` và `OrderReport` (dataclass có kiểu rõ ràng) cho từng specialist, và nhận lại `OrderReport`, `RefundReport`, `PaymentReport`, `ShipmentReport`, `PolicyReport` (mỗi report đóng gói dữ liệu đã chuẩn hóa, `detected_issue` và danh sách `evidence_refs` đã tiêu thụ).
- **Điều kiện handoff và định tuyến có thứ tự (DAG, không vòng lặp)**:
  1. Luôn chạy `order-agent` đầu tiên. Nếu `found=false` hoặc thiếu `order_id` → dừng ngay, chuyển thẳng sang `verifier` với kết luận `insufficient_evidence` kèm ref `found=false`.
  2. Nếu `order_status == "canceled"`: chạy `refund-agent` trước; chỉ chuyển sang `payment-agent` khi `refunds == []` (tránh nhầm `refund_pending`/`refund_failed` với `canceled_order_paid`).
  3. Nếu `order_status == "unavailable"`: chạy `payment-agent`.
  4. Nếu `order_status == "delivered"` (hoặc trạng thái khác): định tuyến theo nhóm từ khóa khiếu nại (`_is_delivery_complaint` → `shipment-agent`; `_is_refund_status_complaint` → `refund-agent`; còn lại → `payment-agent`, chỉ kiểm thêm `shipment-agent` nếu `payment-agent` không thấy lỗi thanh toán).
  5. Chạy `policy-agent` một lần duy nhất cho các topic liên quan (+ `data_sources` nếu có `data_conflicts`), rồi chuyển `verifier` một lần duy nhất.
- **Chống vòng lặp & timeout**: Đồ thị gọi agent là DAG hữu hạn (tối đa 5 bước agent/case, không có nhánh quay lui). Mỗi lời gọi MCP chịu giới hạn `call_timeout = 60.0s` và `max_attempts = 3` tại `ResilientGateway`.
- **Trace quan sát được**: Chỉ ghi `event_type`, `actor`, `target`, `tool_name`, `decision_code`, `evidence_refs` và cờ `attributes` (`passed`, `violation_count`); tuyệt đối không ghi lời khách, prompt hay chain-of-thought.

## 4. Evidence lifecycle

1. **Thu nhận & kiểm tra hợp đồng**: `MCPGateway` (bên trong `ResilientGateway`) xác thực mọi phản hồi MCP theo `contracts/schemas/mcp-evidence-response-v1.schema.json` trước khi trả về cho agent. Phản hồi sai schema bị phân loại `ErrorKind.INVALID_RESPONSE` và không được dùng.
2. **Ghi nhận tiêu thụ**: Ngay khi specialist dùng một kết quả MCP, agent gọi `_emit_consumed` để ghi sự kiện `tool_result_consumed(actor, tool_name, evidence_refs=[evidence_ref])`, đồng thời lưu `evidence_ref` vào danh sách refs của report và tập `issued_refs` của `solve_case`.
3. **Bằng chứng vắng mặt (`found=false`)**: Khi `get_order` hoặc `get_shipment` trả `data.found=false`, server vẫn cấp `evidence_ref` và ghi audit; hệ thống giữ nguyên ref này trong `evidence_refs` của output để chứng minh kết luận `insufficient_evidence`.
4. **Ánh xạ vào output & kiểm chứng**: Chỉ các ref có trong `issued_refs` mới được đưa vào `output["evidence_refs"]` và `verification_completed.evidence_refs` (tối đa 20 ref trên trace event và 30 ref trên output). Khi đóng gói, `day24 package` đối chiếu từng ref với `mock-data/audit.jsonl` để đảm bảo provenance thuộc đúng `case_id` và `MCP_API_KEY`.
5. **Cách ly giữa các case**: `idempotency_key` bao gồm `case_id`, và `gateway.forget_case(case_id)` xóa sạch cache sau khi hoàn tất mỗi case.

## 5. Failure policy

| Failure | Retry? | Fallback | Trace event / code |
| --- | --- | --- | --- |
| MCP timeout / 5xx / 429 | Có: tối đa 3 lần (`max_attempts=3`), exponential backoff (`base_delay=0.5s`, `max_delay=8.0s`) + jitter `±25%`, `call_timeout=60s` (`resilience.py`) | Hết 3 lần thử thì raise `GatewayError(transient)`; CLI ghi `insufficient_evidence_output` (`confidence=0.2`, `refund=0`) | `verification_completed`, `FALLBACK_TOOL_TRANSIENT` |
| Not found (HTTP 404 / `NOT_FOUND_MARKERS`) | Không: lưu cache âm trong `_results` theo `idempotency_key` | `try_call` để agent hạ cấp hoặc CLI fallback; riêng trường hợp MCP trả evidence hợp lệ `data.found=false` thì giữ ref làm bằng chứng vắng mặt | `FALLBACK_TOOL_NOT_FOUND` (nếu error) hoặc `ORDER_NOT_FOUND` + `PASS` (nếu evidence `found=false`) |
| Response sai evidence contract | Không | Raise `GatewayError(invalid_response)`, CLI fallback, không dùng dữ liệu hỏng | `verification_completed`, `FALLBACK_TOOL_INVALID_RESPONSE` |
| LLM lỗi / timeout / JSON hỏng | Failover qua model kế tiếp, circuit breaker (`llm_gateway.py`) | Hệ thống hiện chạy 100% rule-based (`LLM_PROVIDER=""`), không phụ thuộc LLM | Không áp dụng (rule-only) |
| Source conflict (`order.order_delivered_customer_date != shipment.delivered_at`) | Không (đây là mâu thuẫn dữ liệu nghiệp vụ, không phải lỗi mạng) | `shipment-agent` ghi `data_conflicts`, `policy-agent` gọi `get_policy(topic="data_sources")`, chọn `shipment` làm nguồn tin cậy (`AUTHORITATIVE_CARRIER_TRACKING`) và giảm nhẹ `confidence` từ `0.95` xuống `0.92` | `policy_decided` (`POLICY_LATE_DELIVERY_DATA_SOURCES`), `verification_completed` (`PASS`) |
| Invalid specialist result (sai tổng tiền, sai entity, ref lạ, trạng thái mâu thuẫn) | Không | `verifier` từ chối bản nháp và **hạ cấp** toàn bộ case về `insufficient_evidence` / `needs_investigation`, `confidence=0.2`, `recommended_refund_brl=0`, `refund_lines=[]`, `resolution_actions=["ESCALATE_TO_MANUAL_REVIEW"]`, chỉ giữ ref hợp lệ trong `issued_refs` | `verification_completed`, `DOWNGRADED_<VIOLATION>` (`attributes.passed=false`) |

Kiểm thử offline: `day24 simulate` và `pytest -q` (65 test). Mọi retry đều có giới hạn và idempotent; không bao giờ biến dữ liệu thiếu thành phỏng đoán.

## 6. Verification invariants

Trước khi finalize mỗi case, `run_verifier()` trong `src/student_agent/workflow.py` kiểm tra 6 bất biến bắt buộc:

1. **Money totals (`REFUND_SUM_MISMATCH`, `NEGATIVE_REFUND`)**: `round(sum(line.amount_brl for line in refund_lines), 2) == round(recommended_refund_brl, 2)` (sai số ≤ `0.01`), và mọi giá trị tiền đều `>= 0`.
2. **Responsibility / action consistency (`NO_ACTION_WITH_REFUND`, `ACTION_REQUIRED_WITHOUT_ACTIONS`)**: Nếu `case_status == "no_action"` thì `recommended_refund_brl == 0` và `refund_lines == []`; nếu `case_status == "action_required"` thì `resolution_actions` không được rỗng.
3. **Evidence ownership (`UNISSUED_EVIDENCE_REF`, `MISSING_EVIDENCE_REF`)**: Mọi `evidence_ref` trong `output["evidence_refs"]` phải nằm trong tập `issued_refs` thực sự nhận từ MCP trong cùng `case_id`; nếu đã gọi MCP thành công thì `evidence_refs` không được rỗng.
4. **Entity scope (`UNKNOWN_ENTITY_*`)**: Mọi ID trong `affected_entities` (`order_ids`, `item_ids`, `seller_ids`, `payment_references`, `shipment_ids`) phải thuộc tập `known_entities` đã quan sát trực tiếp từ evidence của case đó.
5. **Insufficient evidence invariants (`INVALID_INSUFFICIENT_EVIDENCE_STATE`)**: Khi `primary_issue == "insufficient_evidence"`, bắt buộc `case_status == "needs_investigation"`, `recommended_refund_brl == 0` và `confidence <= 0.45`.
6. **Confidence bounds (`CONFIDENCE_OUT_OF_RANGE`)**: `0.0 <= confidence <= 1.0`.

Ngoài ra, ngay sau khi `solve_case` trả về, CLI kiểm tra JSON Schema đối chiếu `contracts/schemas/l3a-output-v2.schema.json` và khớp `case_id`; `TraceWriter.emit()` kiểm tra từng dòng trace theo `contracts/schemas/trace-event-v1.schema.json`.

## 7. Reproducibility

- **Chế độ suy luận & cấu hình**: Hệ thống chạy hoàn toàn xác định (deterministic rule-based, `LLM_PROVIDER=""`), không phụ thuộc LLM ngoài và không dùng nguồn ngẫu nhiên trong `workflow.py`. Ngẫu nhiên duy nhất nằm ở jitter retry trong `ResilientGateway` và lỗi tiêm `--fault-rate` của `day24 mock-server`.
- **Môi trường & dependency pinning**: Python `3.14` (tương thích `>=3.11`), môi trường ảo `.venv`, cài bằng `python -m pip install -e ".[dev]"` theo ràng buộc phiên bản trong `pyproject.toml` (`httpx2>=2,<3`, `jsonschema[format]>=4.25,<5`, `mcp>=2,<3`, `python-dotenv>=1.1,<2`, `pytest>=8.4,<9`, `ruff>=0.12,<1`).
- **Concurrency & giới hạn tài nguyên**: Xử lý tuần tự từng case trong 1 tiến trình asyncio trên CPU (không cần GPU), bộ nhớ thấp; thời gian chạy 100 case ở `fault=0` ~5 giây (389 calls), ở `fault=0.2` ~64 giây (475 calls do backoff). Giới hạn schema: tối đa 30 `evidence_refs`/output, 20 `evidence_refs`/trace event, 10 `refund_lines`, 8 `resolution_actions`.
- **Lệnh tái lập kết quả** (từ thư mục gốc repo, đã kích hoạt `.venv`, có `.env` hợp lệ nhưng không commit `.env`):

```sh
sh scripts/download_data.sh
pytest -q
day24 mock-server                  # terminal 1 (không --fault-rate)
day24 run --note "final"           # terminal 2
day24 validate
day24 simulate
day24 package
day24 verify --mssv 2A202603959
```
