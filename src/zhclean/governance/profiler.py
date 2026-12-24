"""零字典自动字段画像引擎（8 类基础字段 + 4 类严监管扩展字段）。

F: 基于空值率、唯一率、正则/校验命中率、值域分布与长度香农熵自动推断列类型，输出结构化画像与推断依据
R: rules/*、governance/regulated.py、governance/io_table.py
A: profile_table(tabular) -> dict；被 CLI `zhclean profile`、engine.py、mcp_server.py 调用
S: 严格以列内真实数据统计特征为主（匿名列名盲测可准确识别）；低于阈值 0.60 一律标 unknown 不硬猜
"""

from __future__ import annotations

import datetime
import math
import re
from collections import Counter
from typing import Any

from ..rules import DISPATCH
from ..rules.common import strip_noise, strip_ws_sep
from ..tools.normalize import normalize_with_confidence
from .io_table import TabularData
from .regulated import REGULATED_FIELDS, is_regulated_field, matches_regulated_pattern

BASE_FIELDS: tuple[str, ...] = tuple(DISPATCH)
ALL_PROFILE_TYPES: tuple[str, ...] = BASE_FIELDS + REGULATED_FIELDS
UNKNOWN_THRESHOLD = 0.60

# ============================================================ 轻量正则特征（零外部词典）

_EMAIL_LOOSE_RE = re.compile(r"^[^@\s]+@\s*[A-Za-z0-9.-]+\.[A-Za-z]{2,}[。,.，;；]?$")
_PHONE_LOOSE_RE = re.compile(r"^(?:\+?86[\s\-]?)?1[3-9]\d(?:[\s\-]?\d){8}$")
_IDCARD_SHAPE_RE = re.compile(r"^(?:[1-9]\d{16}[\dXx]|[1-9]\d{14})$")
_DATE_LOOSE_RE = re.compile(r"^(\d{4})[-/\.／．](\d{1,2})[-/\.／．](\d{1,2})$")
_AMOUNT_RE = re.compile(r"^(?:[¥￥$]\s*)?\d{1,3}(?:[,，]?\d{3})*(?:\.\d+)?\s*(?:万元|元|人民币|CNY|RMB)$|^[¥￥$]\s*\d[\d,，]*(?:\.\d+)?$")
_COMPANY_HINT_RE = re.compile(
    r"(?:有限责任公司|股份有限公司|有限公司|集团|药业|制药|生物科技|科技有限公司|临床研究|研究院|研究所|医院|药厂|厂)$"
)
_ADDR_MARKER_RE = re.compile(r"[省市区县镇乡路街巷道弄号栋座幢层室村]")
_CJK_RE = re.compile(r"[\u4e00-\u9fff]")
_PERSON_HONORIFICS = ("先生", "女士", "小姐", "博士", "教授", "医生", "主任")

# 列名仅用于极弱平局消歧（要求值本身证据分 >= 0.50 才加 +0.04，绝不覆盖真实数据特征）
_HEADER_HINTS: dict[str, tuple[str, ...]] = {
    "person": ("person", "name", "姓名", "受试者姓名", "联系人", "患者"),
    "address": ("address", "addr", "地址", "住址", "联系地址"),
    "phone": ("phone", "mobile", "tel", "电话", "手机", "联系电话"),
    "company": ("company", "org", "vendor", "sponsor", "公司", "企业", "申办方", "机构"),
    "amount": ("amount", "price", "fee", "cost", "金额", "费用", "单价", "总价"),
    "date": ("date", "time", "日期", "时间", "出生", "生产", "失效", "给药", "随访", "开户"),
    "idcard": ("idcard", "id_card", "citizen", "身份证", "证件号"),
    "email": ("email", "mail", "邮箱", "电子邮箱"),
    "batch_no": ("batch", "lot", "批号", "批次"),
    "dosage": ("dosage", "dose", "剂量", "用量"),
    "sop_version": ("sop", "wi_ver", "规程", "版本"),
    "subject_id": ("subject", "patient_id", "subj", "受试者编号", "受试者id"),
}


def _shannon_entropy(counts: Counter[int]) -> float:
    total = sum(counts.values())
    if total == 0:
        return 0.0
    ent = 0.0
    for c in counts.values():
        p = c / total
        if p > 0:
            ent -= p * math.log2(p)
    return round(ent, 4)


def _percentile(sorted_vals: list[int], pct: float) -> float:
    if not sorted_vals:
        return 0.0
    k = (len(sorted_vals) - 1) * pct
    f = math.floor(k)
    c = math.ceil(k)
    if f == c:
        return float(sorted_vals[int(k)])
    return round(sorted_vals[f] * (c - k) + sorted_vals[c] * (k - f), 2)


