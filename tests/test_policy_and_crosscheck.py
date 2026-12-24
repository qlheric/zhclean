"""三层规则架构（strict_compliance 硬下限守卫）与跨列逻辑一致性检查测试（含能红阴性对照）。

F: 验证 general / pharma_gxp / finance 三套预设、YAML 继承覆写、Layer 1 违规直接 exit 2、
   严监管字段 flag_only 绝不自动篡改、跨列日期先后与同主键冲突的正反对照
R: src/zhclean/governance/policy.py、src/zhclean/governance/crosscheck.py、src/zhclean/governance/engine.py、src/zhclean/cli.py
A: uv run --project . pytest tests/test_policy_and_crosscheck.py -q
"""

from __future__ import annotations

import io
from pathlib import Path

import pytest

from zhclean.cli import main
from zhclean.governance.engine import govern_table
from zhclean.governance.io_table import get_pharma_demo_table, load_tabular
from zhclean.governance.policy import (
    BUILTIN_PRESETS,
    CORE_REGULATED_FIELDS,
    STRICT_MIN_THRESHOLD,
    PolicyViolationError,
    load_policy,
)


def run_cli(argv: list[str], stdin_text: str = ""):
    out, err = io.StringIO(), io.StringIO()
    code = main(argv, stdin=io.StringIO(stdin_text), stdout=out, stderr=err)
    return code, out.getvalue(), err.getvalue()


# ---- 三套内置预设加载 ----
@pytest.mark.parametrize("preset,expected_strict,min_thresh", [
    ("general", False, 0.90),
    ("pharma_gxp", True, 0.95),
    ("finance", True, 0.95),
])
def test_builtin_presets_load_and_sha256_deterministic(preset, expected_strict, min_thresh):
    p1 = load_policy(preset=preset)
    p2 = load_policy(preset=preset)
    assert p1.strict_compliance is expected_strict
    assert p1.auto_fix_threshold >= min_thresh
    assert p1.config_sha256 == p2.config_sha256 and len(p1.config_sha256) == 64


# ---- 能红阴性对照：Layer 1 strict_compliance 硬下限守卫 ----
@pytest.mark.parametrize("bad_yaml", [
    "extends: pharma_gxp\nauto_fix_threshold: 0.94\n",
    "extends: finance\nauto_fix_threshold: 0.80\n",
    "strict_compliance: true\nauto_fix_threshold: 0.949\n",
    "extends: pharma_gxp\nfields:\n  phone:\n    auto_fix_threshold: 0.90\n",
    "extends: pharma_gxp\nstrict_compliance: false\n",
    "extends: finance\nstrict_compliance: false\n",
])
def test_strict_threshold_and_downgrade_violation_rejected_with_exit_2(tmp_path: Path, bad_yaml: str):
    """能红阴性对照：任何将严格模式阈值调低至 <0.95 或降级 strict_compliance 的 YAML 均须直接拒绝且 CLI exit 2。"""
    with pytest.raises(PolicyViolationError):
        load_policy(config_yaml=bad_yaml)

    cfg = tmp_path / "bad.yaml"
    cfg.write_text(bad_yaml, encoding="utf-8")
    code, _, err = run_cli(["report", "--html", "--demo", "--config", str(cfg)])
    assert code == 2 and "合规策略错误" in err


@pytest.mark.parametrize("reg_field", sorted(CORE_REGULATED_FIELDS))
@pytest.mark.parametrize("base_preset", BUILTIN_PRESETS)
def test_regulated_field_auto_fix_forbidden_in_all_presets_exit_2(tmp_path: Path, reg_field: str, base_preset: str):
    """能红阴性对照：四类严监管字段在任意预设下均严禁配置为 auto_fix，违反直接 exit 2。"""
    bad_yaml = f"extends: {base_preset}\nfields:\n  {reg_field}:\n    action: auto_fix\n"
    with pytest.raises(PolicyViolationError):
        load_policy(config_yaml=bad_yaml)

    cfg = tmp_path / f"bad_{reg_field}.yaml"
    cfg.write_text(bad_yaml, encoding="utf-8")
    code, _, err = run_cli(["audit", "--input", "-", "--config", str(cfg)], "a,b\n1,2\n")
    assert code == 2 and "合规策略错误" in err


def test_strict_protected_fields_auto_fix_forbidden():
    """pharma_gxp 保护 idcard/date，finance 保护 amount/idcard，严禁覆写为 auto_fix。"""
    with pytest.raises(PolicyViolationError):
        load_policy(config_yaml="extends: pharma_gxp\nfields:\n  idcard:\n    action: auto_fix\n")
    with pytest.raises(PolicyViolationError):
        load_policy(config_yaml="extends: finance\nfields:\n  amount:\n    action: auto_fix\n")


