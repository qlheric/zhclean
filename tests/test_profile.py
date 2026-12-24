"""零字典自动字段画像单测 + 匿名列名盲测 / 噪声列阴性对照。

F: 验证 8 类基础字段 + 4 类严监管扩展字段（batch_no / dosage / sop_version / subject_id）的自动推断、
   统计依据完整度、CSV/JSONL/XLSX 读取、匿名表头盲测、纯噪声列 unknown 与误导列名防御
R: src/zhclean/governance/profiler.py、src/zhclean/governance/io_table.py、src/zhclean/cli.py
A: uv run --project . pytest tests/test_profile.py -q
"""

from __future__ import annotations

import builtins
import io
import json
from pathlib import Path

import pytest

from zhclean.cli import main
from zhclean.governance.io_table import (
    PHARMA_DEMO_HEADER,
    PHARMA_DEMO_ROWS,
    TabularData,
    get_pharma_demo_table,
    load_tabular,
    render_csv_text,
    sha256_bytes,
)
from zhclean.governance.profiler import UNKNOWN_THRESHOLD, profile_column, profile_table


def run_cli(argv: list[str], stdin_text: str = ""):
    out, err = io.StringIO(), io.StringIO()
    code = main(argv, stdin=io.StringIO(stdin_text), stdout=out, stderr=err)
    return code, out.getvalue(), err.getvalue()


def test_profile_pharma_demo_detects_all_columns():
    demo = get_pharma_demo_table()
    prof = profile_table(demo)
    assert prof["rows"] == len(PHARMA_DEMO_ROWS)
    assert prof["columns_count"] == len(PHARMA_DEMO_HEADER)
    mapping = prof["inferred_mapping"]
    expected = {
        "subject_id": "subject_id",
        "batch_no": "batch_no",
        "dosage": "dosage",
        "sop_version": "sop_version",
        "person": "person",
        "phone": "phone",
        "idcard": "idcard",
        "email": "email",
        "company": "company",
        "address": "address",
        "manufacture_date": "date",
        "expiry_date": "date",
    }
    assert mapping == expected
    assert set(prof["summary"]["regulated_columns"]) == {"subject_id", "batch_no", "dosage", "sop_version"}
    assert prof["summary"]["unknown_columns"] == []


def test_profile_anonymous_headers_blind_test_all_12_types():
    """能红阴性对照：彻底剥离真实列名（全改为 col_01..col_13），仅凭值特征仍须准确识别全部 12 类字段。"""
    amounts = [
        "12800元", "2.5万元", "3,600.50元", "880元", "15000元", "9200元",
        "4500元", "1.2万元", "6700元", "8900元", "3100元", "4200元",
        "5300元", "6400元", "7500元", "8600元",
    ]
    rows_with_amount = [list(r) + [amounts[i]] for i, r in enumerate(PHARMA_DEMO_ROWS)]
    anon_header = [f"col_{i:02d}" for i in range(1, len(PHARMA_DEMO_HEADER) + 2)]
    csv_text = render_csv_text(anon_header, rows_with_amount)
    tab = TabularData(
        header=anon_header,
        rows=rows_with_amount,
        fmt="csv",
        source_name="blind.csv",
        raw_bytes=csv_text.encode("utf-8"),
        sha256=sha256_bytes(csv_text.encode("utf-8")),
    )
    prof = profile_table(tab)
    expected_types = [
        "subject_id", "batch_no", "dosage", "sop_version",
        "person", "phone", "idcard", "email",
        "company", "address", "date", "date", "amount",
    ]
    got_types = [c["inferred_type"] for c in prof["columns"]]
    assert got_types == expected_types
    # 盲测中任何一列都不得依赖列名提示
    for c in prof["columns"]:
        assert c["evidence"]["header_hint_used"] is False
        assert c["confidence"] >= UNKNOWN_THRESHOLD
        ev = c["evidence"]
        for key in ("null_rate", "unique_rate", "length_entropy", "regex_hit_rate", "value_distribution", "rationale"):
            assert key in ev


def test_profile_noise_column_must_be_unknown():
    """能红阴性对照：纯随机杂乱文本列必须判为 unknown，不得强行贴错标签。"""
    col = profile_column("misc_notes", ["alpha123", "随便写点什么", "foo_bar!", "N/A", "test-case-xyz", "999"])
    assert col["inferred_type"] == "unknown"
    assert col["category"] == "unknown"
    assert col["confidence"] < UNKNOWN_THRESHOLD


def test_profile_misleading_header_cannot_override_data():
    """能红阴性对照：表头写 email 但内容是噪声 → 仍判 unknown；表头写 备注 但内容是手机号 → 识别 phone。"""
    fake_email = profile_column("email", ["hello", "world", "12345", "备注甲", "备注乙"])
    assert fake_email["inferred_type"] == "unknown"

    disguised_phone = profile_column("备注", ["13800138001", "+86 139-1234-5678", "137 0000 1111", "15812345678"])
    assert disguised_phone["inferred_type"] == "phone"


def test_profile_wide_jsonl_input(tmp_path: Path):
    p = tmp_path / "records.jsonl"
    records = [
        {"col_a": "SUBJ-001", "col_b": "LOT-20260315-01", "col_c": "50mg", "col_d": "SOP-QA-012-v2.1"},
        {"col_a": "SUBJ-002", "col_b": "LOT-20260315-01", "col_c": "100mg/day", "col_d": "SOP-QA-012-v2.1"},
        {"col_a": "SUBJ-003", "col_b": "LOT-20260320-02", "col_c": "2.5mL", "col_d": "SOP-QA-012-v2.1"},
    ]
    p.write_text("\n".join(json.dumps(r, ensure_ascii=False) for r in records) + "\n", encoding="utf-8")
    tab = load_tabular(p)
    assert tab.fmt == "jsonl" and not tab.is_narrow_jsonl
    prof = profile_table(tab)
    assert prof["inferred_mapping"] == {
        "col_a": "subject_id",
        "col_b": "batch_no",
        "col_c": "dosage",
        "col_d": "sop_version",
    }