def _char_distribution(vals: list[str]) -> dict[str, float]:
    total_chars = sum(len(v) for v in vals)
    if total_chars == 0:
        return {"cjk_ratio": 0.0, "digit_ratio": 0.0, "ascii_alpha_ratio": 0.0, "symbol_ratio": 0.0}
    cjk = digit = alpha = symbol = 0
    for v in vals:
        for ch in v:
            if "\u4e00" <= ch <= "\u9fff":
                cjk += 1
            elif ch.isdigit():
                digit += 1
            elif ch.isascii() and ch.isalpha():
                alpha += 1
            else:
                symbol += 1
    return {
        "cjk_ratio": round(cjk / total_chars, 4),
        "digit_ratio": round(digit / total_chars, 4),
        "ascii_alpha_ratio": round(alpha / total_chars, 4),
        "symbol_ratio": round(symbol / total_chars, 4),
    }


def _is_calendar_date_loose(val: str) -> bool:
    cleaned, _ = strip_noise(val.strip())
    cleaned = re.sub(r"[\s　]+", "", cleaned)
    m = _DATE_LOOSE_RE.match(cleaned)
    if not m:
        return False
    y, mo, d = int(m.group(1)), int(m.group(2)), int(m.group(3))
    if not (1900 <= y <= 2099):
        return False
    try:
        datetime.date(y, mo, d)
        return True
    except ValueError:
        return False


def _match_base_type(val: str, field: str) -> tuple[bool, bool]:
    """返回 (严格/规则高置信命中, 宽松/形态命中)。"""
    s = val.strip()
    if not s:
        return False, False

    if field == "email":
        _, conf = normalize_with_confidence(s, "email")
        strict = conf >= 0.7
        loose = strict or bool(_EMAIL_LOOSE_RE.match(s))
        return strict, loose

    if field == "idcard":
        _, conf = normalize_with_confidence(s, "idcard")
        strict = conf >= 0.7
        cleaned, _ = strip_noise(s)
        compact, _ = strip_ws_sep(cleaned)
        loose = strict or bool(_IDCARD_SHAPE_RE.match(compact))
        return strict, loose

    if field == "phone":
        _, conf = normalize_with_confidence(s, "phone")
        strict = conf >= 0.7
        cleaned, _ = strip_noise(s)
        loose = strict or bool(_PHONE_LOOSE_RE.match(cleaned.strip()))
        return strict, loose

    if field == "date":
        _, conf = normalize_with_confidence(s, "date")
        strict = conf >= 0.7 or _is_calendar_date_loose(s)
        return strict, strict

    if field == "amount":
        _, conf = normalize_with_confidence(s, "amount")
        strict = conf >= 0.7
        cleaned, _ = strip_noise(s)
        loose = strict or bool(_AMOUNT_RE.match(cleaned.strip()))
        return strict, loose

    if field == "company":
        cleaned, _ = strip_noise(s)
        compact = re.sub(r"[\s　]+", "", cleaned)
        has_suffix = bool(_COMPANY_HINT_RE.search(compact))
        if not has_suffix:
            return False, False
        _, conf = normalize_with_confidence(s, "company")
        return (conf >= 0.7 or has_suffix), True

    if field == "address":
        cleaned, _ = strip_noise(s)
        compact = re.sub(r"[\s　]+", "", cleaned)
        if _COMPANY_HINT_RE.search(compact):
            return False, False
        markers = len(_ADDR_MARKER_RE.findall(compact))
        if markers < 2 or len(compact) < 6:
            return False, False
        _, conf = normalize_with_confidence(s, "address")
        strict = conf >= 0.7 or markers >= 3
        return strict, True

    if field == "person":
        cleaned, _ = strip_noise(s, honorifics=_PERSON_HONORIFICS)
        compact = re.sub(r"[\s　]+", "", cleaned)
        if not (2 <= len(compact) <= 4):
            return False, False
        if not all("\u4e00" <= ch <= "\u9fff" for ch in compact):
            return False, False
        if _COMPANY_HINT_RE.search(compact) or len(_ADDR_MARKER_RE.findall(compact)) >= 2:
            return False, False
        _, conf = normalize_with_confidence(s, "person")
        return conf >= 0.7, True

    return False, False


def _header_matches(col_name: str, field: str) -> bool:
    low = col_name.strip().lower()
    return any(tok in low for tok in _HEADER_HINTS.get(field, ()))


