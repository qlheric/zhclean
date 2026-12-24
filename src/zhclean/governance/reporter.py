"""单文件零外链离线交互式审计报告生成器（zhclean report --html）。

F: 将治理结果与 DataQualityReceipt v1.0 渲染为单文件零外链交互式 HTML（含画像、三色差异筛选、跨列告警、回滚验真）
R: governance/engine.py、governance/receipt.py
A: render_html_report(gov_result, receipt) -> str
S: 严格零外链（不含任何 http:// 或 https:// 外部资源链接）；所有嵌入数据完整转义防 XSS
"""

from __future__ import annotations

import html
import json
from typing import Any


def _safe_json_for_script(obj: Any) -> str:
    """安全内嵌到 <script type='application/json'>，防止 </script> 闭合注入。"""
    return json.dumps(obj, ensure_ascii=False).replace("</", "<\\/")


def render_html_report(gov_result: dict[str, Any], receipt: dict[str, Any]) -> str:
    """生成完整单文件、零外链、离线可交互的企业级审计报告 HTML。"""
    verdict = receipt["verdict"]
    verdict_label = {"PASS": "通过 PASS", "WARN": "警告 WARN（待人工复核）", "BLOCK": "阻断 BLOCK（含违规/冲突）"}.get(
        verdict, verdict
    )
    policy = receipt["policy"]
    counts = receipt["counts"]
    strict_badge = (
        f"严监管硬守卫已开启（阈值 >= {policy['auto_fix_threshold']:.2f}，严监管字段强制 flag_only）"
        if policy.get("strict_compliance")
        else f"通用模式（自动修正阈值 {policy['auto_fix_threshold']:.2f}，严监管字段强制 flag_only）"
    )

    payload = {
        "receipt": receipt,
        "profile": gov_result.get("profile", {}),
        "cell_findings": gov_result.get("cell_findings", []),
        "crosscheck": gov_result.get("crosscheck", {}),
        "header": gov_result.get("header", []),
        "original_rows_preview": gov_result.get("original_rows", [])[:50],
    }
    payload_json = _safe_json_for_script(payload)
    receipt_json_pretty = html.escape(json.dumps(receipt, ensure_ascii=False, indent=2))

    source_esc = html.escape(str(receipt["input"]["path"]))
    preset_esc = html.escape(str(policy["preset"]))
    in_sha_esc = html.escape(str(receipt["input"]["sha256"]))
    out_sha_esc = html.escape(str(receipt["output"]["sha256"] or "DRY-RUN（未落盘修改原文件）"))
    cfg_sha_esc = html.escape(str(policy.get("config_sha256", "")))
    gen_at_esc = html.escape(str(receipt["generated_at"]))
    ver_esc = html.escape(str(receipt["tool"]["version"]))

    return f"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>zhclean v{ver_esc} 企业级数据治理离线审计报告</title>
