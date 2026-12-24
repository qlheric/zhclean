"""纯标准库本地轻量离线演示台（zhclean serve）。

F: 提供零依赖、零外链的本地 Web 演示工作台：加载药企样例/上传本地 CSV/JSONL、切换预设、测试 YAML 守卫、实时查看报告与导出 Receipt
R: governance/io_table.py、governance/engine.py、governance/receipt.py、governance/reporter.py、governance/policy.py
A: create_server(host="127.0.0.1", port=8765) / run_server(...)
S: 默认仅绑定 127.0.0.1；全程纯内存 dry-run，绝不修改磁盘文件；HTML 零外链
"""

from __future__ import annotations

import json
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

from .. import __version__
from .engine import govern_table
from .io_table import get_pharma_demo_csv, get_pharma_demo_table, load_tabular
from .policy import PolicyViolationError, load_policy
from .receipt import build_receipt
from .reporter import render_html_report

MAX_BODY_BYTES = 5 * 1024 * 1024  # 5 MB 上限防止误传超大文件


def _workbench_html() -> str:
    return f"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>zhclean v{__version__} · 本地离线数据治理演示台</title>
<style>
:root {{
  --bg: #f1f5f9;
  --surface: #ffffff;
  --ink: #0f172a;
  --muted: #475569;
  --border: #cbd5e1;
  --navy: #0b2545;
  --blue: #1d4ed8;
  --red: #b91c1c;
  --red-bg: #fef2f2;
  --mono: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
  --sans: system-ui, -apple-system, "PingFang SC", "Microsoft YaHei", sans-serif;
}}
* {{ box-sizing: border-box; }}
body {{ margin: 0; font-family: var(--sans); background: var(--bg); color: var(--ink); font-size: 14px; }}
header {{ background: var(--navy); color: #fff; padding: 16px 24px; display: flex; justify-content: space-between; align-items: center; flex-wrap: wrap; gap: 10px; }}
header h1 {{ margin: 0; font-size: 18px; }}
header span {{ font-size: 12px; color: #cbd5e1; }}
main {{ max-width: 1320px; margin: 18px auto 36px auto; padding: 0 18px; display: grid; grid-template-columns: 380px 1fr; gap: 16px; }}
@media (max-width: 960px) {{ main {{ grid-template-columns: 1fr; }} }}
.card {{ background: var(--surface); border: 1px solid var(--border); border-radius: 10px; padding: 16px; }}
.card h2 {{ margin: 0 0 12px 0; font-size: 15px; color: var(--navy); }}
label {{ display: block; font-size: 12px; font-weight: 700; color: var(--muted); margin: 10px 0 4px 0; }}
select, textarea, input[type="file"] {{ width: 100%; border: 1px solid var(--border); border-radius: 6px; padding: 8px; font-family: var(--mono); font-size: 12px; }}
textarea {{ resize: vertical; }}
.btn-row {{ display: flex; flex-wrap: wrap; gap: 8px; margin-top: 12px; }}
button {{ background: var(--blue); color: #fff; border: none; border-radius: 6px; padding: 8px 13px; font-weight: 600; cursor: pointer; font-size: 13px; }}
button.sec {{ background: #334155; }}
button.out {{ background: #fff; color: var(--ink); border: 1px solid var(--border); }}
button:disabled {{ opacity: 0.5; cursor: not-allowed; }}
.err-box {{ display: none; margin-top: 12px; padding: 10px 12px; border-radius: 8px; background: var(--red-bg); border: 1px solid #fecaca; color: var(--red); font-size: 13px; }}
iframe {{ width: 100%; height: 780px; border: 1px solid var(--border); border-radius: 8px; background: #fff; }}
</style>
</head>
<body>
<header>
  <h1>zhclean v{__version__} · 企业级严监管数据治理演示台（本地离线 Dry-Run）</h1>
  <span>仅监听本地回环 · 零外链 · 绝不改写原文件</span>
</header>
<main>
  <section class="card">
    <h2>1. 数据源与三层治理策略</h2>
    <div class="btn-row">
      <button id="btn-demo" class="sec">加载内置药企临床/批记录样例</button>
    </div>
    <label for="file-input">或上传本地 CSV / JSONL 文件（纯内存预览）</label>
    <input id="file-input" type="file" accept=".csv,.jsonl,.txt" />

    <label for="fmt-select">输入格式</label>
    <select id="fmt-select">
      <option value="csv">CSV</option>
      <option value="jsonl">JSONL（宽表对象）</option>
    </select>

    <label for="preset-select">内置治理预设（Layer 2）</label>
    <select id="preset-select">
      <option value="pharma_gxp" selected>pharma_gxp（药企 GxP 严监管 · >=0.95 · flag_only）</option>
      <option value="finance">finance（金融严监管 · >=0.95 · 金额/身份证保护）</option>
      <option value="general">general（通用业务 · >=0.90）</option>
    </select>

    <label for="yaml-input">可选自定义 YAML 覆写（Layer 3，可试填 auto_fix_threshold: 0.80 触发硬守卫）</label>
    <textarea id="yaml-input" rows="5" placeholder="# 留空则直接使用预设&#10;# 示例（会被 Layer 1 拦截）：&#10;# auto_fix_threshold: 0.80"></textarea>

    <label for="data-input">待审计数据内容</label>
    <textarea id="data-input" rows="10" placeholder="点击上方「加载内置药企样例」或粘贴 CSV / JSONL..."></textarea>

    <div class="btn-row">
      <button id="btn-run">运行三色 Dry-Run 审计</button>
      <button id="btn-dl-html" class="out" disabled>下载单文件 HTML 报告</button>
      <button id="btn-dl-receipt" class="out" disabled>下载 Receipt v1.0 JSON</button>
    </div>
    <div id="err-box" class="err-box"></div>
  </section>

  <section class="card">
    <h2>2. 交互式离线审计报告预览</h2>
    <iframe id="report-frame" title="审计报告预览" sandbox="allow-scripts allow-downloads"></iframe>
  </section>
</main>
<script>
(function () {{
  const dataInput = document.getElementById("data-input");
  const yamlInput = document.getElementById("yaml-input");
  const fmtSel = document.getElementById("fmt-select");
  const presetSel = document.getElementById("preset-select");
  const fileInput = document.getElementById("file-input");
  const errBox = document.getElementById("err-box");
  const frame = document.getElementById("report-frame");
  const btnHtml = document.getElementById("btn-dl-html");
  const btnReceipt = document.getElementById("btn-dl-receipt");
  let lastHtml = "";
  let lastReceipt = null;
  let useDemo = false;

  function showErr(msg) {{
    if (!msg) {{ errBox.style.display = "none"; errBox.textContent = ""; return; }}
    errBox.style.display = "block";
    errBox.textContent = msg;
  }}

  async function loadDemoAndRun() {{
    showErr("");
    const res = await fetch("/api/demo");
    const j = await res.json();
    dataInput.value = j.csv;
    fmtSel.value = "csv";
    useDemo = true;
    await runAudit();
  }}

  async function runAudit() {{
    showErr("");
    const payload = {{
      demo: useDemo && !dataInput.value.trim(),
      content: dataInput.value,
      format: fmtSel.value,
      preset: presetSel.value,
      config_yaml: yamlInput.value.trim() || null
    }};
    const res = await fetch("/api/audit", {{
      method: "POST",
      headers: {{ "Content-Type": "application/json" }},
      body: JSON.stringify(payload)
    }});
    const j = await res.json();
    if (!res.ok) {{
      showErr("拦截/错误（HTTP " + res.status + "）：" + (j.error || "未知错误"));
      return;
    }}
    lastHtml = j.html;
    lastReceipt = j.receipt;
    frame.srcdoc = lastHtml;
    btnHtml.disabled = false;
    btnReceipt.disabled = false;
  }}

  document.getElementById("btn-demo").addEventListener("click", loadDemoAndRun);
  document.getElementById("btn-run").addEventListener("click", () => {{ useDemo = false; runAudit(); }});
  fileInput.addEventListener("change", () => {{
    const f = fileInput.files && fileInput.files[0];
    if (!f) return;
    if (f.name.toLowerCase().endsWith(".jsonl")) fmtSel.value = "jsonl";
    else fmtSel.value = "csv";
    const reader = new FileReader();
    reader.onload = () => {{ dataInput.value = String(reader.result || ""); useDemo = false; }};
    reader.readAsText(f, "utf-8");
  }});

  function triggerDownload(text, name, mime) {{
    const blob = new Blob([text], {{ type: mime }});
    const a = document.createElement("a");
    a.href = URL.createObjectURL(blob);
    a.download = name;
    a.click();
    setTimeout(() => URL.revokeObjectURL(a.href), 500);
  }}
  btnHtml.addEventListener("click", () => lastHtml && triggerDownload(lastHtml, "zhclean-audit-report.html", "text/html;charset=utf-8"));
  btnReceipt.addEventListener("click", () => lastReceipt && triggerDownload(JSON.stringify(lastReceipt, null, 2) + "\\n", "DataQualityReceipt.v1.0.json", "application/json;charset=utf-8"));

  loadDemoAndRun();
}})();
</script>
</body>
</html>
"""


class _WorkbenchHandler(BaseHTTPRequestHandler):
    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
        return  # 安静运行，不刷屏污染终端

    def _send(self, status: int, body: bytes, content_type: str) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        self.wfile.write(body)

    def _send_json(self, status: int, obj: Any) -> None:
        raw = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self._send(status, raw, "application/json; charset=utf-8")

    def do_GET(self) -> None:  # noqa: N802
        if self.path == "/" or self.path.startswith("/?"):
            self._send(HTTPStatus.OK, _workbench_html().encode("utf-8"), "text/html; charset=utf-8")
            return
        if self.path == "/health":
            self._send_json(HTTPStatus.OK, {"status": "ok", "version": __version__})
            return
        if self.path == "/api/demo":
            demo = get_pharma_demo_table()
            self._send_json(
                HTTPStatus.OK,
                {
                    "name": demo.source_name,
                    "format": demo.fmt,
                    "sha256": demo.sha256,
                    "rows": len(demo.rows),
                    "columns": len(demo.header),
                    "csv": get_pharma_demo_csv(),
                },
            )
            return
        self._send_json(HTTPStatus.NOT_FOUND, {"error": f"未知路径：{self.path}"})

    def do_POST(self) -> None:  # noqa: N802
        if self.path != "/api/audit":
            self._send_json(HTTPStatus.NOT_FOUND, {"error": f"未知路径：{self.path}"})
            return

        length = int(self.headers.get("Content-Length", "0") or "0")
        if length <= 0 or length > MAX_BODY_BYTES:
            self._send_json(HTTPStatus.BAD_REQUEST, {"error": "请求体为空或超过 5MB 上限"})
            return

        try:
            req = json.loads(self.rfile.read(length).decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as e:
            self._send_json(HTTPStatus.BAD_REQUEST, {"error": f"请求体不是合法 JSON：{e}"})
            return

        if not isinstance(req, dict):
            self._send_json(HTTPStatus.BAD_REQUEST, {"error": "请求体须为 JSON 对象"})
            return

        try:
            preset = req.get("preset") or "pharma_gxp"
            config_yaml = req.get("config_yaml") or None
            policy = load_policy(preset=preset, config_yaml=config_yaml)

            if req.get("demo") or not (req.get("content") or "").strip():
                tabular = get_pharma_demo_table()
            else:
                tabular = load_tabular(
                    content=str(req["content"]),
                    fmt=req.get("format") or "csv",
                    source_name="<web-upload>",
                )

            gov = govern_table(tabular, policy=policy)
            receipt = build_receipt(gov, dry_run=True)
            html_doc = render_html_report(gov, receipt)
            self._send_json(
                HTTPStatus.OK,
                {
                    "verdict": receipt["verdict"],
                    "counts": receipt["counts"],
                    "policy": receipt["policy"],
                    "receipt": receipt,
                    "html": html_doc,
                },
            )
        except PolicyViolationError as e:
            self._send_json(HTTPStatus.UNPROCESSABLE_ENTITY, {"code": "POLICY_VIOLATION", "error": str(e)})
        except (ValueError, RuntimeError) as e:
            self._send_json(HTTPStatus.BAD_REQUEST, {"code": "BAD_INPUT", "error": str(e)})


def create_server(host: str = "127.0.0.1", port: int = 8765) -> ThreadingHTTPServer:
    """创建本地演示台服务器实例（支持 port=0 供自动化测试绑定随机端口）。"""
    return ThreadingHTTPServer((host, port), _WorkbenchHandler)


def run_server(host: str = "127.0.0.1", port: int = 8765) -> None:
    srv = create_server(host=host, port=port)
    actual_host, actual_port = srv.server_address
    print(f"zhclean serve 已启动（本地离线 dry-run 演示台）：http://{actual_host}:{actual_port}/", flush=True)
    print("按 Ctrl+C 停止服务。", flush=True)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        srv.server_close()
