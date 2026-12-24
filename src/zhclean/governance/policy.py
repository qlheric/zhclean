"""三层规则架构：YAML 配置驱动 + Layer 1 strict_compliance 硬下限守卫。

F: 加载内置预设（general / pharma_gxp / finance）与用户 YAML 覆写，执行不可绕过的 Layer 1 合规守卫
R: presets/*.yaml、governance/regulated.py
A: load_policy(preset=..., config_path=..., config_yaml=...) -> GovernancePolicy
S: Layer 1 硬约束固化在代码中不可被配置覆写：
   - strict_compliance=true 时，全局或任意单字段 auto_fix_threshold 严禁低于 0.95
   - 严监管核心字段（batch_no/dosage/sop_version/subject_id）及严格模式受保护字段严禁设为 auto_fix
   - 禁止继承严格预设后将 strict_compliance 降级为 false
   任意违规一律抛 PolicyViolationError（CLI 映射为退出码 2，绝不静默降级）
"""

from __future__ import annotations

import copy
import hashlib
import importlib.resources as pkg_resources
import json
import math
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

from .regulated import REGULATED_FIELD_SET

# ============================================================ Layer 1 固化硬下限（不可覆写）

STRICT_MIN_THRESHOLD: float = 0.95
CORE_REGULATED_FIELDS: frozenset[str] = REGULATED_FIELD_SET
BUILTIN_PRESETS: tuple[str, ...] = ("general", "pharma_gxp", "finance")
ALLOWED_ACTIONS: frozenset[str] = frozenset({"auto_fix", "flag_only", "block"})


class PolicyViolationError(ValueError):
    """三层策略守卫拦截异常：CLI 层捕获后必须以退出码 2 终止，绝不落盘。"""


@dataclass(frozen=True)
class FieldPolicy:
    action: str = "auto_fix"  # "auto_fix" | "flag_only" | "block"
    auto_fix_threshold: float | None = None
    required: bool = False
    pattern: str | None = None


@dataclass(frozen=True)
class GovernancePolicy:
    name: str
    description: str
    strict_compliance: bool
    auto_fix_threshold: float
    protected_fields: frozenset[str]
    fields: dict[str, FieldPolicy] = field(default_factory=dict)
    cross_column_rules: dict[str, list[dict[str, Any]]] = field(default_factory=dict)
    enable_heuristic_crosscheck: bool = True
    config_sha256: str = ""
    extends: str | None = None

    def threshold_for(self, field_type: str) -> float:
        fp = self.fields.get(field_type)
        if fp is not None and fp.auto_fix_threshold is not None:
            return fp.auto_fix_threshold
        return self.auto_fix_threshold

    def action_for(self, field_type: str) -> str:
        if field_type in CORE_REGULATED_FIELDS:
            return "flag_only"
        if self.strict_compliance and field_type in self.protected_fields:
            return "flag_only"
        fp = self.fields.get(field_type)
        return fp.action if fp is not None else "auto_fix"

    def is_required(self, field_type: str) -> bool:
        fp = self.fields.get(field_type)
        return bool(fp and fp.required)

    def to_summary_dict(self) -> dict[str, Any]:
        return {
            "preset": self.name,
            "extends": self.extends,
            "strict_compliance": self.strict_compliance,
            "auto_fix_threshold": self.auto_fix_threshold,
            "protected_fields": sorted(self.protected_fields),
            "config_sha256": self.config_sha256,
        }


def _read_preset_dict(preset: str) -> dict[str, Any]:
    if preset not in BUILTIN_PRESETS:
        raise PolicyViolationError(
            f"未知预设：{preset!r}（内置预设仅支持：{', '.join(BUILTIN_PRESETS)}）"
        )
    text = pkg_resources.files("zhclean.presets").joinpath(f"{preset}.yaml").read_text(encoding="utf-8")
    data = yaml.safe_load(text)
    if not isinstance(data, dict):
        raise PolicyViolationError(f"内置预设 {preset} YAML 结构损坏")
    return data


def _parse_yaml_text(yaml_text: str, label: str) -> dict[str, Any]:
    try:
        data = yaml.safe_load(yaml_text)
    except yaml.YAMLError as e:
        raise PolicyViolationError(f"YAML 配置解析失败（{label}）：{e}") from None
    if data is None:
        return {}
    if not isinstance(data, dict):
        raise PolicyViolationError(f"YAML 配置顶层必须是映射对象（{label}），收到 {type(data).__name__}")
    return data