def profile_column(col_name: str, raw_values: list[str]) -> dict[str, Any]:
    """对单列执行零字典统计画像，返回推断类型、置信度与可审计统计依据。"""
    total = len(raw_values)
    non_empty = [v for v in raw_values if isinstance(v, str) and v.strip() != ""]
    null_count = total - len(non_empty)
    null_rate = round(null_count / total, 4) if total else 0.0

    if not non_empty:
        return {
            "column": col_name,
            "inferred_type": "unknown",
            "category": "unknown",
            "confidence": 0.0,
            "evidence": {
                "total_rows": total,
                "non_null_count": 0,
                "null_rate": null_rate,
                "unique_count": 0,
                "unique_rate": 0.0,
                "length_entropy": 0.0,
                "length_stats": {"min": 0, "max": 0, "mean": 0.0, "p50": 0.0, "p90": 0.0},
                "value_distribution": _char_distribution([]),
                "regex_hit_rate": 0.0,
                "top_candidates": [],
                "header_hint_used": False,
                "sample_values": [],
                "rationale": "全列为空值，无法推断类型",
            },
        }

    n = len(non_empty)
    unique_count = len(set(non_empty))
    unique_rate = round(unique_count / n, 4)
    lengths = sorted(len(v) for v in non_empty)
    len_entropy = _shannon_entropy(Counter(lengths))
    len_stats = {
        "min": lengths[0],
        "max": lengths[-1],
        "mean": round(sum(lengths) / n, 2),
        "p50": _percentile(lengths, 0.50),
        "p90": _percentile(lengths, 0.90),
    }
    char_dist = _char_distribution(non_empty)
    len_buckets = {
        "short_1_4": round(sum(1 for x in lengths if x <= 4) / n, 4),
        "medium_5_15": round(sum(1 for x in lengths if 5 <= x <= 15) / n, 4),
        "long_16_plus": round(sum(1 for x in lengths if x >= 16) / n, 4),
    }

    candidates: list[dict[str, Any]] = []
    for ftype in ALL_PROFILE_TYPES:
        strict_hits = 0
        loose_hits = 0
        for v in non_empty:
            if is_regulated_field(ftype):
                s_hit, l_hit = matches_regulated_pattern(v, ftype)
            else:
                s_hit, l_hit = _match_base_type(v, ftype)
            if s_hit:
                strict_hits += 1
            if l_hit:
                loose_hits += 1

        strict_rate = strict_hits / n
        loose_rate = loose_hits / n
        if loose_rate == 0.0:
            continue

        # 基础分：严格正则/校验命中权重 0.85 + 宽松形态补充权重 0.12
        score = strict_rate * 0.85 + (loose_rate - strict_rate) * 0.65

        # 结合分布、长度熵与唯一率做统计强化（仅当形态命中本身可靠时生效）
        if ftype == "idcard" and loose_rate >= 0.5:
            if len_stats["p50"] in (15.0, 18.0, 19.0) and len_entropy <= 1.5:
                score += 0.12
        elif ftype == "phone" and loose_rate >= 0.5:
            if char_dist["digit_ratio"] >= 0.70 and len_entropy <= 2.0:
                score += 0.12
        elif ftype == "date" and loose_rate >= 0.5:
            if len_stats["min"] >= 8 and len_stats["max"] <= 18 and len_entropy <= 2.0:
                score += 0.12
        elif ftype == "email" and loose_rate >= 0.5:
            if char_dist["ascii_alpha_ratio"] >= 0.45:
                score += 0.12
        elif ftype == "amount" and loose_rate >= 0.5:
            if char_dist["digit_ratio"] >= 0.35:
                score += 0.10
        elif ftype == "person" and loose_rate >= 0.5:
            if char_dist["cjk_ratio"] >= 0.75 and len_stats["mean"] <= 4.5 and len_entropy <= 1.8:
                score += 0.10
        elif ftype == "company" and loose_rate >= 0.5:
            if char_dist["cjk_ratio"] >= 0.70 and len_stats["mean"] >= 6.0:
                score += 0.12
        elif ftype == "address" and loose_rate >= 0.5:
            if char_dist["cjk_ratio"] >= 0.55 and len_stats["mean"] >= 8.0:
                score += 0.12
        elif ftype == "batch_no" and loose_rate >= 0.5:
            # 批号通常同批复用（中低唯一率）且结构定长（低长度熵）
            if len_entropy <= 2.0:
                score += 0.08
            if unique_rate <= 0.85:
                score += 0.05
        elif ftype == "sop_version" and loose_rate >= 0.5:
            # SOP 版本通常复用率极高、长度熵低
            if len_entropy <= 2.0:
                score += 0.08
            if unique_rate <= 0.75:
                score += 0.05
        elif ftype == "dosage" and loose_rate >= 0.5:
            if char_dist["digit_ratio"] >= 0.25 and len_stats["mean"] <= 14.0:
                score += 0.12
        elif ftype == "subject_id" and loose_rate >= 0.5:
            # 受试者编号高唯一率或按访视规律出现、低长度熵
            if len_entropy <= 2.0:
                score += 0.08
            if unique_rate >= 0.50:
                score += 0.05

        hint_used = False
        if score >= 0.50 and _header_matches(col_name, ftype):
            score += 0.04
            hint_used = True

        score = round(min(score, 0.99), 4)
        candidates.append({
            "type": ftype,
            "score": score,
            "strict_hit_rate": round(strict_rate, 4),
            "loose_hit_rate": round(loose_rate, 4),
            "header_hint_used": hint_used,
        })

    # 排序：得分优先；平局时更具体的严监管/结构化字段优先于泛化中文文本
    candidates.sort(key=lambda c: (c["score"], c["strict_hit_rate"], c["loose_hit_rate"]), reverse=True)
    top3 = [
        {"type": c["type"], "score": c["score"], "hit_rate": c["loose_hit_rate"]}
        for c in candidates[:3]
    ]

    if candidates and candidates[0]["score"] >= UNKNOWN_THRESHOLD:
        best = candidates[0]
        inferred = best["type"]
        category = "regulated" if is_regulated_field(inferred) else "base"
        conf = best["score"]
        hit_rate = best["loose_hit_rate"]
        hint_used = best["header_hint_used"]
        rationale = (
            f"基于值特征推断为 {inferred}（{'严监管扩展' if category == 'regulated' else '基础字段'}）："
            f"形态/校验命中率 {hit_rate:.1%}（严格 {best['strict_hit_rate']:.1%}），"
            f"空值率 {null_rate:.1%}，唯一率 {unique_rate:.1%}，长度熵 {len_entropy:.2f} bit"
        )
    else:
        inferred = "unknown"
        category = "unknown"
        conf = round(candidates[0]["score"], 4) if candidates else 0.0
        hit_rate = candidates[0]["loose_hit_rate"] if candidates else 0.0
        hint_used = False
        rationale = (
            f"最高候选得分 {conf:.2f} 低于阈值 {UNKNOWN_THRESHOLD:.2f}，按「宁可未知绝不硬猜」判为 unknown"
        )

    samples = list(dict.fromkeys(non_empty))[:5]
    return {
        "column": col_name,
        "inferred_type": inferred,
        "category": category,
        "confidence": conf,
        "evidence": {
            "total_rows": total,
            "non_null_count": n,
            "null_rate": null_rate,
            "unique_count": unique_count,
            "unique_rate": unique_rate,
            "length_entropy": len_entropy,
            "length_stats": len_stats,
            "value_distribution": {**char_dist, "length_buckets": len_buckets},
            "regex_hit_rate": hit_rate,
            "top_candidates": top3,
            "header_hint_used": hint_used,
            "sample_values": samples,
            "rationale": rationale,
        },
    }


def profile_table(tabular: TabularData) -> dict[str, Any]:
    """对整张表执行零字典字段画像，返回结构化画像结果。"""
    columns_profile: list[dict[str, Any]] = []
    inferred_map: dict[str, str] = {}
    for idx, col_name in enumerate(tabular.header):
        col_vals = [row[idx] if idx < len(row) else "" for row in tabular.rows]
        prof = profile_column(col_name, col_vals)
        columns_profile.append(prof)
        if prof["inferred_type"] != "unknown":
            inferred_map[col_name] = prof["inferred_type"]

    regulated_detected = [
        p["column"] for p in columns_profile if p["category"] == "regulated"
    ]
    base_detected = [
        p["column"] for p in columns_profile if p["category"] == "base"
    ]
    unknown_cols = [
        p["column"] for p in columns_profile if p["category"] == "unknown"
    ]

    return {
        "source": tabular.source_name,
        "format": tabular.fmt,
        "input_sha256": tabular.sha256,
        "rows": len(tabular.rows),
        "columns_count": len(tabular.header),
        "inferred_mapping": inferred_map,
        "summary": {
            "base_columns": base_detected,
            "regulated_columns": regulated_detected,
            "unknown_columns": unknown_cols,
        },
        "columns": columns_profile,
    }
