# Báo cáo Day 24 · Track 3 · Doan Tri Hung · 2A202603959

Fork: https://github.com/hungdt31/K5-L3B-Track3-Day24-DoanTriHung-2A202603959-MCP-A2A-AI-Gateway

## 0. Dự đoán (viết và commit TRƯỚC khi chạy thí nghiệm)

Commit dự đoán: `3cb179c` (`2026-12-10T18:07:52+07:00`, trước lần chạy `fault=0` lúc `2026-12-10T11:08:16Z` tức `18:08:16+07:00`).

| Điều kiện | Dự đoán `retries` | Dự đoán `fallback_cases` | Vì sao |
|---|---|---|---|
| `fault=0` | 0 | 0 | Server không tiêm lỗi 503 (`fault_rate=0`), toàn bộ 389 logical request thành công ngay lần thử đầu tiên (`attempt 1`), không cần retry và không có case nào rơi vào fallback. |
| `fault=0.05` | 15–25 (kỳ vọng ~20) | 0 (tối đa 1) | Với `RetryPolicy(max_attempts=3)` (tối đa 2 retry/request), số retry kỳ vọng trên 389 request là `389 × (0.05 + 0.05²) ≈ 20.4`. Xác suất cạn cả 3 lần thử chỉ là `0.05³ = 0.000125` (~0.05 case), nên retry che được gần như toàn bộ lỗi 503. |
| `fault=0.2` | 80–105 (kỳ vọng ~93) | 2–5 (kỳ vọng ~3) | Số retry kỳ vọng trên 389 request là `389 × (0.2 + 0.2²) ≈ 93.4`. Xác suất một request lỗi cả 3 lần liên tiếp tăng lên `0.2³ = 0.008` (~3.1 request), khiến `gateway.call()` ném `GatewayError` và CLI chuyển khoảng 2–5 case sang fallback `insufficient_evidence`. |

Sau khi chạy: dự đoán nào sai, sai vì cơ chế gì?

- Ở điều kiện `fault=0`, kết quả thực đo khớp hoàn toàn dự đoán: `retries = 0`, `fallback_cases = 0` trên `389` requests.
- Ở điều kiện `fault=0.2`, kết quả thực đo khớp đúng trung tâm dự đoán: `retries = 93` (dự đoán 80–105, kỳ vọng ~93) và `fallback_cases = 3` (dự đoán 2–5, kỳ vọng ~3). Ngoài ra, `requests` giảm từ `389` (ở `fault=0`) xuống `382` (ở `fault=0.2`) vì 3 case fallback dừng sớm giữa chừng, bỏ qua 7 lời gọi MCP phía sau (`L3A_MOCK_060` dừng ở `get_shipment`, bỏ qua 1 gọi `get_policy`; `L3A_MOCK_082` và `L3A_MOCK_088` dừng ngay ở `get_order`, mỗi case bỏ qua 3 gọi phía sau).
- Dự đoán lệch ở điều kiện `fault=0.05`: thực đo `retries = 34` cao hơn khoảng dự đoán `15–25` (dù `fallback_cases = 0` vẫn đúng dự đoán). Nguyên nhân là sai số ngẫu nhiên (biến động nhị thức) của một lần lấy mẫu `N = 389` phép thử độc lập ở `p = 0.05`, cộng thêm hiệu ứng dây chuyền khi các lần retry đầu tiếp tục chịu cùng xác suất lỗi `0.05` ở lần thử thứ 2, khiến tổng tỷ lệ lỗi quan sát trong lần chạy này là `34 / 423 ≈ 8.0%`.

## 1. Thí nghiệm độ bền

Số lấy từ `results/runs.csv` (cột `note`, `requests`, `server_calls`, `retries`, `failures`,
`fallback_cases`).

| `note` | `workflow_sha` | `requests` | `server_calls` | `retries` | `failures` | `fallback_cases` |
|---|---|---|---|---|---|---|
| `fault=0` | `a8a203b61bb7` | 389 | 389 | 0 | 0 | 0 |
| `fault=0.05` | `a8a203b61bb7` | 389 | 423 | 34 | 0 | 0 |
| `fault=0.2` | `a8a203b61bb7` | 382 | 475 | 93 | 3 | 3 |

Giải thích bằng số (nêu metric và điều kiện cho mọi so sánh):

