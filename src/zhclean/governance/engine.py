"""企业级严监管数据治理引擎（画像 + 三层规则裁决 + 跨列检查 + SHA-256 CSV 备份回滚）。

F: 对二维表（CSV/宽表 JSONL/XLSX/内置样例）与窄表 JSONL 执行三色治理裁决与跨列一致性检查
R: governance/profiler.py、governance/policy.py、governance/crosscheck.py、governance/regulated.py、tools/normalize.py
A: govern_table(...) / govern_narrow_rows(...) / build_csv_backup(...) / rollback_csv_backup(...)
S: 绝不修改入参；严监管字段与低于阈值的单元格绝不自动篡改；SHA-256 备份篡改即拒
"""

from __future__ import annotations

import base64
import copy
import hashlib
import json
import re
from typing import Any

from ..rules.common import CONF_CLEAN, CONF_STRUCTURAL
from ..tools.normalize import normalize_with_confidence
from .crosscheck import parse_calendar_date, run_crosschecks
from .io_table import TabularData, render_csv_text, sha256_bytes
from .policy import GovernancePolicy, load_policy
from .profiler import profile_table
from .regulated import is_regulated_field, validate_regulated

_ISO_DATE_EXACT_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def _normalize_with_enterprise_date(val: str, field_type: str) -> tuple[str, float]:
    """调用既有规则；仅对 date 字段补充 2027–2099 远期合法日期（如药企效期），不改旧 rules/date.py。"""
    after, conf = normalize_with_confidence(val, field_type)
    if field_type == "date" and conf < 0.7:
        dt = parse_calendar_date(val)
        if dt is not None:
            iso = dt.isoformat()
            if _ISO_DATE_EXACT_RE.match(val) and val == iso:
                return val, CONF_CLEAN
            return iso, CONF_STRUCTURAL
    return after, conf


def _evaluate_cell(val: str, field_type: str, policy: GovernancePolicy) -> dict[str, Any]:
    """按方案 A 三色口径裁决单格：返回 color / action / after / suggested / confidence / reason。"""
    s = val if isinstance(val, str) else str(val)
    is_empty = s.strip() == ""

    # 1) 空值判定
    if is_empty:
        if policy.is_required(field_type) or (policy.strict_compliance and is_regulated_field(field_type)):
            return {
                "color": "red",
                "action": "block",
                "before": s,
                "after": s,
                "suggested": None,
                "confidence": 0.0,
                "reason": f"严监管/必填字段 {field_type} 为空值，阻断人工核验",
            }
        return {
            "color": "green",
            "action": "pass",
            "before": s,
            "after": s,
            "suggested": None,
            "confidence": CONF_CLEAN,
            "reason": "空值（非必填）",
        }

    # 2) 严监管扩展字段：强制 flag_only，绝不自动修改
    if is_regulated_field(field_type):
        res = validate_regulated(s, field_type)
        if res.status == "valid":
            return {
                "color": "green",
                "action": "pass",
                "before": s,
                "after": s,
                "suggested": None,
                "confidence": res.confidence,
                "reason": res.reason,
            }
        if res.status == "suggest":
            return {
                "color": "yellow",
                "action": "flag_only",
                "before": s,
                "after": s,  # 绝不自动篡改原值
                "suggested": res.suggestion,
                "confidence": res.confidence,
                "reason": res.reason,
            }
        return {
            "color": "red",
            "action": "block",
            "before": s,
            "after": s,
            "suggested": None,
            "confidence": res.confidence,
            "reason": res.reason,
        }

    # 3) 策略自定义正则（可选）
    fp = policy.fields.get(field_type)
    if fp and fp.pattern and not re.search(fp.pattern, s):
        return {
            "color": "red",
            "action": "block",
            "before": s,
            "after": s,
            "suggested": None,
            "confidence": 0.1,
            "reason": f"未匹配策略自定义正则：{fp.pattern}",
        }

    # 4) 基础 8 类字段
    cand, conf = _normalize_with_enterprise_date(s, field_type)
    action_policy = policy.action_for(field_type)
    threshold = policy.threshold_for(field_type)

    if cand == s and conf >= CONF_CLEAN:
        return {
            "color": "green",
            "action": "pass",
            "before": s,
            "after": s,
            "suggested": None,
            "confidence": conf,
            "reason": "值已规范",
        }

    if cand != s:
        if action_policy in ("flag_only", "block"):
            return {
                "color": "yellow",
                "action": "flag_only",
                "before": s,
                "after": s,  # 受保护字段绝不自动篡改
                "suggested": cand,
                "confidence": conf,
                "reason": f"受保护字段（策略={action_policy}）禁止自动篡改，仅输出建议值",
            }
        if conf >= threshold:
            return {
                "color": "green",
                "action": "auto_fix",
                "before": s,
                "after": cand,
                "suggested": cand,
                "confidence": conf,
                "reason": f"置信度 {conf:.2f} >= 阈值 {threshold:.2f}，执行无损自动规范化",
            }
        return {
            "color": "yellow",
            "action": "review",
            "before": s,
            "after": s,  # 低于阈值绝不自动修改
            "suggested": cand,
            "confidence": conf,
            "reason": f"置信度 {conf:.2f} < 自动修改阈值 {threshold:.2f}，拦截为待人工复核",
        }

    # cand == s 且未达到规范态
    if conf < 0.7:
        return {
            "color": "red",
            "action": "block",
            "before": s,
            "after": s,
            "suggested": None,
            "confidence": conf,
            "reason": "无足够证据或校验闸门失败，阻断人工核验",
        }

    return {
        "color": "yellow",
        "action": "review",
        "before": s,
        "after": s,
        "suggested": None,
        "confidence": conf,
        "reason": "存在不确定因素，建议人工复核",
    }