def _check_threshold_num(val: Any, ctx: str) -> float:
    if isinstance(val, bool) or not isinstance(val, (int, float)):
        raise PolicyViolationError(f"{ctx} 必须是数字，收到 {val!r}")
    f = float(val)
    if math.isnan(f) or not (0.0 <= f <= 1.0):
        raise PolicyViolationError(f"{ctx} 必须在 [0.0, 1.0] 范围内，收到 {val!r}")
    return f


def _merge_policy_dicts(base: dict[str, Any], override: dict[str, Any]) -> dict[str, Any]:
    merged = copy.deepcopy(base)
    for k, v in override.items():
        if k == "fields" and isinstance(v, dict):
            dst_fields = merged.setdefault("fields", {})
            for fname, fcfg in v.items():
                if not isinstance(fcfg, dict):
                    raise PolicyViolationError(f"fields.{fname} 必须是映射对象")
                cur = copy.deepcopy(dst_fields.get(fname, {}))
                cur.update(fcfg)
                dst_fields[fname] = cur
        elif k == "cross_column_rules" and isinstance(v, dict):
            dst_cc = merged.setdefault("cross_column_rules", {"date_order": [], "primary_key_consistency": []})
            for rtype, rlist in v.items():
                if not isinstance(rlist, list):
                    raise PolicyViolationError(f"cross_column_rules.{rtype} 必须是列表")
                dst_cc[rtype] = list(dst_cc.get(rtype, [])) + list(rlist)
        elif k == "protected_fields" and isinstance(v, list):
            # 严监管守卫：用户配置只能追加受保护字段，不能从预设中移除既有保护字段
            existing = list(merged.get("protected_fields", []))
            for item in v:
                if item not in existing:
                    existing.append(item)
            merged["protected_fields"] = existing
        else:
            merged[k] = copy.deepcopy(v)
    return merged


