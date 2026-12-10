"""Minimal MCP Apps host web demo for ``case-review`` (in-process MCP Client + iframe sandbox).

Run:
    python advanced/mcp_apps/host_demo.py
Then open http://127.0.0.1:8012
"""

from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path
from typing import Any

import uvicorn
from mcp import Client
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import HTMLResponse, JSONResponse, Response
from starlette.routing import Route

ROOT = Path(__file__).resolve().parents[2]
if str(Path(__file__).resolve().parent) not in sys.path:
    sys.path.insert(0, str(Path(__file__).resolve().parent))

from server import UI_RESOURCE_URI, build_server  # noqa: E402

HOST_HTML = """<!DOCTYPE html>
<html lang="vi">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <title>MCP Apps Host · Case Review</title>
  <style>
    * { box-sizing: border-box; }
    body {
      margin: 0;
      font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif;
      background: #0f172a;
      color: #e2e8f0;
      display: grid;
      grid-template-columns: 290px 1fr;
      min-height: 100vh;
    }
    aside {
      border-right: 1px solid #1e293b;
      padding: 16px;
      display: flex;
      flex-direction: column;
      gap: 10px;
      max-height: 100vh;
      overflow-y: auto;
    }
    aside h1 { font-size: 16px; margin: 0; color: #f8fafc; }
    aside p { font-size: 12px; color: #94a3b8; margin: 0; }
    .case-item {
      text-align: left;
      width: 100%;
      padding: 9px 10px;
      border-radius: 8px;
      border: 1px solid #334155;
      background: #1e293b;
      color: #e2e8f0;
      cursor: pointer;
      font-size: 12px;
    }
    .case-item.active { border-color: #38bdf8; background: #1e3a5f; }
    .case-item strong { display: block; font-size: 13px; }
    .case-item span { color: #94a3b8; }
    main {
      padding: 18px;
      display: flex;
      flex-direction: column;
      gap: 12px;
      background: #f1f5f9;
      color: #0f172a;
    }
    .toolbar {
      display: flex;
      justify-content: space-between;
      align-items: center;
      font-size: 13px;
      color: #334155;
    }
    iframe {
      width: 100%;
      min-height: 680px;
      border: 1px solid #cbd5e1;
      border-radius: 12px;
      background: #fff;
    }
    .log {
      font-family: ui-monospace, Menlo, monospace;
      font-size: 11px;
      background: #0f172a;
      color: #93c5fd;
      padding: 10px 12px;
      border-radius: 8px;
      max-height: 130px;
      overflow-y: auto;
      white-space: pre-wrap;
    }
  </style>
</head>
<body>
  <aside>
    <h1>MCP Apps Host · case-review</h1>
    <p>Iframe sandbox + JSON-RPC postMessage (ext-apps 2026-01-26)</p>
    <div id="case-list">Loading cases...</div>
  </aside>
  <main>
    <div class="toolbar">
      <div id="host-status">Host: waiting for ui/initialize...</div>
      <div id="flagged-count">Flagged: 0</div>
    </div>
    <iframe id="app-frame" sandbox="allow-scripts" title="MCP App Case Review"></iframe>
    <div id="rpc-log" class="log"></div>
  </main>
  <script>
    (function () {
      "use strict";
      const iframe = document.getElementById("app-frame");
      const logEl = document.getElementById("rpc-log");
      const statusEl = document.getElementById("host-status");
      const listEl = document.getElementById("case-list");
      const flaggedEl = document.getElementById("flagged-count");
      let appReady = false;
      let activeCase = "L3A_MOCK_022";

      function appendLog(line) {
        logEl.textContent += line + "\\n";
        logEl.scrollTop = logEl.scrollHeight;
      }

      const preloaded = window.__PRELOADED__ || null;

      async function apiCall(toolName, args) {
        if (preloaded) {
          if (toolName === "list_cases") return preloaded.list_cases;
          if (toolName === "list_flagged") return preloaded.list_flagged;
          if (toolName === "review_case" && args && args.case_id === preloaded.case_id) {
            return preloaded.review_case;
          }
        }
        const resp = await fetch("/api/tools/call", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ name: toolName, arguments: args || {} })
        });
        return await resp.json();
      }

      async function refreshCases() {
        const res = await apiCall("list_cases", {});
        const cases = (res.structuredContent && res.structuredContent.cases) || [];
        const flagged = await apiCall("list_flagged", {});
        const flaggedCount = (flagged.structuredContent && flagged.structuredContent.count) || 0;
        flaggedEl.textContent = "Flagged: " + flaggedCount;

        while (listEl.firstChild) listEl.removeChild(listEl.firstChild);
        // Put 3 highlight cases on top for easy demo browsing.
        const featured = ["L3A_MOCK_022", "L3A_MOCK_007", "L3A_MOCK_004"];
        const ordered = [
          ...cases.filter((c) => featured.includes(c.case_id)),
          ...cases.filter((c) => !featured.includes(c.case_id))
        ];
        ordered.slice(0, 25).forEach((c) => {
          const btn = document.createElement("button");
          btn.type = "button";
          btn.className = "case-item" + (c.case_id === activeCase ? " active" : "");
          const strong = document.createElement("strong");
          strong.textContent = c.case_id + (c.flags && c.flags.length ? " [FLAGGED]" : "");
          const span = document.createElement("span");
          const amt = Number(c.recommended_refund_brl).toFixed(2);
          span.textContent = c.primary_issue + " · R$ " + amt;
          btn.appendChild(strong);
          btn.appendChild(span);
          btn.addEventListener("click", () => openCase(c.case_id));
          listEl.appendChild(btn);
        });
      }

      async function openCase(caseId) {
        activeCase = caseId;
        if (appReady) {
          appendLog("Host -> View: ui/notifications/tool-input (" + caseId + ")");
          iframe.contentWindow.postMessage({
            jsonrpc: "2.0",
            method: "ui/notifications/tool-input",
            params: { arguments: { case_id: caseId } }
          }, "*");
          const result = (preloaded && caseId === preloaded.case_id)
            ? preloaded.review_case
            : await apiCall("review_case", { case_id: caseId });
          appendLog("Host -> View: ui/notifications/tool-result (" + caseId + ")");
          iframe.contentWindow.postMessage({
            jsonrpc: "2.0",
            method: "ui/notifications/tool-result",
            params: result
          }, "*");
        }
        await refreshCases();
      }

      window.addEventListener("message", async (event) => {
        if (event.source !== iframe.contentWindow) return;
        const msg = event.data;
        if (!msg || msg.jsonrpc !== "2.0") return;

        if (msg.method === "ui/initialize") {
          const pv = msg.params && msg.params.protocolVersion;
          appendLog("View -> Host: ui/initialize (" + pv + ")");
          iframe.contentWindow.postMessage({
            jsonrpc: "2.0",
            id: msg.id,
            result: {
              protocolVersion: "2026-01-26",
              hostInfo: { name: "day24-basic-host", version: "0.1.0" },
              hostCapabilities: { serverTools: {} }
            }
          }, "*");
        } else if (msg.method === "ui/notifications/initialized") {
          appendLog("View -> Host: ui/notifications/initialized");
          appReady = true;
          statusEl.textContent = "Host: connected to ui://case-review/review.html";
          await openCase(activeCase);
        } else if (msg.method === "ui/notifications/size-changed") {
          const h = msg.params && msg.params.height;
          if (h && h > 200) iframe.style.height = Math.min(1400, h) + "px";
          appendLog("View -> Host: ui/notifications/size-changed (height=" + h + ")");
        } else if (msg.method === "tools/call") {
          const p = msg.params || {};
          appendLog("View -> Host: tools/call " + p.name + " " + JSON.stringify(p.arguments));
          const res = await apiCall(p.name, p.arguments || {});
          iframe.contentWindow.postMessage({ jsonrpc: "2.0", id: msg.id, result: res }, "*");
          await refreshCases();
        }
      });

      async function boot() {
        if (preloaded && preloaded.ui_html) {
          activeCase = preloaded.case_id || activeCase;
          iframe.srcdoc = preloaded.ui_html;
        } else {
          const resp = await fetch("/api/ui-resource");
          const html = await resp.text();
          iframe.srcdoc = html;
        }
        await refreshCases();
      }
      boot();
    })();
  </script>
</body>
</html>
"""


