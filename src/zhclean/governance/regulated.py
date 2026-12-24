"""严监管扩展字段注册表与校验器（不污染基础 8 类 rules.DISPATCH）。

F: 定义 batch_no / dosage / sop_version / subject_id 四类严监管字段的校验与建议口径
R: governance/profiler.py、governance/policy.py、governance/engine.py
A: validate_regulated(value, field) -> RegulatedResult
S: 严监管字段绝不自动篡改（flag_only）；本模块仅输出校验状态与建议值，由策略层执行硬拦截
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from ..rules.common import strip_noise

REGULATED_FIELDS: tuple[str, ...] = (
    "batch_no",
    "dosage",
    "sop_version",
    "subject_id",
)

REGULATED_FIELD_SET: frozenset[str] = frozenset(REGULATED_FIELDS)

REGULATED_LABELS: dict[str, str] = {
    "batch_no": "生产/检验批号",
    "dosage": "给药剂量",
    "sop_version": "SOP 版本号",
    "subject_id": "受试者编号",
}


@dataclass(frozen=True)
class RegulatedResult:
    """严监管字段单格校验结果。status ∈ {'valid', 'suggest', 'invalid'}。"""

    field: str
    status: str
    suggestion: str | None
    confidence: float
    reason: str


# ============================================================ 正则判据

# 1) batch_no：批号，如 LOT-20260315-01 / BN202603-02 / B202603A / 20260315-01
_BATCH_VALID_RE = re.compile(
    r"^(?:(?:LOT|BN|BATCH|B)[-_]?\d{4,8}(?:[-_][A-Z0-9]{1,6})?|\d{6,8}-[A-Z0-9]{2,6})$"
)
_BATCH_LOOSE_RE = re.compile(
    r"^(?:(?:lot|bn|batch|b)[\s\-_]*\d{4,8}(?:[\s\-_]*[a-z0-9]{1,6})?|\d{6,8}[\s\-_]+[a-z0-9]{2,6})$",
    re.IGNORECASE,
)

# 2) dosage：给药剂量，如 50mg / 2.5mL / 100mg/day / 500IU / 2片
_UNIT_CANON: dict[str, str] = {
    "mg": "mg",
    "g": "g",
    "ug": "μg",
    "μg": "μg",
    "mcg": "mcg",
    "ml": "mL",
    "l": "L",
    "iu": "IU",
    "片": "片",
    "粒": "粒",
    "支": "支",
}
_FREQ_CANON: dict[str, str] = {
    "d": "d",
    "day": "day",
    "kg": "kg",
    "h": "h",
    "hr": "hr",
    "次": "次",
}
_DOSAGE_VALID_RE = re.compile(
    r"^(?:[1-9]\d*(?:\.\d{1,4})?|0\.\d*[1-9]\d*)(?:mg|g|μg|ug|mcg|mL|L|IU|片|粒|支)(?:/(?:day|d|kg|h|hr|次))?$"
)
_DOSAGE_LOOSE_RE = re.compile(
    r"^\s*([+-]?\d+(?:\.\d+)?)\s*(mg|g|ug|μg|mcg|ml|l|iu|片|粒|支)(?:\s*/\s*(day|d|kg|h|hr|次))?\s*$",
    re.IGNORECASE,
)

# 3) sop_version：SOP/WI/QMS 版本号，如 SOP-QA-012-v2.1 / WI-QC-03-R04
_SOP_VALID_RE = re.compile(
    r"^(?:SOP|WI|QMS)-[A-Z]{2,6}-\d{2,4}-(?:v\d+\.\d+(?:\.\d+)?|R\d{1,3})$"
)
_SOP_LOOSE_RE = re.compile(
    r"^(SOP|WI|QMS)[\s\-_]+([A-Za-z]{2,6})[\s\-_]+(\d{2,4})[\s\-_]+(v\d+\.\d+(?:\.\d+)?|r\d{1,3})$",
    re.IGNORECASE,
)

# 4) subject_id：受试者编号，如 SUBJ-001 / PT-2026-0045 / S01-003 / CN01-0012
_SUBJ_VALID_RE = re.compile(
    r"^(?:SUBJ|PT|PAT|CN\d{2}|S\d{2})-\d{3,6}(?:-\d{2,4})?$"
)
_SUBJ_LOOSE_RE = re.compile(
    r"^(SUBJ|PT|PAT|CN\d{2}|S\d{2})[\s\-_]+(\d{3,6})(?:[\s\-_]+(\d{2,4}))?$",
    re.IGNORECASE,
)


def is_regulated_field(field: str) -> bool:
    return field in REGULATED_FIELD_SET


def matches_regulated_pattern(value: str, field: str) -> tuple[bool, bool]:
    """供画像引擎使用：返回 (严格命中, 宽松/脏形态命中)。"""
    if not isinstance(value, str):
        return False, False
    s = value.strip()
    if not s:
        return False, False
    cleaned, _ = strip_noise(s)
    if field == "batch_no":
        strict = bool(_BATCH_VALID_RE.match(s))
        loose = strict or bool(_BATCH_LOOSE_RE.match(cleaned.strip()))
        return strict, loose
    if field == "dosage":
        strict = bool(_DOSAGE_VALID_RE.match(s))
        m = _DOSAGE_LOOSE_RE.match(cleaned)
        loose = strict or (m is not None and float(m.group(1)) > 0)
        return strict, loose
    if field == "sop_version":
        strict = bool(_SOP_VALID_RE.match(s))
        loose = strict or bool(_SOP_LOOSE_RE.match(cleaned.strip()))
        return strict, loose
    if field == "subject_id":
        strict = bool(_SUBJ_VALID_RE.match(s))
        loose = strict or bool(_SUBJ_LOOSE_RE.match(cleaned.strip()))
        return strict, loose
    return False, False


def _canon_batch_no(s: str) -> str | None:
    cleaned, _ = strip_noise(s.strip())
    cleaned = cleaned.strip().upper()
    m = re.match(r"^(LOT|BN|BATCH|B)[\s\-_]*(\d{4,8})(?:[\s\-_]+([A-Z0-9]{1,6}))?$", cleaned)
    if m:
        prefix, mid, tail = m.groups()
        base = f"{prefix}-{mid}" if prefix in ("LOT", "BATCH") else f"{prefix}{mid}"
        if prefix in ("LOT", "BATCH", "BN") and "-" in cleaned:
            base = f"{prefix}-{mid}"
        return f"{base}-{tail}" if tail else base
    m2 = re.match(r"^(\d{6,8})[\s\-_]+([A-Z0-9]{2,6})$", cleaned)
    if m2:
        return f"{m2.group(1)}-{m2.group(2)}"
    return None


def _canon_dosage(s: str) -> str | None:
    cleaned, _ = strip_noise(s.strip())
    m = _DOSAGE_LOOSE_RE.match(cleaned)
    if not m:
        return None
    num_str, unit_raw, freq_raw = m.groups()
    try:
        num = float(num_str)
    except ValueError:
        return None
    if num <= 0:
        return None
    # 去掉多余尾零但保留有效小数
    num_clean = f"{num:.4f}".rstrip("0").rstrip(".") if "." in num_str else str(int(num))
    unit = _UNIT_CANON[unit_raw.lower()]
    if freq_raw:
        freq = _FREQ_CANON[freq_raw.lower()]
        return f"{num_clean}{unit}/{freq}"
    return f"{num_clean}{unit}"


def _canon_sop_version(s: str) -> str | None:
    cleaned, _ = strip_noise(s.strip())
    m = _SOP_LOOSE_RE.match(cleaned.strip())
    if not m:
        return None
    kind, dept, code, ver = m.groups()
    ver_norm = ver.lower() if ver.lower().startswith("v") else ver.upper()
    return f"{kind.upper()}-{dept.upper()}-{code}-{ver_norm}"


def _canon_subject_id(s: str) -> str | None:
    cleaned, _ = strip_noise(s.strip())
    m = _SUBJ_LOOSE_RE.match(cleaned.strip())
    if not m:
        return None
    prefix, num1, num2 = m.groups()
    base = f"{prefix.upper()}-{num1}"
    return f"{base}-{num2}" if num2 else base


def validate_regulated(value: str, field: str) -> RegulatedResult:
    """校验严监管字段值。绝不自动改值，只给 valid / suggest / invalid 判定与建议。"""
    if field not in REGULATED_FIELD_SET:
        raise ValueError(f"未知严监管字段：{field!r}")
    if not isinstance(value, str) or not value.strip():
        return RegulatedResult(
            field=field,
            status="invalid",
            suggestion=None,
            confidence=0.1,
            reason=f"严监管字段 {field} 为空或非字符串",
        )

    if field == "batch_no":
        if _BATCH_VALID_RE.match(value):
            return RegulatedResult(field, "valid", None, 0.95, "符合批号规范")
        cand = _canon_batch_no(value)
        if cand and _BATCH_VALID_RE.match(cand):
            return RegulatedResult(field, "suggest", cand, 0.85, "批号存在大小写/空白/分隔符偏差（严监管禁止自动修改）")
        return RegulatedResult(field, "invalid", None, 0.1, "批号格式不合规，阻断人工核验")

    if field == "dosage":
        if _DOSAGE_VALID_RE.match(value):
            return RegulatedResult(field, "valid", None, 0.95, "符合给药剂量规范")
        cand = _canon_dosage(value)
        if cand and _DOSAGE_VALID_RE.match(cand):
            return RegulatedResult(field, "suggest", cand, 0.85, "剂量存在空白/单位大小写偏差（严监管禁止自动修改）")
        return RegulatedResult(field, "invalid", None, 0.1, "剂量数值非法或缺少合法药学单位，阻断人工核验")

    if field == "sop_version":
        if _SOP_VALID_RE.match(value):
            return RegulatedResult(field, "valid", None, 0.95, "符合 SOP 版本号规范")
        cand = _canon_sop_version(value)
        if cand and _SOP_VALID_RE.match(cand):
            return RegulatedResult(field, "suggest", cand, 0.85, "SOP 版本号格式不统一（严监管禁止自动修改）")
        return RegulatedResult(field, "invalid", None, 0.1, "SOP 版本号格式不合规或缺失正式版本，阻断人工核验")

    # subject_id
    if _SUBJ_VALID_RE.match(value):
        return RegulatedResult(field, "valid", None, 0.95, "符合受试者编号规范")
    cand = _canon_subject_id(value)
    if cand and _SUBJ_VALID_RE.match(cand):
        return RegulatedResult(field, "suggest", cand, 0.85, "受试者编号大小写/分隔符不统一（严监管禁止自动修改）")
    return RegulatedResult(field, "invalid", None, 0.1, "受试者编号格式不合规，阻断人工核验")