- **Retry che được lỗi tới mức `fault` nào?** Ở điều kiện `fault=0.05`, cơ chế `RetryPolicy(max_attempts=3)` hấp thụ hoàn toàn toàn bộ `34` lỗi 503 (`retries = 34`, `failures = 0`, `fallback_cases = 0`), giữ `fallback_cases = 0` giống mức nền `fault=0` (`retries = 0`, `fallback_cases = 0`). Đến điều kiện `fault=0.2`, retry vẫn xử lý được phần lớn lỗi (`retries = 93`), nhưng bắt đầu xuất hiện `failures = 3` (lỗi `transient` 503 cạn cả 3 lần thử) dẫn tới `fallback_cases = 3` trên 100 case.
- **Vì sao `server_calls` lớn hơn `requests` khi có lỗi, và lớn hơn bao nhiêu?** Trong `ResilientGateway`, mỗi logical request chỉ tăng `requests` thêm `1`, nhưng mỗi lần thử lại sau lỗi 503 lại gửi thêm `1` call thực tới MCP server nên `server_calls = requests + retries` (khi `cache_hits = 0`). Cụ thể: ở `fault=0`, `server_calls = 389` bằng `requests = 389` (chênh `0`); ở `fault=0.05`, `server_calls = 423` lớn hơn `requests = 389` đúng `34` call (tăng `8.7%`, bằng đúng `retries = 34`); ở `fault=0.2`, `server_calls = 475` lớn hơn `requests = 382` đúng `93` call (tăng `24.3%`, bằng đúng `retries = 93`).
- **Case nào bị fallback ở `fault=0.2`, và điều đó ảnh hưởng gì tới kết luận của case?** Ở điều kiện `fault=0.2`, 3 case rơi vào fallback là `L3A_MOCK_060` (`get_shipment` lỗi 503 sau 3 lần thử), `L3A_MOCK_082` (`get_order` lỗi 503 sau 3 lần thử) và `L3A_MOCK_088` (`get_order` lỗi 503 sau 3 lần thử). Khi `gateway.call()` ném `GatewayError`, CLI ghi `insufficient_evidence_output` (`primary_issue = "insufficient_evidence"`, `case_status = "needs_investigation"`, `confidence = 0.2`, `recommended_refund_brl = 0`, `evidence_refs = []`). Cơ chế này ngăn hệ thống đoán mò hay bịa `evidence_ref` khi mất nguồn dữ liệu, nhưng làm cả 3 case mất kết luận nghiệp vụ thật (không xác định được số tiền hoàn và bên chịu trách nhiệm, nên bị 0 điểm nghiệp vụ nếu nộp output của lần chạy `fault=0.2`).

## 2. Naive so với resilient (`day24 simulate`)

```text
scenario           naive   calls | resilient calls retry dedup llm           detail
-----------------------------------------------------------------------------------
happy_path         OK          4 | OK            4     0     0 -             
transient_timeout  CRASH       2 | OK            3     1     0 -             naive: TimeoutError: MCP tool get_payments timed out
server_503_twice   CRASH       1 | OK            4     2     0 -             naive: RuntimeError: MCP tool get_order failed: 503 service unavailable
hung_call          OK          2 | OK            3     1     0 -             
full_outage        CRASH       2 | FALLBACK      4     2     0 -             transient -> insufficient_evidence
not_found          CRASH       1 | FALLBACK      1     0     0 -             not_found -> insufficient_evidence
bad_response       CRASH       2 | FALLBACK      2     0     0 -             invalid_response -> insufficient_evidence
duplicate_calls    OK          5 | OK            2     0     3 -             
llm_primary_down   CRASH       1 | OK            1     0     0 secondary     naive: LLMError: overloaded
llm_bad_json       CRASH       1 | OK            1     0     0 secondary     naive: ValueError: no JSON object in response
llm_all_down       CRASH       1 | FALLBACK      1     0     0 rule_fallback LLM down -> rule
```

Một kịch bản naive crash hoặc gọi trùng, và cơ chế nào trong `resilience.py` sửa nó:

- **Kịch bản naive crash (`server_503_twice`)**: Ở kịch bản `server_503_twice`, hệ `naive` crash ngay ở lần gọi đầu tiên (`calls = 1`, `RuntimeError: MCP tool get_order failed: 503 service unavailable`). Trong `src/student_agent/resilience.py`, hàm `classify()` nhận diện chuỗi `"503"` / `"unavailable"` trong `TRANSIENT_MARKERS` thành `ErrorKind.TRANSIENT`, sau đó `ResilientGateway._call_with_retry()` áp dụng `RetryPolicy(max_attempts=3)` với exponential backoff có jitter (`RetryPolicy.delay()`) để thử lại tối đa 2 lần (`retry = 2`, tổng `calls = 4`), giúp hệ `resilient` trả về `OK` thay vì crash.
- **Kịch bản gọi trùng (`duplicate_calls`)**: Hệ `naive` gửi đủ `5` server call cho các truy vấn lặp lại; hệ `resilient` tính `idempotency_key(case_id, tool_name, arguments)` và lưu kết quả trong `self._results` kết hợp gộp truy vấn đồng thời qua `self._inflight` trong `ResilientGateway.call()`, khử trùng `dedup = 3` lời gọi thừa và chỉ gửi `2` server call thực tế.

## 3. Phân tích 3 case

Mỗi case trích dẫn đúng `evidence_ref`, quyết định và `confidence` từ lần chạy cuối `--note "final"` (`fault=0`, `workflow_sha=a8a203b61bb7`).

### 3.1 Một case `insufficient_evidence`

- **Case ID:** `L3A_MOCK_007` (kênh `chat`, `received_at = 2018-06-01T00:00:00Z`, `referenced_order_ids = ["17730abfa8d9d28e57620c6e99043790"]`).
- **Lời khách:** *"I paid for order 17730abfa8d9d28e57620c6e99043790 and never heard back. What happened?"*
- **Luồng agent & tool:** `coordinator` giao `LOOKUP_ORDER` cho `order-agent` → `order-agent` gọi `get_order(order_id="17730abfa8d9d28e57620c6e99043790")` và nhận kết quả `data.found = false` kèm cảnh báo `"entity not found in source system"` → ghi `tool_result_consumed` với `evidence_ref = ev_MOCK_9bukphmflTDN6wcM6hS1BmDsVbwyb5ws` → handoff `ORDER_NOT_FOUND` về `coordinator` → `verifier` kiểm 6 bất biến và ghi `verification_completed (PASS)`.
- **Kết luận & lý do:** `primary_issue = "insufficient_evidence"`, `case_status = "needs_investigation"`, `confidence = 0.25`, `recommended_refund_brl = 0.0`, `affected_entities` để trống, `resolution_actions = ["ESCALATE_TO_MANUAL_REVIEW"]`. Kết luận này không phải `unsupported_claim` vì không có bằng chứng phủ định lời khách — mà chỉ có **bằng chứng của sự vắng mặt** (`found=false`) chứng minh đơn không tồn tại trong hệ thống nguồn. Do đó không được tự ý hoàn tiền hay đóng khiếu nại.

### 3.2 Một case có `data_conflicts`

- **Case ID:** `L3A_MOCK_022` (kênh `email`, `received_at = 2017-05-19T18:30:02Z`, `referenced_order_ids = ["e6b23db78d4473c921fb9315e04b5c0f"]`).
- **Lời khách:** *"Order e6b23db78d4473c921fb9315e04b5c0f arrived 11 days late. I want compensation."*
- **Luồng agent & tool:**
  1. `order-agent` gọi `get_order` (`ev_MOCK_sqeRfb902m8FDxmePuSaYB9p5uUt9Kus`) và `get_order_items` (`ev_MOCK_3XNLEMApiLjFOe4-BIgrGaxapxC4S5Sq`): đơn ở trạng thái `delivered`, gồm 2 item từ 2 seller (`c1d1ebb4745cc43cb6f05e9c8a705c9a`, `cac4c8e7b1ca6252d8f20b2fc1a2e4af`), `shipping_limit_date = 2017-04-26 21:01:54`, tổng phí vận chuyển `19.21 + 13.44 = 32.65 BRL`, `order_delivered_customer_date = 2017-05-17 09:30:02`, `order_estimated_delivery_date = 2017-05-12 00:00:00`.
  2. `shipment-agent` gọi `get_shipment` (`ev_MOCK_01zANFUpyb9sDv2kuGiEe6X0J_pCWQw0`, `shp_11877dc23be99ccb`): ghi nhận `delivered_at = 2017-05-18 18:30:02` (khác với `2017-05-17 09:30:02` trong bảng `order`), `handed_to_carrier_at = 2017-05-04 11:36:47`.
  3. `policy-agent` gọi `get_policy(topic="late_delivery")` (`ev_MOCK_Ch1xi-OmTim92iBEcysAuxWEhA7mVQoY`) và `get_policy(topic="data_sources")` (`ev_MOCK_quThoa1Rz9xiOpE_TDewiSZ0G6H46EyT`). Theo chính sách `data_sources`, dữ liệu tracking của hãng vận chuyển (`shipment`) là nguồn tin cậy hơn bảng `order`.
  4. `verifier` xác nhận toàn bộ 5 ref, tổng tiền và entity đều hợp lệ (`verification_completed: PASS`).