def create_host_app(root: Path | None = None) -> Starlette:
    mcp_server = build_server(root or ROOT)

    async def index(request: Request) -> HTMLResponse:
        snap_cid = request.query_params.get("snapshot")
        if not snap_cid:
            return HTMLResponse(HOST_HTML)
        async with Client(mcp_server) as client:
            ui_res = await client.read_resource(UI_RESOURCE_URI)
            cases_res = await client.call_tool("list_cases", {})
            flagged_res = await client.call_tool("list_flagged", {})
            review_res = await client.call_tool("review_case", {"case_id": snap_cid})
        preloaded = {
            "case_id": snap_cid,
            "ui_html": ui_res.contents[0].text,
            "list_cases": json.loads(cases_res.model_dump_json(by_alias=True)),
            "list_flagged": json.loads(flagged_res.model_dump_json(by_alias=True)),
            "review_case": json.loads(review_res.model_dump_json(by_alias=True)),
        }
        script = (
            "<script>window.__PRELOADED__ = "
            + json.dumps(preloaded, ensure_ascii=False).replace("</", "<\\/")
            + ";</script>"
        )
        delay_img = '<img src="/api/delay-pixel" alt="" style="display:none" />'
        return HTMLResponse(
            HOST_HTML.replace("<script>", delay_img + "\n  " + script + "\n  <script>", 1)
        )

    async def delay_pixel(_request: Request) -> Response:
        await asyncio.sleep(0.5)
        # 1x1 transparent PNG
        png = (
            b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01"
            b"\x08\x06\x00\x00\x00\x1f\x15\xc4\x89\x00\x00\x00\nIDATx\x9cc\x00\x01"
            b"\x00\x00\x05\x00\x01\r\n-\xb4\x00\x00\x00\x00IEND\xaeB`\x82"
        )
        return Response(content=png, media_type="image/png")

    async def ui_resource(_request: Request) -> HTMLResponse:
        async with Client(mcp_server) as client:
            res = await client.read_resource(UI_RESOURCE_URI)
            html = res.contents[0].text
        return HTMLResponse(html)

    async def call_tool(request: Request) -> JSONResponse:
        body: dict[str, Any] = await request.json()
        name = str(body.get("name") or "")
        arguments = body.get("arguments") or {}
        async with Client(mcp_server) as client:
            result = await client.call_tool(name, arguments)
            payload = json.loads(result.model_dump_json(by_alias=True))
        return JSONResponse(payload)

    return Starlette(
        routes=[
            Route("/", index),
            Route("/api/delay-pixel", delay_pixel),
            Route("/api/ui-resource", ui_resource),
            Route("/api/tools/call", call_tool, methods=["POST"]),
        ]
    )


if __name__ == "__main__":
    uvicorn.run(create_host_app(), host="127.0.0.1", port=8012)