def test_pharma_gxp_never_auto_mutates_regulated_or_subthreshold_cells():
    """方案 A 验证：pharma_gxp（>=0.95）下严监管字段与 0.9/0.7 建议修改全部标黄不改原值。"""
    demo = get_pharma_demo_table()
    gov = govern_table(demo, preset="pharma_gxp")
    assert gov["counts"]["auto_fixed"] == 0
    assert gov["cleaned_rows"] == gov["original_rows"]
    assert gov["counts"]["green"] > 0
    assert gov["counts"]["yellow"] > 0
    assert gov["counts"]["red"] > 0
    assert gov["verdict"] == "BLOCK"


def test_general_preset_auto_fixes_base_but_never_regulated():
    """general 预设（0.90）允许基础列无损结构清洗，但严监管列依然强制 flag_only 纹丝不动。"""
    csv_text = (
        "subject_id,batch_no,dosage,sop_version,person,phone\n"
        "subj 001,lot-20260315-01,50 MG,sop-qa-012 v2.1,范 童言,+86 138-0013-8000\n"
    )
    tab = load_tabular(content=csv_text, fmt="csv")
    gov = govern_table(tab, preset="general")
    row = gov["cleaned_rows"][0]
    # 严监管 4 列绝对原样不动
    assert row[:4] == ["subj 001", "lot-20260315-01", "50 MG", "sop-qa-012 v2.1"]
    # 基础 2 列结构清洗（0.90 >= 0.90）自动规范化
    assert row[4:] == ["范童言", "13800138000"]
    assert gov["counts"]["auto_fixed"] == 2
    assert gov["counts"]["yellow"] == 4


# ---- 跨列逻辑一致性检查：正反能红对照 ----
def test_crosscheck_date_order_violation_vs_clean_control():
    """日期倒挂必报红；正常先后顺序 0 误报。"""
    bad_csv = "manufacture_date,expiry_date\n2026-06-01,2026-01-01\n2026-03-01,2028-03-01\n"
    gov_bad = govern_table(load_tabular(content=bad_csv, fmt="csv"), preset="pharma_gxp")
    cc_bad = gov_bad["crosscheck"]["findings"]
    assert len(cc_bad) == 1
    assert cc_bad[0]["rule_type"] == "date_order"
    assert cc_bad[0]["rows"] == [1]
    assert cc_bad[0]["source"] == "policy"
    assert gov_bad["verdict"] == "BLOCK"

    # 阴性对照：全部正常日期顺序 → 0 冲突
    ok_csv = "manufacture_date,expiry_date\n2026-01-01,2026-06-01\n2026-03-01,2026-03-01\n"
    gov_ok = govern_table(load_tabular(content=ok_csv, fmt="csv"), preset="pharma_gxp")
    assert gov_ok["crosscheck"]["violation_count"] == 0
    assert gov_ok["verdict"] == "PASS"


def test_crosscheck_primary_key_conflict_vs_consistent_control():
    """同主键关键字段冲突必报红；同主键等价一致值 0 误报。"""
    conflict_csv = (
        "subject_id,person\n"
        "SUBJ-001,林清远\n"
        "SUBJ-001,宋婉宁\n"
    )
    gov_bad = govern_table(load_tabular(content=conflict_csv, fmt="csv"), preset="pharma_gxp")
    cc = gov_bad["crosscheck"]["findings"]
    assert len(cc) == 1
    assert cc[0]["rule_type"] == "primary_key_consistency"
    assert cc[0]["rows"] == [1, 2]
    assert gov_bad["verdict"] == "BLOCK"

    # 阴性对照：同一受试者编号对应等价姓名（仅含空格差异）→ 不报主键冲突
    ok_csv = (
        "subject_id,person\n"
        "SUBJ-001,林清远\n"
        "SUBJ-001,林 清远\n"
    )
    gov_ok = govern_table(load_tabular(content=ok_csv, fmt="csv"), preset="pharma_gxp")
    assert gov_ok["crosscheck"]["violation_count"] == 0


def test_crosscheck_heuristic_discovery_without_policy_rules():
    """general 预设无显式跨列规则时，零配置启发式自动发现仍可捕获日期倒挂并标明 source='heuristic'。"""
    csv_text = "start_date,end_date\n2026-10-10,2026-05-01\n"
    gov = govern_table(load_tabular(content=csv_text, fmt="csv"), preset="general")
    cc = gov["crosscheck"]["findings"]
    assert len(cc) == 1 and cc[0]["source"] == "heuristic" and cc[0]["rows"] == [1]


def test_strict_min_threshold_constant_is_095():
    assert STRICT_MIN_THRESHOLD == 0.95