def compute_verdict(counts: dict[str, int]) -> str:
    """合规裁决：存在任意红灯或跨列冲突 → BLOCK；存在黄灯 → WARN；全绿 → PASS。"""
    if counts.get("red", 0) > 0 or counts.get("cross_column_violations", 0) > 0:
        return "BLOCK"
    if counts.get("yellow", 0) > 0:
        return "WARN"
    return "PASS"


def govern_table(
    tabular: TabularData,
    *,
    policy: GovernancePolicy | None = None,
    preset: str | None = None,
    config_path: str | None = None,
    config_yaml: str | None = None,
    columns: dict[str, str] | None = None,
) -> dict[str, Any]:
    """对二维表执行完整治理管线：自动画像 → 三层规则裁决 → 跨列逻辑核验。"""
    pol = policy or load_policy(preset=preset, config_path=config_path, config_yaml=config_yaml)
    profile = profile_table(tabular)

    # 列映射：用户显式指定的 columns 优先覆盖自动画像
    col_types: dict[str, str] = dict(profile["inferred_mapping"])
    if columns:
        for col, ftype in columns.items():
            if col not in tabular.header:
                raise ValueError(f"列名 {col!r} 不在表头中（表头：{tabular.header}）")
            col_types[col] = ftype

    cleaned_rows: list[list[str]] = []
    cell_findings: list[dict[str, Any]] = []
    counts = {
        "green": 0,
        "yellow": 0,
        "red": 0,
        "total_cells": 0,
        "auto_fixed": 0,
        "flagged": 0,
        "blocked": 0,
        "cross_column_violations": 0,
    }
    by_column: dict[str, dict[str, int]] = {}

    for row_no, row in enumerate(tabular.rows, 1):
        new_row = list(row)
        for col_idx, col_name in enumerate(tabular.header):
            val = row[col_idx] if col_idx < len(row) else ""
            ftype = col_types.get(col_name)
            if not ftype:
                continue  # unknown 未映射列：保持原样不计入误判
            ev = _evaluate_cell(val, ftype, pol)
            counts["total_cells"] += 1
            counts[ev["color"]] += 1
            if ev["action"] == "auto_fix":
                counts["auto_fixed"] += 1
                if col_idx < len(new_row):
                    new_row[col_idx] = ev["after"]
            elif ev["action"] in ("flag_only", "review"):
                counts["flagged"] += 1
            elif ev["action"] == "block":
                counts["blocked"] += 1

            c_stat = by_column.setdefault(
                col_name,
                {"field_type": ftype, "green": 0, "yellow": 0, "red": 0, "auto_fixed": 0},  # type: ignore[dict-item]
            )
            c_stat[ev["color"]] += 1
            if ev["action"] == "auto_fix":
                c_stat["auto_fixed"] += 1

            cell_findings.append({
                "row": row_no,
                "column": col_name,
                "field_type": ftype,
                "color": ev["color"],
                "action": ev["action"],
                "before": ev["before"],
                "after": ev["after"],
                "suggested": ev["suggested"],
                "confidence": ev["confidence"],
                "reason": ev["reason"],
            })
        cleaned_rows.append(new_row)

    # 跨列逻辑一致性检查（始终针对原始表格值执行，避免自动修改掩盖逻辑问题）
    crosscheck = run_crosschecks(tabular.header, tabular.rows, col_types, pol)
    counts["cross_column_violations"] = crosscheck["violation_count"]

    verdict = compute_verdict(counts)
    cleaned_csv = render_csv_text(tabular.header, cleaned_rows)

    return {
        "source": tabular.source_name,
        "format": tabular.fmt,
        "input_sha256": tabular.sha256,
        "header": list(tabular.header),
        "original_rows": [list(r) for r in tabular.rows],
        "cleaned_rows": cleaned_rows,
        "cleaned_csv": cleaned_csv,
        "cleaned_sha256": sha256_bytes(cleaned_csv.encode("utf-8")),
        "policy": pol.to_summary_dict(),
        "profile": profile,
        "column_mapping": col_types,
        "counts": counts,
        "verdict": verdict,
        "by_column": by_column,
        "cell_findings": cell_findings,
        "crosscheck": crosscheck,
    }


