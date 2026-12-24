"""跨列逻辑一致性检查引擎（日期先后 + 同主键关键字段冲突）。

F: 支持 YAML 显式声明（policy）+ 零配置启发式自动发现（heuristic），标明规则来源与命中行号
R: governance/policy.py、governance/profiler.py、governance/regulated.py、rules/*
A: run_crosschecks(header, rows, col_types, policy) -> dict
S: 只读检查，绝不修改输入表格；所有发现明确标注 rule_source（policy | heuristic）与 1-based 行号
"""

from __future__ import annotations

import datetime
import re
from collections import defaultdict
from typing import Any

from ..rules.common import strip_noise
from ..tools.normalize import normalize_with_confidence
from .policy import GovernancePolicy
from .regulated import is_regulated_field, validate_regulated

_DATE_ANY_RE = re.compile(r"^(\d{4})[-/\.／．](\d{1,2})[-/\.／．](\d{1,2})$")

# 启发式日期先后配对模式：(较早列关键词, 较晚列关键词, 规则名)
_HEURISTIC_DATE_PAIRS: tuple[tuple[tuple[str, ...], tuple[str, ...], str], ...] = (
    (("manufacture", "mfg", "prod", "生产"), ("expiry", "expire", "exp", "失效", "有效"), "自动发现：生产日期不得晚于失效日期"),
    (("enroll", "screen", "入组", "筛选"), ("dosing", "dose", "treatment", "给药", "治疗"), "自动发现：入组日期不得晚于给药日期"),
    (("dosing", "dose", "给药"), ("followup", "follow_up", "visit", "随访"), "自动发现：给药日期不得晚于随访日期"),
    (("start", "begin", "open", "开始", "起始", "开户"), ("end", "finish", "close", "due", "trade", "结束", "到期", "交易"), "自动发现：起始日期不得晚于结束日期"),
)


def parse_calendar_date(val: str) -> datetime.date | None:
    """解析 1900–2099 合法日期（不改旧 rules/date.py 的 1970–2026 口径）。"""
    if not isinstance(val, str) or not val.strip():
        return None
    norm, conf = normalize_with_confidence(val, "date")
    cand = norm if conf >= 0.7 else val
    cleaned, _ = strip_noise(cand.strip())
    cleaned = re.sub(r"[\s　]+", "", cleaned)
    m = _DATE_ANY_RE.match(cleaned)
    if not m:
        return None
    y, mo, d = int(m.group(1)), int(m.group(2)), int(m.group(3))
    if not (1900 <= y <= 2099):
        return None
    try:
        return datetime.date(y, mo, d)
    except ValueError:
        return None


def _canonical_for_compare(val: str, field_type: str | None) -> str:
    """用于主键分组与一致性比对的只读规范键（绝不写回原数据）。"""
    if not isinstance(val, str):
        return ""
    s = val.strip()
    if not s:
        return ""
    if field_type and is_regulated_field(field_type):
        res = validate_regulated(s, field_type)
        if res.status == "valid":
            return s
        if res.status == "suggest" and res.suggestion:
            return res.suggestion
        return s.upper()
    if field_type == "date":
        dt = parse_calendar_date(s)
        return dt.isoformat() if dt else s
    if field_type:
        norm, conf = normalize_with_confidence(s, field_type)
        return norm if conf >= 0.7 else s
    return re.sub(r"\s+", "", s)


def _resolve_columns(spec: str, header: list[str], col_types: dict[str, str]) -> list[str]:
    """优先按精确列名解析；若表头无同名列，再按字段类型（画像结果）匹配。"""
    if spec in header:
        return [spec]
    return [h for h in header if col_types.get(h) == spec]