def test_profile_xlsx_missing_openpyxl_gives_clear_error(tmp_path: Path, monkeypatch):
    """未装 openpyxl 时读 .xlsx 必须给出清晰中文安装指引，CLI 退出码 1。"""
    fake_xlsx = tmp_path / "data.xlsx"
    fake_xlsx.write_bytes(b"PK\x03\x04fake")

    real_import = builtins.__import__

    def fake_import(name, *args, **kwargs):
        if name == "openpyxl":
            raise ImportError("No module named 'openpyxl'")
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", fake_import)
    code, _, err = run_cli(["profile", "--input", str(fake_xlsx)])
    assert code == 1 and "openpyxl" in err


def test_cli_profile_csv_end_to_end(tmp_path: Path):
    src = tmp_path / "in.csv"
    out = tmp_path / "prof.json"
    src.write_text(render_csv_text(PHARMA_DEMO_HEADER, PHARMA_DEMO_ROWS), encoding="utf-8")
    code, so, _ = run_cli(["profile", "--input", str(src), "--out", str(out)])
    assert code == 0 and out.is_file() and "严监管字段 4 列" in so
    got = json.loads(out.read_text(encoding="utf-8"))
    assert got["inferred_mapping"]["batch_no"] == "batch_no"
    assert len(got["input_sha256"]) == 64


def test_real_xlsx_profile_report_audit_and_mcp_end_to_end(tmp_path: Path):
    """真实 openpyxl 端到端测试：写入 .xlsx → profile / report --html / audit / MCP profile & audit_dry_run。"""
    openpyxl = pytest.importorskip("openpyxl")

    xlsx_path = tmp_path / "pharma_clinical.xlsx"
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.append(PHARMA_DEMO_HEADER)
    for row in PHARMA_DEMO_ROWS:
        ws.append(row)
    wb.save(xlsx_path)
    wb.close()

    # 1. CLI profile on real .xlsx
    prof_out = tmp_path / "xlsx_prof.json"
    code, so, err = run_cli(["profile", "--input", str(xlsx_path), "--out", str(prof_out)])
    assert code == 0, err
    assert "严监管字段 4 列" in so
    prof = json.loads(prof_out.read_text(encoding="utf-8"))
    assert prof["format"] == "xlsx"
    assert prof["rows"] == len(PHARMA_DEMO_ROWS)
    assert set(prof["summary"]["regulated_columns"]) == {"subject_id", "batch_no", "dosage", "sop_version"}

    # 2. CLI report --html + --emit-receipt on real .xlsx
    html_out = tmp_path / "xlsx_report.html"
    rcpt_out = tmp_path / "xlsx_receipt.json"
    code2, _, err2 = run_cli([
        "report", "--html", "--input", str(xlsx_path),
        "--preset", "pharma_gxp",
        "--out", str(html_out),
        "--emit-receipt", str(rcpt_out),
    ])
    assert code2 == 0, err2
    html_text = html_out.read_text(encoding="utf-8")
    assert "http://" not in html_text and "https://" not in html_text
    rcpt = json.loads(rcpt_out.read_text(encoding="utf-8"))
    assert rcpt["input"]["format"] == "xlsx"
    assert rcpt["verdict"] == "BLOCK"
    assert rcpt["counts"]["cross_column_violations"] >= 3
    assert rcpt["counts"]["auto_fixed"] == 0  # pharma_gxp 不自动篡改

    # 3. CLI audit on real .xlsx
    rcpt_audit = tmp_path / "xlsx_audit_receipt.json"
    code3, so3, err3 = run_cli([
        "audit", "--input", str(xlsx_path),
        "--preset", "pharma_gxp",
        "--emit-receipt", str(rcpt_audit),
    ])
    assert code3 == 0, err3
    assert "裁决=BLOCK" in so3 and rcpt_audit.is_file()

    # 4. MCP handler reading real .xlsx by path
    from zhclean.mcp_server import handle_rpc_request

    mcp_res = handle_rpc_request({
        "jsonrpc": "2.0",
        "id": 99,
        "method": "tools/call",
        "params": {"name": "profile", "arguments": {"path": str(xlsx_path)}},
    })
    assert mcp_res is not None and mcp_res["result"]["isError"] is False
    mcp_prof = json.loads(mcp_res["result"]["content"][0]["text"])
    assert mcp_prof["format"] == "xlsx"
    assert mcp_prof["inferred_mapping"]["dosage"] == "dosage"


def test_real_xlsx_anonymous_headers_blind_profile(tmp_path: Path):
    """真实 .xlsx 匿名表头盲测：仅凭单元格统计特征准确识别所有列。"""
    openpyxl = pytest.importorskip("openpyxl")

    xlsx_path = tmp_path / "blind.xlsx"
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.append([f"col_{i:02d}" for i in range(1, len(PHARMA_DEMO_HEADER) + 1)])
    for row in PHARMA_DEMO_ROWS:
        ws.append(row)
    wb.save(xlsx_path)
    wb.close()

    tab = load_tabular(xlsx_path)
    assert tab.fmt == "xlsx"
    prof = profile_table(tab)
    assert [c["inferred_type"] for c in prof["columns"]] == [
        "subject_id", "batch_no", "dosage", "sop_version",
        "person", "phone", "idcard", "email",
        "company", "address", "date", "date",
    ]