- **Kết luận & lý do:** Ghi nhận `data_conflicts = [{field: "delivered_at", sources: ["order", "shipment"], selected_source: "shipment", resolution_code: "AUTHORITATIVE_CARRIER_TRACKING"}]`. Theo nguồn `shipment`, đơn giao ngày `2017-05-18` (trễ 6 ngày lịch so với hạn `2017-05-12`, khác với con số 11 ngày khách khai), và thời điểm bàn giao `2017-05-04 11:36:47` muộn hơn `shipping_limit_date = 2017-04-26 21:01:54` → `primary_issue = "late_delivery_seller"`, `case_status = "action_required"`, `confidence = 0.92` (giảm 0.03 so với `0.95` của case không có xung đột nguồn), hoàn tổng phí ship `32.65 BRL`, bên chịu trách nhiệm là cả 2 seller.

### 3.3 Một case bạn làm sai hoặc không chắc

- **Case ID:** `L3A_MOCK_004` (kênh `email`, `received_at = 2017-09-24T20:50:12Z`, `referenced_order_ids = ["cdcdab9c657011a188471120c6c6accf"]`).
- **Lời khách:** *"My order cdcdab9c657011a188471120c6c6accf was canceled and I still haven't received my refund."*
- **Sai lầm ban đầu (ở vòng Checkpoint 3, `workflow_sha=93672ba5a7f0`):** Ở bản đầu chỉ có `order-agent` và `payment-agent`, hệ thống thấy `order_status = "canceled"` và có giao dịch `captured` nên đã gán sai `L3A_MOCK_004` (cùng 17 case hoàn tiền khác, đẩy số `canceled_order_paid` lên `28` thay vì `10`) thành `canceled_order_paid` với đề xuất hoàn mới `276.48 BRL`. Sai lầm xuất phát từ việc kiểm `get_payments` mà không kiểm tra `get_refunds` trước cho đơn đã hủy.
- **Cách sửa & kết quả ở bản cuối (`workflow_sha=a8a203b61bb7`):**
  1. Bổ sung `refund-agent` và đặt quy tắc định tuyến: mọi đơn `order_status = "canceled"` đều đi qua `refund-agent` (`get_refunds`) trước, chỉ chuyển sang `payment-agent` khi `refunds == []`.
  2. Trên `L3A_MOCK_004`, `order-agent` gọi `get_order` (`ev_MOCK_9UN_X0lIIRPVBG1Tkzoj3gGt6IfI3FIX`) và `get_order_items` (`ev_MOCK_px-6FHdbeyqRWVgp-tzLCyi3LMIyU3p-`); `refund-agent` gọi `get_refunds` (`ev_MOCK_NGxDudJ-Aw3LA0pX_8fm38dACXqShq4n`) thấy bản ghi `rf_ae86a1be1a1e77d0` đang `status = "pending"`, `amount = 276.48`, `expected_by = 2017-10-02 20:50:12` (lớn hơn `received_at = 2017-09-24T20:50:12Z`, còn trong SLA 15 ngày); `policy-agent` gọi `get_policy(topic="refund_sla")` (`ev_MOCK_Rq0zmSVKzY-IQTaP60UH2N55xrrtqV-S`).
  3. Kết luận sau khi sửa: `primary_issue = "refund_pending"`, `case_status = "no_action"`, `confidence = 0.94`, `recommended_refund_brl = 0.0`, `resolution_actions = ["INFORM_CUSTOMER_REFUND_EXPECTED_DATE"]`, tránh rủi ro hoàn tiền trùng cho khách.