def _discover_heuristic_rules(
    header: list[str],
    col_types: dict[str, str],
    existing_date_pairs: set[tuple[str, str]],
    existing_pk_pairs: set[tuple[str, str]],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """零配置启发式跨列规则发现（不重复已有显式策略规则）。"""
    date_cols = [h for h in header if col_types.get(h) == "date"]
    h_date_rules: list[dict[str, Any]] = []
    for earlier_kws, later_kws, rule_name in _HEURISTIC_DATE_PAIRS:
        early_matches = [c for c in date_cols if any(k in c.lower() for k in earlier_kws)]
        late_matches = [c for c in date_cols if any(k in c.lower() for k in later_kws)]
        for ec in early_matches:
            for lc in late_matches:
                if ec != lc and (ec, lc) not in existing_date_pairs:
                    existing_date_pairs.add((ec, lc))
                    h_date_rules.append({
                        "name": rule_name,
                        "earlier": ec,
                        "later": lc,
                        "allow_equal": True,
                        "source": "heuristic",
                    })

    h_pk_rules: list[dict[str, Any]] = []
    # 自动识别 subject_id -> (person, idcard)、batch_no -> sop_version、idcard -> person
    candidates = [
        ("subject_id", ("person", "idcard"), "自动发现：同受试者编号关键身份字段一致"),
        ("batch_no", ("sop_version",), "自动发现：同批号关联 SOP 版本一致"),
        ("idcard", ("person",), "自动发现：同身份证号对应姓名一致"),
    ]
    for pk_type, target_types, rule_name in candidates:
        pk_cols = _resolve_columns(pk_type, header, col_types)
        for pk_col in pk_cols:
            targets: list[str] = []
            for tt in target_types:
                for tc in _resolve_columns(tt, header, col_types):
                    if tc != pk_col and (pk_col, tc) not in existing_pk_pairs:
                        existing_pk_pairs.add((pk_col, tc))
                        targets.append(tc)
            if targets:
                h_pk_rules.append({
                    "name": rule_name,
                    "key": pk_col,
                    "consistent_fields": targets,
                    "source": "heuristic",
                })

    return h_date_rules, h_pk_rules


def run_crosschecks(
    header: list[str],
    rows: list[list[str]],
    col_types: dict[str, str],
    policy: GovernancePolicy,
) -> dict[str, Any]:
    """执行跨列逻辑一致性检查，返回生效规则列表与违规发现明细。"""
    idx_of = {h: i for i, h in enumerate(header)}
    findings: list[dict[str, Any]] = []
    active_rules: list[dict[str, Any]] = []

    seen_date_pairs: set[tuple[str, str]] = set()
    seen_pk_pairs: set[tuple[str, str]] = set()

    # 1) 显式策略规则
    date_rules: list[dict[str, Any]] = []
    for r in policy.cross_column_rules.get("date_order", []):
        ec_list = _resolve_columns(str(r["earlier"]), header, col_types)
        lc_list = _resolve_columns(str(r["later"]), header, col_types)
        for ec in ec_list:
            for lc in lc_list:
                if ec != lc and (ec, lc) not in seen_date_pairs:
                    seen_date_pairs.add((ec, lc))
                    date_rules.append({
                        "name": str(r.get("name", f"{ec} <= {lc}")),
                        "earlier": ec,
                        "later": lc,
                        "allow_equal": bool(r.get("allow_equal", True)),
                        "source": "policy",
                    })

    pk_rules: list[dict[str, Any]] = []
    for r in policy.cross_column_rules.get("primary_key_consistency", []):
        pk_cols = _resolve_columns(str(r["key"]), header, col_types)
        for pk_col in pk_cols:
            targets: list[str] = []
            for tf in r.get("consistent_fields", []):
                for tc in _resolve_columns(str(tf), header, col_types):
                    if tc != pk_col and (pk_col, tc) not in seen_pk_pairs:
                        seen_pk_pairs.add((pk_col, tc))
                        targets.append(tc)
            if targets:
                pk_rules.append({
                    "name": str(r.get("name", f"{pk_col} 一致性")),
                    "key": pk_col,
                    "consistent_fields": targets,
                    "source": "policy",
                })

    # 2) 可选零配置启发式规则
    if policy.enable_heuristic_crosscheck:
        h_dates, h_pks = _discover_heuristic_rules(header, col_types, seen_date_pairs, seen_pk_pairs)
        date_rules.extend(h_dates)
        pk_rules.extend(h_pks)

    # ---- 执行日期先后检查 ----
    for rule in date_rules:
        ec, lc = rule["earlier"], rule["later"]
        ei, li = idx_of[ec], idx_of[lc]
        active_rules.append({
            "rule_type": "date_order",
            "name": rule["name"],
            "source": rule["source"],
            "columns": [ec, lc],
        })
        for row_no, row in enumerate(rows, 1):
            ev = row[ei] if ei < len(row) else ""
            lv = row[li] if li < len(row) else ""
            edt = parse_calendar_date(ev)
            ldt = parse_calendar_date(lv)
            if edt is None or ldt is None:
                continue
            bad = edt > ldt if rule["allow_equal"] else edt >= ldt
            if bad:
                findings.append({
                    "rule_type": "date_order",
                    "rule_name": rule["name"],
                    "source": rule["source"],
                    "severity": "red",
                    "rows": [row_no],
                    "columns": [ec, lc],
                    "message": f"第 {row_no} 行日期逻辑倒挂：{ec}={ev!r} 晚于 {lc}={lv!r}",
                    "details": {
                        "earlier_column": ec,
                        "earlier_value": ev,
                        "earlier_parsed": edt.isoformat(),
                        "later_column": lc,
                        "later_value": lv,
                        "later_parsed": ldt.isoformat(),
                    },
                })

    # ---- 执行同主键关键字段一致性检查 ----
    for rule in pk_rules:
        pk_col = rule["key"]
        pk_idx = idx_of[pk_col]
        pk_type = col_types.get(pk_col)
        active_rules.append({
            "rule_type": "primary_key_consistency",
            "name": rule["name"],
            "source": rule["source"],
            "columns": [pk_col, *rule["consistent_fields"]],
        })
        for target_col in rule["consistent_fields"]:
            t_idx = idx_of[target_col]
            t_type = col_types.get(target_col)
            # group_key -> {canonical_target_val: [(row_no, raw_val), ...]}
            groups: dict[str, dict[str, list[tuple[int, str]]]] = defaultdict(lambda: defaultdict(list))
            for row_no, row in enumerate(rows, 1):
                raw_pk = row[pk_idx] if pk_idx < len(row) else ""
                canon_pk = _canonical_for_compare(raw_pk, pk_type)
                if not canon_pk:
                    continue
                raw_tv = row[t_idx] if t_idx < len(row) else ""
                canon_tv = _canonical_for_compare(raw_tv, t_type)
                if not canon_tv:
                    continue
                groups[canon_pk][canon_tv].append((row_no, raw_tv))

            for pk_val, val_map in groups.items():
                if len(val_map) > 1:
                    involved_rows = sorted(rno for entries in val_map.values() for rno, _ in entries)
                    distinct_raws = [entries[0][1] for entries in val_map.values()]
                    findings.append({
                        "rule_type": "primary_key_consistency",
                        "rule_name": rule["name"],
                        "source": rule["source"],
                        "severity": "red",
                        "rows": involved_rows,
                        "columns": [pk_col, target_col],
                        "message": (
                            f"同主键冲突：{pk_col}={pk_val!r} 在第 {involved_rows} 行的 {target_col} 存在冲突值 {distinct_raws}"
                        ),
                        "details": {
                            "key_column": pk_col,
                            "key_value": pk_val,
                            "target_column": target_col,
                            "conflicting_values": distinct_raws,
                        },
                    })

    return {
        "active_rules": active_rules,
        "findings": findings,
        "violation_count": len(findings),
    }
