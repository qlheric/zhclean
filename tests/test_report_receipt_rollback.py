"""离线 HTML 审计报告（零外链）、DataQualityReceipt v1.0、CSV 回滚验真与本地 serve 演示台测试。

F: 验证 report --html 零外链阴性断言、DataQualityReceipt v1.0 schema、table --apply + rollback SHA-256 篡改拒绝、
   audit 窄表 --emit-receipt，以及 zhclean serve HTTP 端点与违规策略拦截
R: src/zhclean/governance/reporter.py、receipt.py、engine.py、server.py、cli.py
A: uv run --project . pytest tests/test_report_receipt_rollback.py -q
"""

from __future__ import annotations

import io
import json
import re
import threading
import urllib.error
import urllib.request
from pathlib import Path

import pytest

from zhclean import __version__
from zhclean.cli import main
from zhclean.governance.io_table import sha256_file
from zhclean.governance.server import create_server


def run_cli(argv: list[str], stdin_text: str = ""):
    out, err = io.StringIO(), io.StringIO()
    code = main(argv, stdin=io.StringIO(stdin_text), stdout=out, stderr=err)
    return code, out.getvalue(), err.getvalue()


_EXTERNAL_LINK_PATTERNS = (
    re.compile(r"https?://", re.IGNORECASE),
    re.compile(r"<script[^>]+src=", re.IGNORECASE),
    re.compile(r"<link[^>]+href=", re.IGNORECASE),
    re.compile(r"@import\s+url\(", re.IGNORECASE),
)


def assert_zero_external_links(html_text: str) -> None:
    """能红阴性断言：单文件离线 HTML 严禁出现任何外部链接或外链脚本/样式。"""
    for pat in _EXTERNAL_LINK_PATTERNS:
        m = pat.search(html_text)
        assert m is None, f"检测到禁止的外链模式 {pat.pattern!r}：{m.group(0)!r}"


def test_report_html_demo_zero_external_links_and_receipt_v1(tmp_path: Path):
    html_out = tmp_path / "demo-report.html"
    receipt_out = tmp_path / "demo-receipt.json"

    code, so, _ = run_cli([
        "report", "--html", "--demo",
        "--out", str(html_out),
        "--emit-receipt", str(receipt_out),
    ])
    assert code == 0 and html_out.is_file() and receipt_out.is_file()
    assert "零外链" in so

    html_text = html_out.read_text(encoding="utf-8")
    assert_zero_external_links(html_text)
    for marker in ("tab-diff", "tab-profile", "tab-crosscheck", "tab-rollback", "zhclean-data", "DataQualityReceipt"):
        assert marker in html_text

    # 嵌入 JSON 必须可解析
    m = re.search(r'<script id="zhclean-data" type="application/json">(.*?)</script>', html_text, re.DOTALL)
    assert m is not None
    embedded = json.loads(m.group(1).replace("<\\/", "</"))
    assert embedded["receipt"]["verdict"] == "BLOCK"
    assert embedded["receipt"]["counts"]["cross_column_violations"] >= 3

    # 验证 DataQualityReceipt v1.0 标准字段
    receipt = json.loads(receipt_out.read_text(encoding="utf-8"))
    assert receipt["schema_version"] == "1.0"
    assert receipt["receipt_type"] == "DataQualityReceipt"
    assert receipt["tool"] == {"name": "zhclean", "version": __version__}
    assert len(receipt["input"]["sha256"]) == 64
    assert receipt["output"]["dry_run"] is True and receipt["output"]["sha256"] is None
    assert receipt["policy"]["preset"] == "pharma_gxp"
    assert receipt["policy"]["strict_compliance"] is True
    assert receipt["counts"]["green"] > 0
    assert receipt["counts"]["yellow"] > 0
    assert receipt["counts"]["red"] > 0
    assert receipt["counts"]["cross_column_violations"] >= 3
    assert receipt["verdict"] == "BLOCK"
    assert len(receipt["rollback_commands"]) >= 1


def test_table_apply_emit_receipt_and_csv_rollback_roundtrip(tmp_path: Path):
    src = tmp_path / "raw.csv"
    cleaned = tmp_path / "cleaned.csv"
    receipt_p = tmp_path / "receipt.json"
    restored = tmp_path / "restored.csv"
    src.write_text(
        "subject_id,person,phone\n"
        "SUBJ-001,范 童言,+86 138-0013-8000\n"
        "SUBJ-002,林清远,13800138001\n",
        encoding="utf-8",
    )

    code, so, _ = run_cli([
        "table", "--input", str(src), "--preset", "general", "--auto-profile",
        "--apply", "--out", str(cleaned), "--emit-receipt", str(receipt_p),
    ])
    bak = tmp_path / "cleaned.csv.backup.json"
    assert code == 0 and cleaned.is_file() and bak.is_file() and receipt_p.is_file()
    assert "DataQualityReceipt v1.0" in so

    receipt = json.loads(receipt_p.read_text(encoding="utf-8"))
    assert receipt["input"]["sha256"] == sha256_file(src)
    assert receipt["output"]["sha256"] == sha256_file(cleaned)
    assert receipt["output"]["dry_run"] is False
    assert receipt["counts"]["auto_fixed"] == 2

    # 清洗后确实改了原表
    assert cleaned.read_text(encoding="utf-8") != src.read_text(encoding="utf-8")

    # 回滚验真：逐字节恢复原始 CSV
    code2, so2, _ = run_cli([
        "rollback", "--cleaned", str(cleaned), "--backup", str(bak), "--out", str(restored),
    ])
    assert code2 == 0 and "SHA-256 checksum 校验通过" in so2
    assert sha256_file(restored) == sha256_file(src)


