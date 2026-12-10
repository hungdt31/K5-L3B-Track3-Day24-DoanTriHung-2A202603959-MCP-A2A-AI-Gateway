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

Mỗi case: lời khách nói gì, agent nào gọi tool nào, `evidence_ref` nào, kết luận và confidence.

### 3.1 Một case `insufficient_evidence`

<điền case_id và phân tích>

### 3.2 Một case có `data_conflicts`

<điền case_id và phân tích>

### 3.3 Một case bạn làm sai hoặc không chắc

<điền case_id, vì sao sai hoặc không chắc, sẽ sửa thế nào>

## 4. Giới hạn

Bài là **mô phỏng**. Với mỗi phần, nêu một hệ quả cụ thể cho kết luận của bạn:

| Phần mô phỏng | Hệ quả cho kết luận |
|---|---|
| Dữ liệu theo cấu trúc Olist, có tình huống được tiêm thêm | <điền> |
| Lời khiếu nại sinh từ mẫu câu | <điền> |
| Gateway chạy local, lỗi tiêm ngẫu nhiên theo `--fault-rate` | <điền> |
| Chấm bằng scorer so với đáp án có sẵn | <điền> |

## 5. Ghi nhận hỗ trợ

AI đã dùng (công cụ, cho phần nào), tài liệu đã đọc, người đã trao đổi:

<điền>

## 6. Bonus (nếu làm)

<điền: bài nào, thư mục `advanced/...`, cách chạy, ảnh chụp hoặc GIF, test>