## 4. Giới hạn

Bài là **mô phỏng**. Với mỗi phần, nêu một hệ quả cụ thể cho kết luận của bạn:

| Phần mô phỏng | Hệ quả cho kết luận |
|---|---|
| Dữ liệu theo cấu trúc Olist, có tình huống được tiêm thêm | Dữ liệu đơn hàng lịch sử 2016–2018 kết hợp các tình huống hoàn tiền, trừ trùng, thu thừa và xung đột ngày giao được sinh bổ sung có cấu trúc sạch và phân bố cân bằng (9–10 case/loại); trên sàn thật, tỷ lệ mất cân bằng lớp cao hơn nhiều và xuất hiện các ngoại lệ nghiệp vụ như hoàn tiền một phần, chargeback hoặc đa tiền tệ khiến bộ luật hiện tại không đủ bao phủ. |
| Lời khiếu nại sinh từ mẫu câu | Tin nhắn khách đều bằng tiếng Anh, tuân theo vài mẫu câu cố định và luôn kèm sẵn `referenced_order_ids` đúng 1 đơn hàng; vì vậy định tuyến bằng từ khóa (`_is_delivery_complaint`, `_is_refund_status_complaint`) đạt độ chính xác cao trong bài lab nhưng sẽ dễ định tuyến nhầm với tin nhắn thực tế đa ngôn ngữ, sai chính tả, thiếu mã đơn hoặc gộp nhiều khiếu nại trong cùng một ticket. |
| Gateway chạy local, lỗi tiêm ngẫu nhiên theo `--fault-rate` | Lỗi 503 được tiêm độc lập theo phân phối Bernoulli ở `fault=0.05` và `fault=0.2` với độ trễ `0 ms` trên `127.0.0.1`; trong môi trường phân tán thật, lỗi thường xảy ra theo cụm kéo dài (correlated outage, thundering herd, nghẽn từng dịch vụ riêng biệt), nên `RetryPolicy(max_attempts=3)` có thể không đủ che lỗi nếu không có circuit breaker hoặc hàng đợi xử lý lại bất đồng bộ. |
| Chấm bằng scorer so với đáp án có sẵn | Scorer đánh giá theo đáp án chuẩn hóa của 11 nhãn `primary_issue`, tổng tiền hoàn và schema JSON, không đo được chất lượng giao tiếp với khách hàng, mức độ ưu tiên SLA hay rủi ro gian lận tinh vi mà nhân viên CSKH thật phải cân nhắc trước khi duyệt hoàn tiền. |

## 5. Ghi nhận hỗ trợ

AI đã dùng (công cụ, cho phần nào), tài liệu đã đọc, người đã trao đổi:

- **Công cụ AI đã dùng:** Antigravity (Google DeepMind) hỗ trợ thiết lập môi trường (Checkpoint 1), kiểm tra dữ liệu mẫu qua MCP (Checkpoint 2), cấu trúc các hàm agent và verifier trong `src/student_agent/workflow.py` (Checkpoint 3–4), chạy và tổng hợp số liệu thí nghiệm độ bền (Checkpoint 5), rà soát `ARCHITECTURE.md` và báo cáo (Checkpoint 6). Mọi đoạn code trong `workflow.py`, các quyết định phân loại nghiệp vụ và số liệu báo cáo đều đã được đọc hiểu, đối chiếu với `results/runs.csv` và kiểm chứng bằng `day24 validate`, `day24 verify`, `pytest`.
- **Tài liệu đã đọc:** `README.md`, `CHECKPOINTS.md`, `RUBRIC.md`, `RULES.md`, `SUBMISSION.md`, `docs/GUIDE.md`, `docs/mock-server.md`, `contracts/schemas/l3a-output-v2.schema.json`, `contracts/schemas/trace-event-v1.schema.json`, `src/student_agent/resilience.py`, `src/student_agent/verify.py`.
- **Người đã trao đổi:** Không có (làm bài cá nhân độc lập).

## 6. Bonus (nếu làm)

