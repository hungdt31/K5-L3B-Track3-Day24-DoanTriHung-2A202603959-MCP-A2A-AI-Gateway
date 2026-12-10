# Bài tập nâng cao (Bonus) · Day 24 · Track 3

Thư mục này chứa cả hai bài tập nâng cao theo [01-mcp-apps.md](../docs/advanced/01-mcp-apps.md) và [02-ag-ui.md](../docs/advanced/02-ag-ui.md), giữ nguyên `src/student_agent/workflow.py` và không trộn dữ liệu demo vào kết quả nộp bài chính.

## Cài đặt

```sh
source .venv/bin/activate
python -m pip install -e ".[dev,advanced]"
```

## Chạy toàn bộ test (bài chính + bonus)

```sh
pytest -q
pytest -q advanced/mcp_apps/test_case_review.py advanced/ag_ui/test_agui.py
ruff check advanced/
```

---

## Bài 1 · MCP Apps (`advanced/mcp_apps/`)

MCP server `case-review` (extension `io.modelcontextprotocol/ui`, `mcp.server.apps.Apps`):
- **Chỉ đọc** `outputs/` và `traces/trace.jsonl`; không gọi Evidence Gateway, không sửa `outputs/`.
- Tool `review_case(case_id)` gắn `_meta.ui.resourceUri = "ui://case-review/review.html"`, phát hiện cả `evidence_ref` không liên kết với `tool_result_consumed`.
- Tool `flag_case(case_id, reason_code)` chỉ cho UI gọi (`_meta.ui.visibility = ["app"]`), ghi idempotent vào `review/flags.jsonl`.
- Tool `list_cases()` và `list_flagged()` cho model.
- UI tự chứa trong `advanced/mcp_apps/review.html` (MIME `text/html;profile=mcp-app`, giao thức JSON-RPC qua `postMessage`, chỉ nhận `event.source === window.parent`, chỉ dùng `textContent`, không CDN, không `innerHTML`).

**Chạy MCP server (streamable-http):**

```sh
python advanced/mcp_apps/server.py
```

**Chạy demo web host (iframe sandbox + JSON-RPC bridge, cổng 8012):**

```sh
python advanced/mcp_apps/host_demo.py
# Mở http://127.0.0.1:8012
```

**Test client in-process (`mcp.Client`):**

```sh
pytest -q advanced/mcp_apps/test_case_review.py
```

---

## Bài 2 · AG-UI (`advanced/ag_ui/`)

Ứng dụng web 2 khung (**Timeline điều tra** + **Chat theo thời gian thực**), stream sự kiện `ag-ui-protocol` qua SSE (`POST /api/agui`):
- Bọc `ResilientGateway` và `TraceWriter` bằng `ObservingGateway` và `ObservingTrace` mà **không sửa `solve_case`**.
- Ghi trace demo riêng ra `traces/agui-trace.jsonl` (không trộn vào `traces/trace.jsonl`).
- Phát đúng thứ tự: `RUN_STARTED` → `STATE_SNAPSHOT` → `STEP_*` / `TOOL_CALL_*` (chỉ trả tóm tắt `{evidence_ref, domain, found, retries}`) / `STATE_DELTA` → `TEXT_MESSAGE_*` → `RUN_FINISHED` (hoặc kết thúc ngay bằng `RUN_ERROR` khi solver ném lỗi).
- Chat tiếp theo trong cùng `threadId` trả lời hoàn toàn từ `output` đã có.

**Chạy demo (cần `day24 mock-server` đang chạy):**

```sh
# Terminal 1 (có thể thêm --fault-rate 0.05 để quan sát retry trên UI)
day24 mock-server --fault-rate 0.05

# Terminal 2
python advanced/ag_ui/app.py
# Mở http://127.0.0.1:8013
```

**Test thứ tự sự kiện, JSON Patch, follow-up chat và `RUN_ERROR`:**

```sh
pytest -q advanced/ag_ui/test_agui.py
```

---

## Ảnh chụp giao diện

- MCP Apps (`case-review`): [screenshots/mcp-apps-case-review.png](screenshots/mcp-apps-case-review.png)
- AG-UI (`timeline + chat`): [screenshots/ag-ui-timeline-chat.png](screenshots/ag-ui-timeline-chat.png)