@pytest.mark.parametrize("tamper_target", ["cleaned_csv", "backup_rows", "backup_checksum"])
def test_csv_rollback_rejects_1byte_tampering(tmp_path: Path, tamper_target: str):
    """能红阴性对照：篡改清洗产物或备份任意内容，CSV 回滚必须拒绝（exit 1）且不写出恢复文件。"""
    src = tmp_path / "raw.csv"
    cleaned = tmp_path / "cleaned.csv"
    restored = tmp_path / "restored.csv"
    src.write_text("person,phone\n范 童言,+86 138-0013-8000\n", encoding="utf-8")

    assert run_cli(["table", "--input", str(src), "--preset", "general", "--apply", "--out", str(cleaned)])[0] == 0
    bak = tmp_path / "cleaned.csv.backup.json"

    if tamper_target == "cleaned_csv":
        cleaned.write_text(cleaned.read_text(encoding="utf-8") + " ", encoding="utf-8")
    elif tamper_target == "backup_rows":
        b = json.loads(bak.read_text(encoding="utf-8"))
        b["rows"][0][0] = "被篡改"
        bak.write_text(json.dumps(b, ensure_ascii=False), encoding="utf-8")
    else:
        b = json.loads(bak.read_text(encoding="utf-8"))
        b["checksum"] = "f" * 64
        bak.write_text(json.dumps(b, ensure_ascii=False), encoding="utf-8")

    code, _, err = run_cli(["rollback", "--cleaned", str(cleaned), "--backup", str(bak), "--out", str(restored)])
    assert code == 1 and "checksum 不匹配" in err and not restored.exists()


def test_audit_narrow_jsonl_with_preset_and_emit_receipt(tmp_path: Path):
    src = tmp_path / "narrow.jsonl"
    receipt_p = tmp_path / "narrow.receipt.json"
    src.write_text(
        '{"id":"1","field":"person","value":"范 童言"}\n'
        '{"id":"2","field":"batch_no","value":"lot-20260315-01"}\n'
        '{"id":"3","field":"email","value":"bad-email"}\n',
        encoding="utf-8",
    )
    code, so, _ = run_cli([
        "audit", "--input", str(src), "--preset", "pharma_gxp", "--emit-receipt", str(receipt_p),
    ])
    assert code == 0 and receipt_p.is_file() and "裁决=BLOCK" in so
    r = json.loads(receipt_p.read_text(encoding="utf-8"))
    assert r["input"]["sha256"] == sha256_file(src)
    assert r["counts"]["yellow"] == 2 and r["counts"]["red"] == 1 and r["counts"]["auto_fixed"] == 0


def test_serve_local_workbench_endpoints_and_policy_guard():
    """真实本地 HTTP 测试：零外链页面 + /health + /api/demo + /api/audit + 违规 YAML HTTP 422 拦截。"""
    srv = create_server(host="127.0.0.1", port=0)
    port = srv.server_address[1]
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    base = f"http://127.0.0.1:{port}"
    try:
        # 1. 首页 HTML 零外链
        with urllib.request.urlopen(f"{base}/") as resp:
            assert resp.status == 200
            html_text = resp.read().decode("utf-8")
            assert_zero_external_links(html_text)
            assert "zhclean" in html_text

        # 2. 健康检查
        with urllib.request.urlopen(f"{base}/health") as resp:
            h = json.loads(resp.read().decode("utf-8"))
            assert h == {"status": "ok", "version": __version__}

        # 3. 演示数据接口
        with urllib.request.urlopen(f"{base}/api/demo") as resp:
            d = json.loads(resp.read().decode("utf-8"))
            assert d["rows"] >= 10 and "SUBJ-001" in d["csv"]

        # 4. 正常 dry-run 审计
        req = urllib.request.Request(
            f"{base}/api/audit",
            data=json.dumps({"demo": True, "preset": "pharma_gxp"}).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req) as resp:
            body = json.loads(resp.read().decode("utf-8"))
            assert body["verdict"] == "BLOCK"
            assert body["receipt"]["schema_version"] == "1.0"
            assert_zero_external_links(body["html"])

        # 5. 能红阴性对照：违规 YAML 必须被 Layer 1 拦成 HTTP 422
        bad_req = urllib.request.Request(
            f"{base}/api/audit",
            data=json.dumps({
                "demo": True,
                "preset": "pharma_gxp",
                "config_yaml": "auto_fix_threshold: 0.80\n",
            }).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with pytest.raises(urllib.error.HTTPError) as exc_info:
            urllib.request.urlopen(bad_req)
        assert exc_info.value.code == 422
        err_body = json.loads(exc_info.value.read().decode("utf-8"))
        assert err_body["code"] == "POLICY_VIOLATION"
    finally:
        srv.shutdown()
        srv.server_close()
        t.join(timeout=2)