def govern_narrow_rows(
    rows: list[dict],
    *,
    input_sha256: str,
    source_name: str,
    policy: GovernancePolicy | None = None,
    preset: str | None = None,
    config_path: str | None = None,
    config_yaml: str | None = None,
) -> dict[str, Any]:
    """对既有窄表 JSONL（{id, field, value}）执行三层规则治理裁决。"""
    pol = policy or load_policy(preset=preset, config_path=config_path, config_yaml=config_yaml)
    cleaned_rows: list[dict] = []
    cell_findings: list[dict[str, Any]] = []
    counts = {
        "green": 0,
        "yellow": 0,
        "red": 0,
        "total_cells": 0,
        "auto_fixed": 0,
        "flagged": 0,
        "blocked": 0,
        "cross_column_violations": 0,
    }

    for row_no, row in enumerate(rows, 1):
        ftype = str(row.get("field", ""))
        val = row.get("value", "")
        ev = _evaluate_cell(val if isinstance(val, str) else str(val), ftype, pol)
        counts["total_cells"] += 1
        counts[ev["color"]] += 1

        new_row = copy.deepcopy(row)
        if ev["action"] == "auto_fix" and ev["after"] != val:
            counts["auto_fixed"] += 1
            new_row["_before"] = val
            new_row["value"] = ev["after"]
        elif ev["action"] in ("flag_only", "review"):
            counts["flagged"] += 1
        elif ev["action"] == "block":
            counts["blocked"] += 1
        cleaned_rows.append(new_row)

        cell_findings.append({
            "row": row_no,
            "id": row.get("id"),
            "column": ftype,
            "field_type": ftype,
            "color": ev["color"],
            "action": ev["action"],
            "before": ev["before"],
            "after": ev["after"],
            "suggested": ev["suggested"],
            "confidence": ev["confidence"],
            "reason": ev["reason"],
        })

    verdict = compute_verdict(counts)
    return {
        "source": source_name,
        "format": "jsonl",
        "input_sha256": input_sha256,
        "policy": pol.to_summary_dict(),
        "cleaned_rows": cleaned_rows,
        "counts": counts,
        "verdict": verdict,
        "cell_findings": cell_findings,
        "crosscheck": {"active_rules": [], "findings": [], "violation_count": 0},
    }


# ============================================================ CSV 字节级 SHA-256 备份与回滚

def _csv_backup_checksum(
    header: list[str],
    original_rows: list[list[str]],
    original_sha256: str,
    cleaned_sha256: str,
) -> str:
    blob = json.dumps(
        {
            "format": "csv",
            "header": header,
            "rows": original_rows,
            "original_sha256": original_sha256,
            "cleaned_sha256": cleaned_sha256,
        },
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()


def build_csv_backup(
    header: list[str],
    original_rows: list[list[str]],
    cleaned_rows: list[list[str]],
    *,
    original_bytes: bytes | None = None,
) -> dict[str, Any]:
    """构造带双向字节级 SHA-256 绑定的 CSV 备份对象（供 zhclean rollback 逐字节验真恢复）。"""
    orig_copy = copy.deepcopy(original_rows)
    raw_orig = (
        original_bytes
        if original_bytes is not None
        else render_csv_text(header, orig_copy).encode("utf-8")
    )
    cleaned_csv = render_csv_text(header, cleaned_rows)
    orig_sha = sha256_bytes(raw_orig)
    cleaned_sha = sha256_bytes(cleaned_csv.encode("utf-8"))
    return {
        "format": "csv",
        "header": list(header),
        "rows": orig_copy,
        "original_bytes_b64": base64.b64encode(raw_orig).decode("ascii"),
        "original_sha256": orig_sha,
        "cleaned_sha256": cleaned_sha,
        "checksum": _csv_backup_checksum(list(header), orig_copy, orig_sha, cleaned_sha),
    }


def rollback_csv_backup(cleaned_bytes: bytes, backup: dict[str, Any]) -> bytes:
    """验证清洗后 CSV 字节与备份 checksum，校验通过则返回逐字节原文件内容，篡改任一字节即拒。"""
    required = {"format", "header", "rows", "original_sha256", "cleaned_sha256", "checksum"}
    if not isinstance(backup, dict) or not required <= backup.keys() or backup.get("format") != "csv":
        raise ValueError("CSV 备份结构不对：缺少必要字段或 format 非 csv")

    actual_cleaned_sha = sha256_bytes(cleaned_bytes)
    if actual_cleaned_sha != backup["cleaned_sha256"]:
        raise ValueError("checksum 不匹配：清洗后的 CSV 已被修改，拒绝回滚")

    expected = _csv_backup_checksum(
        backup["header"], backup["rows"], backup["original_sha256"], actual_cleaned_sha
    )
    if expected != backup["checksum"]:
        raise ValueError("checksum 不匹配：CSV 备份文件已被篡改或与清洗结果不匹配，拒绝回滚")

    if "original_bytes_b64" in backup:
        restored_bytes = base64.b64decode(backup["original_bytes_b64"])
    else:
        restored_bytes = render_csv_text(backup["header"], backup["rows"]).encode("utf-8")

    if sha256_bytes(restored_bytes) != backup["original_sha256"]:
        raise ValueError("checksum 不匹配：恢复后的原表 SHA-256 与记录不一致，拒绝回滚")
    return restored_bytes
