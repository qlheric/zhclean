"""DataQualityReceipt v1.0 标准审计回执构造器。

F: 导出标准化、可机读、含输入/输出字节级 SHA-256 与三色计数的 DataQualityReceipt v1.0 JSON
R: governance/engine.py、cli.py、mcp_server.py、governance/reporter.py
A: build_receipt(gov_result, ...) -> dict
S: schema_version 固定为 "1.0"；receipt_type 固定为 "DataQualityReceipt"
"""

from __future__ import annotations

import datetime
from typing import Any

from .. import __version__

RECEIPT_SCHEMA_VERSION = "1.0"
RECEIPT_TYPE = "DataQualityReceipt"


def build_receipt(
    gov_result: dict[str, Any],
    *,
    dry_run: bool = True,
    input_path: str | None = None,
    output_path: str | None = None,
    output_sha256: str | None = None,
    backup_path: str | None = None,
    backup_checksum: str | None = None,
    generated_at: str | None = None,
) -> dict[str, Any]:
    """构造标准 DataQualityReceipt v1.0 JSON 字典。"""
    ts = generated_at or datetime.datetime.now(datetime.timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")
    in_path = input_path or gov_result.get("source") or "<unknown>"
    in_fmt = gov_result.get("format", "csv")
    rows_count = len(gov_result.get("original_rows", gov_result.get("cleaned_rows", [])))
    cols_count = len(gov_result.get("header", []))

    out_sha = None if dry_run else (output_sha256 or gov_result.get("cleaned_sha256"))

    # 回滚验真命令（可直接复制执行）
    if backup_path and output_path:
        rollback_cmds = [
            f"zhclean rollback --cleaned {output_path} --backup {backup_path} --out restored.{ 'csv' if in_fmt != 'jsonl' else 'jsonl' }",
        ]
    else:
        ext = "jsonl" if in_fmt == "jsonl" else "csv"
        demo_in = "sample.csv" if in_fmt == "demo" else in_path
        rollback_cmds = [
            f"zhclean table --input {demo_in} --preset {gov_result['policy']['preset']} --auto-profile --apply --out cleaned.{ext}",
            f"zhclean rollback --cleaned cleaned.{ext} --backup cleaned.{ext}.backup.json --out restored.{ext}",
        ]

    profile_summary: list[dict[str, Any]] = []
    if "profile" in gov_result and isinstance(gov_result["profile"], dict):
        for col in gov_result["profile"].get("columns", []):
            ev = col.get("evidence", {})
            profile_summary.append({
                "column": col["column"],
                "inferred_type": col["inferred_type"],
                "category": col["category"],
                "confidence": col["confidence"],
                "null_rate": ev.get("null_rate", 0.0),
                "unique_rate": ev.get("unique_rate", 0.0),
                "length_entropy": ev.get("length_entropy", 0.0),
                "regex_hit_rate": ev.get("regex_hit_rate", 0.0),
            })

    cc = gov_result.get("crosscheck", {})
    return {
        "schema_version": RECEIPT_SCHEMA_VERSION,
        "receipt_type": RECEIPT_TYPE,
        "tool": {
            "name": "zhclean",
            "version": __version__,
        },
        "generated_at": ts,
        "policy": dict(gov_result["policy"]),
        "input": {
            "path": in_path,
            "format": in_fmt,
            "sha256": gov_result["input_sha256"],
            "rows": rows_count,
            "columns": cols_count,
        },
        "output": {
            "path": None if dry_run else output_path,
            "sha256": out_sha,
            "dry_run": dry_run,
            "backup_path": None if dry_run else backup_path,
            "backup_checksum": None if dry_run else backup_checksum,
        },
        "counts": dict(gov_result["counts"]),
        "verdict": gov_result["verdict"],
        "profile_summary": profile_summary,
        "cross_column_findings": list(cc.get("findings", [])),
        "rollback_commands": rollback_cmds,
    }