Đã hoàn thiện cả **2 bài tập nâng cao** trong thư mục `advanced/` (hướng dẫn chạy chi tiết tại [advanced/README.md](../../advanced/README.md)), không sửa `src/student_agent/workflow.py` và không trộn dữ liệu demo vào bài nộp chính.

### 6.1 Bài 1 · MCP Apps (`advanced/mcp_apps/`)

- **Thành phần:** MCP server `case-review` ([server.py](../../advanced/mcp_apps/server.py)), giao diện tự chứa [review.html](../../advanced/mcp_apps/review.html) (`text/html;profile=mcp-app`, JSON-RPC `postMessage` chỉ nhận `event.source === window.parent`, chỉ dùng `textContent`, không CDN) và web host iframe sandbox ([host_demo.py](../../advanced/mcp_apps/host_demo.py)).
- **Tiêu chí đạt được:**
  - `list_tools` khai báo `review_case` (`_meta.ui.resourceUri = "ui://case-review/review.html"`), `flag_case` (`_meta.ui.visibility = ["app"]`), `list_cases` và `list_flagged`.
  - `review_case` kiểm tra chéo `evidence_refs` với `tool_result_consumed` trong trace để gắn cờ `"không liên kết"` khi thiếu liên kết.
  - Validate `case_id` bằng `CASE_ID_PATTERN` (chặn `../secrets`) và `reason_code` theo `^[A-Z][A-Z0-9_]{2,79}$`.
  - `flag_case` ghi idempotent vào `review/flags.jsonl`, chỉ đọc trên `outputs/` và `traces/`.
- **Kiểm thử in-process (`mcp.Client`):** `pytest -q advanced/mcp_apps/test_case_review.py` → **4 passed**.
- **Cách chạy demo:** `python advanced/mcp_apps/host_demo.py` rồi mở `http://127.0.0.1:8012` (đã duyệt 3 case `L3A_MOCK_004`, `L3A_MOCK_007`, `L3A_MOCK_022` và đánh dấu `L3A_MOCK_022` với `DATA_CONFLICT_REVIEW`).

![MCP Apps Case Review UI](../../advanced/screenshots/mcp-apps-case-review.png)

### 6.2 Bài 2 · AG-UI (`advanced/ag_ui/`)

- **Thành phần:** Backend SSE (`ag-ui-protocol 1.0`, [app.py](../../advanced/ag_ui/app.py)) dùng `ObservingGateway` và `ObservingTrace` bọc `solve_case` (ghi trace demo riêng tại `traces/agui-trace.jsonl`), cùng frontend 2 khung tự parse SSE + JSON Patch ([index.html](../../advanced/ag_ui/index.html)).
- **Tiêu chí đạt được:**
  - Đúng thứ tự sự kiện `RUN_STARTED` → `STATE_SNAPSHOT` → `STEP_STARTED`/`STEP_FINISHED` & `TOOL_CALL_START`/`ARGS`/`END`/`RESULT` (chỉ gửi `{evidence_ref, domain, found, retries}`, không lộ toàn bộ dữ liệu) & `STATE_DELTA` → `TEXT_MESSAGE_START`/`CONTENT`/`END` → `RUN_FINISHED`.
  - Áp tuần tự `STATE_SNAPSHOT` + mọi `STATE_DELTA` tái dựng đúng `status = "done"`, `output.case_id` và đầy đủ 6 loại sự kiện trace (`case_received`, `task_assigned`, `tool_result_consumed`, `handoff`, `verification_completed`, `case_finalized`).
  - Chat tiếp theo trong cùng `threadId` trả lời hoàn toàn từ `output` đã có (`"Hoàn bao nhiêu?"`, `"Ai chịu trách nhiệm?"`, `"Bằng chứng nào?"`).
  - Solver ném ngoại lệ (như `NotImplementedError`) kết thúc ngay bằng `RUN_ERROR`, không treo stream.
- **Kiểm thử thứ tự sự kiện:** `pytest -q advanced/ag_ui/test_agui.py` → **2 passed** (bao gồm giả lập lỗi 503 retry trên `get_shipment`).
- **Cách chạy demo:** chạy `day24 mock-server --fault-rate 0.05` rồi `python advanced/ag_ui/app.py` và mở `http://127.0.0.1:8013`.

![AG-UI Timeline and Chat UI](../../advanced/screenshots/ag-ui-timeline-chat.png)