<style>
:root {{
  --bg: #f4f6f9;
  --surface: #ffffff;
  --surface-alt: #f8fafc;
  --ink: #0f172a;
  --muted: #475569;
  --border: #dbe3ec;
  --navy: #0b2545;
  --navy-soft: #133c6e;
  --green: #0f766e;
  --green-bg: #ecfdf5;
  --green-bd: #a7f3d0;
  --yellow: #b45309;
  --yellow-bg: #fffbeb;
  --yellow-bd: #fde68a;
  --red: #b91c1c;
  --red-bg: #fef2f2;
  --red-bd: #fecaca;
  --blue: #1d4ed8;
  --blue-bg: #eff6ff;
  --mono: ui-monospace, SFMono-Regular, Menlo, Consolas, "Liberation Mono", monospace;
  --sans: system-ui, -apple-system, "PingFang SC", "Microsoft YaHei", "Segoe UI", sans-serif;
}}
* {{ box-sizing: border-box; }}
body {{
  margin: 0;
  font-family: var(--sans);
  background: var(--bg);
  color: var(--ink);
  line-height: 1.55;
  font-size: 14px;
}}
.topbar {{
  background: linear-gradient(135deg, var(--navy) 0%, var(--navy-soft) 100%);
  color: #fff;
  padding: 24px 28px;
  border-bottom: 3px solid #2563eb;
}}
.topbar-inner {{
  max-width: 1280px;
  margin: 0 auto;
  display: flex;
  flex-wrap: wrap;
  justify-content: space-between;
  align-items: flex-start;
  gap: 16px;
}}
.title-group h1 {{
  margin: 0 0 6px 0;
  font-size: 22px;
  font-weight: 700;
  letter-spacing: 0.2px;
}}
.subtitle {{
  font-size: 13px;
  color: #cbd5e1;
}}
.verdict-pill {{
  padding: 8px 16px;
  border-radius: 999px;
  font-weight: 700;
  font-size: 14px;
  letter-spacing: 0.3px;
  border: 1px solid rgba(255,255,255,0.28);
}}
.verdict-PASS {{ background: #059669; color: #fff; }}
.verdict-WARN {{ background: #d97706; color: #fff; }}
.verdict-BLOCK {{ background: #dc2626; color: #fff; }}
.guard-bar {{
  max-width: 1280px;
  margin: 14px auto 0 auto;
  padding: 10px 14px;
  border-radius: 8px;
  background: rgba(255,255,255,0.10);
  font-size: 13px;
  display: flex;
  flex-wrap: wrap;
  justify-content: space-between;
  gap: 10px;
}}
.container {{
  max-width: 1280px;
  margin: 20px auto 48px auto;
  padding: 0 20px;
}}
.kpi-grid {{
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(180px, 1fr));
  gap: 14px;
  margin-bottom: 18px;
}}
.kpi {{
  background: var(--surface);
  border: 1px solid var(--border);
  border-radius: 10px;
  padding: 14px 16px;
}}
.kpi .label {{ font-size: 12px; color: var(--muted); font-weight: 600; }}
.kpi .val {{ font-size: 26px; font-weight: 800; margin-top: 4px; font-variant-numeric: tabular-nums; }}
.kpi .sub {{ font-size: 12px; color: var(--muted); margin-top: 2px; }}
.kpi.green {{ border-left: 4px solid var(--green); }}
.kpi.green .val {{ color: var(--green); }}
.kpi.yellow {{ border-left: 4px solid var(--yellow); }}
.kpi.yellow .val {{ color: var(--yellow); }}
.kpi.red {{ border-left: 4px solid var(--red); }}
.kpi.red .val {{ color: var(--red); }}
.kpi.blue {{ border-left: 4px solid var(--blue); }}
.kpi.blue .val {{ color: var(--blue); }}

.meta-card {{
  background: var(--surface);
  border: 1px solid var(--border);
  border-radius: 10px;
  padding: 14px 18px;
  margin-bottom: 18px;
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(290px, 1fr));
  gap: 10px 18px;
}}
.meta-item {{ font-size: 12px; }}
.meta-item .k {{ color: var(--muted); font-weight: 600; display: block; }}
.meta-item .v {{ font-family: var(--mono); word-break: break-all; color: var(--ink); }}

.tabs {{
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
  margin-bottom: 14px;
}}
.tab-btn {{
  background: var(--surface);
  border: 1px solid var(--border);
  color: var(--ink);
  padding: 9px 16px;
  border-radius: 8px;
  font-weight: 600;
  cursor: pointer;
  font-size: 13px;
}}
.tab-btn.active {{
  background: var(--navy);
  color: #fff;
  border-color: var(--navy);
}}
.panel {{
  display: none;
  background: var(--surface);
  border: 1px solid var(--border);
  border-radius: 10px;
  padding: 18px;
}}
.panel.active {{ display: block; }}
.panel h2 {{
  margin: 0 0 12px 0;
  font-size: 16px;
  color: var(--navy);
}}
.toolbar {{
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
  align-items: center;
  margin-bottom: 12px;
}}
.filter-btn {{
  border: 1px solid var(--border);
  background: var(--surface-alt);
  padding: 6px 12px;
  border-radius: 999px;
  font-size: 12px;
  font-weight: 600;
  cursor: pointer;
  color: var(--ink);
}}
.filter-btn.active {{ background: var(--navy); color: #fff; border-color: var(--navy); }}
.filter-btn.f-green.active {{ background: var(--green); border-color: var(--green); }}
.filter-btn.f-yellow.active {{ background: var(--yellow); border-color: var(--yellow); }}
.filter-btn.f-red.active {{ background: var(--red); border-color: var(--red); }}
select, input[type="search"] {{
  border: 1px solid var(--border);
  border-radius: 6px;
  padding: 6px 10px;
  font-size: 13px;
  background: #fff;
  color: var(--ink);
}}
.table-wrap {{
  overflow-x: auto;
  border: 1px solid var(--border);
  border-radius: 8px;
}}
table {{
  width: 100%;
  border-collapse: collapse;
  font-size: 13px;
}}
th, td {{
  padding: 9px 11px;
  border-bottom: 1px solid var(--border);
  text-align: left;
  vertical-align: top;
}}
th {{
  background: var(--surface-alt);
  font-weight: 700;
  color: var(--muted);
  white-space: nowrap;
}}
tr:last-child td {{ border-bottom: none; }}
.badge {{
  display: inline-block;
  padding: 2px 8px;
  border-radius: 999px;
  font-size: 11px;
  font-weight: 700;
  white-space: nowrap;
}}
.b-green {{ background: var(--green-bg); color: var(--green); border: 1px solid var(--green-bd); }}
.b-yellow {{ background: var(--yellow-bg); color: var(--yellow); border: 1px solid var(--yellow-bd); }}
.b-red {{ background: var(--red-bg); color: var(--red); border: 1px solid var(--red-bd); }}
.b-reg {{ background: #fef3c7; color: #92400e; border: 1px solid #fcd34d; }}
.b-base {{ background: var(--blue-bg); color: var(--blue); border: 1px solid #bfdbfe; }}
.b-unk {{ background: #f1f5f9; color: #475569; border: 1px solid #cbd5e1; }}
.mono {{ font-family: var(--mono); font-size: 12px; }}
.diff-box {{ display: flex; flex-direction: column; gap: 3px; }}
.diff-before {{ color: #991b1b; background: #fee2e2; padding: 1px 5px; border-radius: 4px; display: inline-block; }}
.diff-suggest {{ color: #92400e; background: #fef3c7; padding: 1px 5px; border-radius: 4px; display: inline-block; }}
.diff-after {{ color: #065f46; background: #d1fae5; padding: 1px 5px; border-radius: 4px; display: inline-block; }}
.bar-bg {{ width: 90px; height: 8px; background: #e2e8f0; border-radius: 4px; overflow: hidden; display: inline-block; vertical-align: middle; margin-right: 6px; }}
.bar-fg {{ height: 100%; background: var(--blue); }}
.violation-card {{
  border: 1px solid var(--red-bd);
  background: var(--red-bg);
  border-radius: 8px;
  padding: 12px 14px;
  margin-bottom: 10px;
}}
.violation-card .v-head {{
  display: flex;
  flex-wrap: wrap;
  justify-content: space-between;
  gap: 8px;
  font-weight: 700;
  color: var(--red);
  margin-bottom: 4px;
}}
.cmd-block {{
  background: #0f172a;
  color: #e2e8f0;
  border-radius: 8px;
  padding: 12px 14px;
  font-family: var(--mono);
  font-size: 12px;
  overflow-x: auto;
  position: relative;
  margin-bottom: 10px;
}}
.copy-btn, .dl-btn {{
  background: #2563eb;
  color: #fff;
  border: none;
  border-radius: 6px;
  padding: 6px 12px;
  font-size: 12px;
  font-weight: 600;
  cursor: pointer;
}}
.copy-btn:hover, .dl-btn:hover {{ background: #1d4ed8; }}
.step-list {{ padding-left: 20px; margin: 8px 0 14px 0; }}
.step-list li {{ margin-bottom: 6px; }}
pre.json-view {{
  background: var(--surface-alt);
  border: 1px solid var(--border);
  border-radius: 8px;
  padding: 12px;
  max-height: 360px;
  overflow: auto;
  font-family: var(--mono);
  font-size: 12px;
}}
.footer {{
  text-align: center;
  color: var(--muted);
  font-size: 12px;
  margin-top: 28px;
}}
</style>
</head>
<body>
<header class="topbar">
  <div class="topbar-inner">
    <div class="title-group">
      <h1>zhclean v{ver_esc} · 企业级严监管数据治理离线审计报告</h1>
      <div class="subtitle">零外链单文件 HTML · 离线可复核 · DataQualityReceipt v1.0 · 生成时间 {gen_at_esc}</div>
    </div>
    <div class="verdict-pill verdict-{html.escape(verdict)}">{html.escape(verdict_label)}</div>
  </div>
  <div class="guard-bar">
    <span>策略预设：<strong>{preset_esc}</strong> · {html.escape(strict_badge)}</span>
    <span>数据源：<strong>{source_esc}</strong>（{receipt["input"]["rows"]} 行 × {receipt["input"]["columns"]} 列）</span>
  </div>
</header>

<main class="container">
  <section class="kpi-grid">
    <div class="kpi blue">
      <div class="label">受检单元格总数</div>
      <div class="val">{counts["total_cells"]}</div>
      <div class="sub">自动修正 {counts["auto_fixed"]} 格</div>
    </div>
    <div class="kpi green">
      <div class="label">绿灯（规范 / 已安全修正）</div>
      <div class="val">{counts["green"]}</div>
      <div class="sub">可直接放行</div>
    </div>
    <div class="kpi yellow">
      <div class="label">黄灯（人工复核 / 严监管拦截）</div>
      <div class="val">{counts["yellow"]}</div>
      <div class="sub">原值未改，仅输出建议</div>
    </div>
    <div class="kpi red">
      <div class="label">红灯（校验失败 / 阻断）</div>
      <div class="val">{counts["red"]}</div>
      <div class="sub">需源头人工核验</div>
    </div>
    <div class="kpi red">
      <div class="label">跨列逻辑冲突</div>
      <div class="val">{counts["cross_column_violations"]}</div>
      <div class="sub">日期倒挂 / 主键冲突</div>
    </div>
  </section>

  <section class="meta-card">
    <div class="meta-item"><span class="k">输入数据 SHA-256</span><span class="v">{in_sha_esc}</span></div>
    <div class="meta-item"><span class="k">输出数据 SHA-256</span><span class="v">{out_sha_esc}</span></div>
    <div class="meta-item"><span class="k">生效策略配置 SHA-256</span><span class="v">{cfg_sha_esc}</span></div>
  </section>

  <nav class="tabs" role="tablist">
    <button class="tab-btn active" data-tab="diff">三色差异审计</button>
    <button class="tab-btn" data-tab="profile">零字典自动字段画像</button>
    <button class="tab-btn" data-tab="crosscheck">跨列逻辑一致性 ({counts["cross_column_violations"]})</button>
    <button class="tab-btn" data-tab="rollback">SHA-256 回滚验真与 Receipt</button>
  </nav>

  <section id="tab-diff" class="panel active">
    <h2>三色差异明细与交互式筛选</h2>
    <div class="toolbar">
      <button class="filter-btn active" data-color="all">全部 (<span id="cnt-all">0</span>)</button>
      <button class="filter-btn f-red" data-color="red">红灯阻断 (<span id="cnt-red">0</span>)</button>
      <button class="filter-btn f-yellow" data-color="yellow">黄灯复核 (<span id="cnt-yellow">0</span>)</button>
      <button class="filter-btn f-green" data-color="green">绿灯放行 (<span id="cnt-green">0</span>)</button>
      <select id="col-filter"><option value="">全部列</option></select>
      <select id="action-filter">
        <option value="">全部动作</option>
        <option value="block">BLOCK（阻断）</option>
        <option value="flag_only">FLAG_ONLY（严监管不改）</option>
        <option value="review">REVIEW（低置信复核）</option>
        <option value="auto_fix">AUTO_FIX（自动修正）</option>
        <option value="pass">PASS（已规范）</option>
      </select>
      <input type="search" id="search-box" placeholder="搜索原值 / 建议值 / 原因..." />
    </div>
    <div class="table-wrap">
      <table>
        <thead>
          <tr>
            <th>行号</th>
            <th>列名 / 类型</th>
            <th>三色</th>
            <th>裁决动作</th>
            <th>原值 → 清洗/建议值</th>
            <th>置信度</th>
            <th>审计依据</th>
          </tr>
        </thead>
        <tbody id="diff-tbody"></tbody>
      </table>
    </div>
  </section>

  <section id="tab-profile" class="panel">
    <h2>零字典自动字段画像与统计推断依据</h2>
    <div class="table-wrap">
      <table>
        <thead>
          <tr>
            <th>列名</th>
            <th>推断类型</th>
            <th>类别</th>
            <th>置信度</th>
            <th>空值率</th>
            <th>唯一率</th>
            <th>长度熵 (bit)</th>
            <th>正则命中率</th>
            <th>推断依据与样例</th>
          </tr>
        </thead>
        <tbody id="profile-tbody"></tbody>
      </table>
    </div>
  </section>

  <section id="tab-crosscheck" class="panel">
    <h2>跨列逻辑一致性检查（日期先后 / 同主键关键字段冲突）</h2>
    <div id="cc-findings"></div>
    <h3 style="margin-top:18px;font-size:14px;color:var(--muted);">本次生效的跨列规则清单</h3>
    <div class="table-wrap">
      <table>
        <thead>
          <tr><th>规则类型</th><th>规则名称</th><th>来源</th><th>涉及列</th></tr>
        </thead>
        <tbody id="cc-rules-tbody"></tbody>
      </table>
    </div>
  </section>

  <section id="tab-rollback" class="panel">
    <h2>SHA-256 备份回滚验真步骤与 DataQualityReceipt v1.0</h2>
    <ol class="step-list">
      <li><strong>核对输入指纹</strong>：执行清洗前计算输入文件 SHA-256，与上方「输入数据 SHA-256」逐字一致。</li>
      <li><strong>带备份应用清洗</strong>：通过 <code>--apply</code> 写出清洗产物及旁路 <code>.backup.json</code>（双向绑定原始表与清洗后文件的 SHA-256）。</li>
      <li><strong>篡改防御验证</strong>：若清洗产物或备份文件被修改任意 1 字节，<code>zhclean rollback</code> 会立即报错并拒绝恢复（退出码 1）。</li>
      <li><strong>确定性无损回滚</strong>：执行下方回滚命令恢复原始文件，并再次校验恢复文件 SHA-256 与输入指纹完全相等。</li>
    </ol>
    <div id="rollback-cmds"></div>
    <div style="display:flex;justify-content:space-between;align-items:center;margin:16px 0 8px 0;">
      <strong>DataQualityReceipt v1.0（标准审计回执 JSON）</strong>
      <button class="dl-btn" id="btn-download-receipt">下载 DataQualityReceipt.json</button>
    </div>
    <pre class="json-view" id="receipt-pre">{receipt_json_pretty}</pre>
  </section>

  <div class="footer">zhclean v{ver_esc} · 纯本地离线生成 · 零外链零数据外发 · 宁可漏改，绝不改坏</div>
</main>

<script id="zhclean-data" type="application/json">{payload_json}</script>
<script>
(function () {{
  const data = JSON.parse(document.getElementById("zhclean-data").textContent);
  const findings = data.cell_findings || [];
  const profileCols = (data.profile && data.profile.columns) || [];
  const cc = data.crosscheck || {{ active_rules: [], findings: [] }};
  const receipt = data.receipt || {{}};

  function esc(s) {{
    return String(s == null ? "" : s)
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }}

  // Tabs
  document.querySelectorAll(".tab-btn").forEach(btn => {{
    btn.addEventListener("click", () => {{
      document.querySelectorAll(".tab-btn").forEach(b => b.classList.remove("active"));
      document.querySelectorAll(".panel").forEach(p => p.classList.remove("active"));
      btn.classList.add("active");
      document.getElementById("tab-" + btn.dataset.tab).classList.add("active");
    }});
  }});

  // Populate column dropdown & counts
  const colSel = document.getElementById("col-filter");
  const colsSeen = Array.from(new Set(findings.map(f => f.column)));
  colsSeen.forEach(c => {{
    const opt = document.createElement("option");
    opt.value = c;
    opt.textContent = c;
    colSel.appendChild(opt);
  }});
  document.getElementById("cnt-all").textContent = findings.length;
  document.getElementById("cnt-red").textContent = findings.filter(f => f.color === "red").length;
  document.getElementById("cnt-yellow").textContent = findings.filter(f => f.color === "yellow").length;
  document.getElementById("cnt-green").textContent = findings.filter(f => f.color === "green").length;

  let activeColor = "all";
  const actionSel = document.getElementById("action-filter");
  const searchBox = document.getElementById("search-box");
  const diffTbody = document.getElementById("diff-tbody");

  const colorText = {{ green: "绿灯", yellow: "黄灯", red: "红灯" }};
  const actionText = {{
    pass: "PASS 已规范",
    auto_fix: "AUTO_FIX 自动修正",
    flag_only: "FLAG_ONLY 严监管不改",
    review: "REVIEW 待人工复核",
    block: "BLOCK 阻断核验"
  }};

  function renderDiff() {{
    const col = colSel.value;
    const act = actionSel.value;
    const q = searchBox.value.trim().toLowerCase();
    const list = findings.filter(f => {{
      if (activeColor !== "all" && f.color !== activeColor) return false;
      if (col && f.column !== col) return false;
      if (act && f.action !== act) return false;
      if (q) {{
        const hay = (f.before + " " + (f.suggested || "") + " " + f.reason + " " + f.column + " " + f.field_type).toLowerCase();
        if (!hay.includes(q)) return false;
      }}
      return true;
    }});
    if (!list.length) {{
      diffTbody.innerHTML = '<tr><td colspan="7" style="text-align:center;color:#64748b;padding:24px;">无匹配记录</td></tr>';
      return;
    }}
    const order = {{ red: 0, yellow: 1, green: 2 }};
    list.sort((a, b) => (order[a.color] - order[b.color]) || (a.row - b.row));
    diffTbody.innerHTML = list.map(f => {{
      let diffHtml = '<span class="mono">' + esc(f.before === "" ? "(空)" : f.before) + '</span>';
      if (f.action === "auto_fix") {{
        diffHtml = '<div class="diff-box"><span class="mono diff-before">原: ' + esc(f.before) + '</span>' +
                   '<span class="mono diff-after">改: ' + esc(f.after) + '</span></div>';
      }} else if (f.suggested && f.suggested !== f.before) {{
        diffHtml = '<div class="diff-box"><span class="mono diff-before">原(未动): ' + esc(f.before) + '</span>' +
                   '<span class="mono diff-suggest">建议: ' + esc(f.suggested) + '</span></div>';
      }}
      return '<tr>' +
        '<td class="mono">' + esc(f.row) + '</td>' +
        '<td><strong>' + esc(f.column) + '</strong><br><span class="mono" style="color:#64748b">' + esc(f.field_type) + '</span></td>' +
        '<td><span class="badge b-' + esc(f.color) + '">' + esc(colorText[f.color] || f.color) + '</span></td>' +
        '<td class="mono">' + esc(actionText[f.action] || f.action) + '</td>' +
        '<td>' + diffHtml + '</td>' +
        '<td class="mono">' + Number(f.confidence).toFixed(2) + '</td>' +
        '<td>' + esc(f.reason) + '</td>' +
        '</tr>';
    }}).join("");
  }}

  document.querySelectorAll(".filter-btn").forEach(btn => {{
    btn.addEventListener("click", () => {{
      document.querySelectorAll(".filter-btn").forEach(b => b.classList.remove("active"));
      btn.classList.add("active");
      activeColor = btn.dataset.color;
      renderDiff();
    }});
  }});
  colSel.addEventListener("change", renderDiff);
  actionSel.addEventListener("change", renderDiff);
  searchBox.addEventListener("input", renderDiff);
  renderDiff();

  // Render Profile
  const profTbody = document.getElementById("profile-tbody");
  const catBadge = {{
    regulated: '<span class="badge b-reg">严监管扩展</span>',
    base: '<span class="badge b-base">基础 8 类</span>',
    unknown: '<span class="badge b-unk">未知</span>'
  }};
  profTbody.innerHTML = profileCols.map(c => {{
    const ev = c.evidence || {{}};
    const pct = Math.round((c.confidence || 0) * 100);
    const samples = (ev.sample_values || []).slice(0, 3).map(s => '<code>' + esc(s) + '</code>').join(" / ");
    return '<tr>' +
      '<td><strong>' + esc(c.column) + '</strong></td>' +
      '<td class="mono">' + esc(c.inferred_type) + '</td>' +
      '<td>' + (catBadge[c.category] || esc(c.category)) + '</td>' +
      '<td><span class="bar-bg"><span class="bar-fg" style="width:' + pct + '%"></span></span><span class="mono">' + pct + '%</span></td>' +
      '<td class="mono">' + ((ev.null_rate || 0) * 100).toFixed(1) + '%</td>' +
      '<td class="mono">' + ((ev.unique_rate || 0) * 100).toFixed(1) + '%</td>' +
      '<td class="mono">' + Number(ev.length_entropy || 0).toFixed(2) + '</td>' +
      '<td class="mono">' + ((ev.regex_hit_rate || 0) * 100).toFixed(1) + '%</td>' +
      '<td>' + esc(ev.rationale || "") + (samples ? '<div style="margin-top:4px;color:#64748b;font-size:12px;">样本：' + samples + '</div>' : '') + '</td>' +
      '</tr>';
  }}).join("") || '<tr><td colspan="9" style="text-align:center;color:#64748b;">无字段画像数据</td></tr>';

  // Render Cross-Column
  const ccBox = document.getElementById("cc-findings");
  const ccList = cc.findings || [];
  if (!ccList.length) {{
    ccBox.innerHTML = '<div class="badge b-green" style="padding:8px 12px;font-size:13px;">未发现跨列逻辑一致性冲突</div>';
  }} else {{
    ccBox.innerHTML = ccList.map(f => {{
      const srcLabel = f.source === "policy" ? "策略预设规则" : "零配置自动发现";
      return '<div class="violation-card">' +
        '<div class="v-head"><span>[' + esc(f.rule_type) + '] ' + esc(f.rule_name) + '</span>' +
        '<span class="badge b-red">' + esc(srcLabel) + ' · 行 ' + esc((f.rows || []).join(", ")) + '</span></div>' +
        '<div>' + esc(f.message) + '</div>' +
        '<div class="mono" style="margin-top:4px;color:#7f1d1d;">涉及列：' + esc((f.columns || []).join(" ↔ ")) + '</div>' +
        '</div>';
    }}).join("");
  }}
  const ccRulesTbody = document.getElementById("cc-rules-tbody");
  ccRulesTbody.innerHTML = (cc.active_rules || []).map(r => (
    '<tr><td class="mono">' + esc(r.rule_type) + '</td><td>' + esc(r.name) + '</td>' +
    '<td>' + (r.source === "policy" ? '<span class="badge b-base">策略显式</span>' : '<span class="badge b-unk">启发式发现</span>') + '</td>' +
    '<td class="mono">' + esc((r.columns || []).join(", ")) + '</td></tr>'
  )).join("") || '<tr><td colspan="4" style="text-align:center;color:#64748b;">无适用跨列规则</td></tr>';

  // Render Rollback commands + Copy + Download Receipt
  const cmdWrap = document.getElementById("rollback-cmds");
  (receipt.rollback_commands || []).forEach(cmd => {{
    const div = document.createElement("div");
    div.className = "cmd-block";
    div.innerHTML = '<code>' + esc(cmd) + '</code> ';
    const b = document.createElement("button");
    b.className = "copy-btn";
    b.style.float = "right";
    b.textContent = "复制命令";
    b.addEventListener("click", () => {{
      if (navigator.clipboard) navigator.clipboard.writeText(cmd);
      b.textContent = "已复制";
      setTimeout(() => {{ b.textContent = "复制命令"; }}, 1200);
    }});
    div.prepend(b);
    cmdWrap.appendChild(div);
  }});

  document.getElementById("btn-download-receipt").addEventListener("click", () => {{
    const blob = new Blob([JSON.stringify(receipt, null, 2) + "\\n"], {{ type: "application/json;charset=utf-8" }});
    const a = document.createElement("a");
    a.href = URL.createObjectURL(blob);
    a.download = "DataQualityReceipt.v1.0.json";
    a.click();
    setTimeout(() => URL.revokeObjectURL(a.href), 500);
  }});
}})();
</script>
</body>
</html>
"""