def _enforce_layer1_guard(raw: dict[str, Any], base_was_strict: bool) -> GovernancePolicy:
    """Layer 1 固化硬下限守卫：违反直接抛 PolicyViolationError（exit 2）。"""
    strict = raw.get("strict_compliance", False)
    if not isinstance(strict, bool):
        raise PolicyViolationError(f"strict_compliance 必须是布尔值，收到 {strict!r}")

    if base_was_strict and not strict:
        raise PolicyViolationError(
            "违反 Layer 1 守卫：继承严格合规预设时禁止将 strict_compliance 降级为 false"
        )

    threshold = _check_threshold_num(raw.get("auto_fix_threshold", 0.90), "auto_fix_threshold")
    if strict and threshold < STRICT_MIN_THRESHOLD:
        raise PolicyViolationError(
            f"违反 Layer 1 strict_compliance 硬下限守卫：auto_fix_threshold={threshold} 低于硬下限 {STRICT_MIN_THRESHOLD}"
        )

    protected = frozenset(str(x) for x in raw.get("protected_fields", [])) | CORE_REGULATED_FIELDS

    raw_fields = raw.get("fields", {}) or {}
    if not isinstance(raw_fields, dict):
        raise PolicyViolationError("fields 必须是映射对象")

    parsed_fields: dict[str, FieldPolicy] = {}
    for fname, fcfg in raw_fields.items():
        if not isinstance(fcfg, dict):
            raise PolicyViolationError(f"fields.{fname} 必须是映射对象")
        action = str(fcfg.get("action", "flag_only" if fname in protected else "auto_fix"))
        if action not in ALLOWED_ACTIONS:
            raise PolicyViolationError(
                f"fields.{fname}.action 非法：{action!r}（仅支持 {sorted(ALLOWED_ACTIONS)}）"
            )

        # Layer 1 硬守卫：严监管核心字段永不允许 auto_fix
        if fname in CORE_REGULATED_FIELDS and action != "flag_only":
            raise PolicyViolationError(
                f"违反 Layer 1 严监管字段守卫：字段 {fname!r} 强制 flag_only，严禁配置为 {action!r}"
            )
        # strict_compliance 模式下，所有受保护字段同样严禁设为 auto_fix
        if strict and fname in protected and action == "auto_fix":
            raise PolicyViolationError(
                f"违反 Layer 1 strict_compliance 受保护字段守卫：字段 {fname!r} 强制 flag_only，严禁自动篡改"
            )

        f_thresh: float | None = None
        if "auto_fix_threshold" in fcfg and fcfg["auto_fix_threshold"] is not None:
            f_thresh = _check_threshold_num(
                fcfg["auto_fix_threshold"], f"fields.{fname}.auto_fix_threshold"
            )
            if strict and f_thresh < STRICT_MIN_THRESHOLD:
                raise PolicyViolationError(
                    f"违反 Layer 1 strict_compliance 硬下限守卫：fields.{fname}.auto_fix_threshold={f_thresh} 低于 {STRICT_MIN_THRESHOLD}"
                )

        parsed_fields[fname] = FieldPolicy(
            action=action,
            auto_fix_threshold=f_thresh,
            required=bool(fcfg.get("required", False)),
            pattern=str(fcfg["pattern"]) if fcfg.get("pattern") else None,
        )

    cc_raw = raw.get("cross_column_rules") or {}
    if not isinstance(cc_raw, dict):
        raise PolicyViolationError("cross_column_rules 必须是映射对象")
    cross_column_rules = {
        "date_order": list(cc_raw.get("date_order") or []),
        "primary_key_consistency": list(cc_raw.get("primary_key_consistency") or []),
    }

    canonical_obj = {
        "name": str(raw.get("name", "custom")),
        "strict_compliance": strict,
        "auto_fix_threshold": threshold,
        "protected_fields": sorted(protected),
        "fields": {
            k: {
                "action": v.action,
                "auto_fix_threshold": v.auto_fix_threshold,
                "required": v.required,
                "pattern": v.pattern,
            }
            for k, v in sorted(parsed_fields.items())
        },
        "cross_column_rules": cross_column_rules,
        "enable_heuristic_crosscheck": bool(raw.get("enable_heuristic_crosscheck", True)),
    }
    config_sha256 = hashlib.sha256(
        json.dumps(canonical_obj, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()

    return GovernancePolicy(
        name=str(raw.get("name", "custom")),
        description=str(raw.get("description", "")),
        strict_compliance=strict,
        auto_fix_threshold=threshold,
        protected_fields=protected,
        fields=parsed_fields,
        cross_column_rules=cross_column_rules,
        enable_heuristic_crosscheck=bool(raw.get("enable_heuristic_crosscheck", True)),
        config_sha256=config_sha256,
        extends=str(raw["extends"]) if raw.get("extends") else None,
    )


def load_policy(
    *,
    preset: str | None = None,
    config_path: str | Path | None = None,
    config_yaml: str | None = None,
) -> GovernancePolicy:
    """加载三层规则并强制过 Layer 1 守卫。"""
    if config_path is not None and config_yaml is not None:
        raise PolicyViolationError("config_path 与 config_yaml 不能同时传入")

    user_raw: dict[str, Any] | None = None
    if config_path is not None:
        p = Path(config_path)
        if not p.is_file():
            raise FileNotFoundError(f"配置文件不存在：{config_path}")
        user_raw = _parse_yaml_text(p.read_text(encoding="utf-8-sig"), str(p))
    elif config_yaml is not None:
        user_raw = _parse_yaml_text(config_yaml, "<inline-yaml>")

    if user_raw is None:
        base_name = preset or "general"
        base_raw = _read_preset_dict(base_name)
        return _enforce_layer1_guard(base_raw, base_was_strict=bool(base_raw.get("strict_compliance", False)))

    # 合并：YAML 的 extends 优先，其次 CLI --preset，均无则以 general 为默认基座（若用户未声明 strict_compliance）
    base_name = user_raw.get("extends") or preset
    if base_name is not None:
        base_raw = _read_preset_dict(str(base_name))
        base_strict = bool(base_raw.get("strict_compliance", False))
        merged = _merge_policy_dicts(base_raw, user_raw)
        if "name" not in user_raw:
            merged["name"] = f"{base_name}+custom"
        merged["extends"] = str(base_name)
        return _enforce_layer1_guard(merged, base_was_strict=base_strict)

    return _enforce_layer1_guard(user_raw, base_was_strict=False)
