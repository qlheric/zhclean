"""CLI 入口：子命令与参数解析，分发到各工具与 v2.0 企业级严监管治理管线。

F: CLI 入口（原有 normalize / dedupe / audit / rollback / table 全兼容；新增 profile / report / serve / mcp）
R: tools/*、governance/*、mcp_server.py（本模块不含清洗规则逻辑）
A: zhclean <子命令> --help 或 python -m zhclean.cli <子命令> --help
S: 落盘只在本层发生；退出码语义固定：0 成功 / 1 运行错 / 2 参数错或 strict_compliance 策略违规
"""

from __future__ import annotations

import argparse
import csv
import io
import json
import sys
from pathlib import Path
from typing import TextIO

from ._compat import utf8_stdio
from .governance.engine import (
    build_csv_backup,
    govern_narrow_rows,
    govern_table,
    rollback_csv_backup,
)
from .governance.io_table import (
    get_pharma_demo_table,
    load_tabular,
    render_csv_text,
    sha256_bytes,
)
from .governance.policy import BUILTIN_PRESETS, PolicyViolationError, load_policy
from .governance.profiler import profile_table
from .governance.receipt import build_receipt
from .governance.regulated import REGULATED_FIELDS
from .governance.reporter import render_html_report
from .governance.server import run_server
from .mcp_server import serve_stdio
from .tools.audit import _checksum as _jsonl_checksum
from .tools.audit import apply, audit, format_report, rollback
from .tools.dedupe import DEFAULT_THRESHOLD, dedupe, dedupe_adaptive
from .tools.normalize import normalize_with_confidence
from .tools.table import FIELDS as TABLE_FIELDS
from .tools.table import _dedupe_rows, clean_table

FIELDS = ("person", "address", "phone", "company")
ALL_TABLE_COLUMNS = TABLE_FIELDS + REGULATED_FIELDS
EXIT_OK, EXIT_RUNTIME, EXIT_USAGE = 0, 1, 2


class CliError(Exception):
    """运行错（退出码 1）：消息直接展示给用户，必须是中文。"""


class _Parser(argparse.ArgumentParser):
    """中文化的 ArgumentParser：-h/--help 说明中文；出错补中文提示，退出码保持 argparse 默认的 2。"""

    def __init__(self, *args, **kwargs):
        kwargs["add_help"] = False
        super().__init__(*args, **kwargs)
        self.add_argument("-h", "--help", action="help", help="显示帮助并退出")

    def error(self, message: str):  # noqa: D401
        self.print_usage(sys.stderr)
        self.exit(EXIT_USAGE, f"参数错误：{message}\n（加 --help 查看用法）\n")


# ---------------------------------------------------------------------------
# I/O
# ---------------------------------------------------------------------------
def _read_text(path: str, stdin: TextIO) -> str:
    if path == "-":
        buf = getattr(stdin, "buffer", None)
        return buf.read().decode("utf-8-sig") if buf is not None else stdin.read()
    p = Path(path)
    if not p.is_file():
        raise CliError(f"输入文件不存在：{path}")
    return p.read_text(encoding="utf-8-sig")


def _read_bytes(path: str, stdin: TextIO) -> bytes:
    if path == "-":
        buf = getattr(stdin, "buffer", None)
        return buf.read() if buf is not None else stdin.read().encode("utf-8")
    p = Path(path)
    if not p.is_file():
        raise CliError(f"输入文件不存在：{path}")
    return p.read_bytes()


def _read_jsonl(path: str, stdin: TextIO, need_field: bool = True) -> list[dict]:
    """读 jsonl；每行须是 JSON 对象且含 value（need_field 时还须含 field）。错误带行号。"""
    rows: list[dict] = []
    for no, line in enumerate(_read_text(path, stdin).splitlines(), 1):
        if not line.strip():
            continue
        try:
            row = json.loads(line)
        except json.JSONDecodeError as e:
            raise CliError(f"{path} 第 {no} 行不是合法 JSON：{e.msg}（列 {e.colno}）") from None
        if not isinstance(row, dict):
            raise CliError(f"{path} 第 {no} 行须是 JSON 对象，收到 {type(row).__name__}")
        missing = [k for k in (("field", "value") if need_field else ("value",)) if k not in row]
        if missing:
            raise CliError(f"{path} 第 {no} 行缺字段：{', '.join(missing)}")
        rows.append(row)
    return rows


def _dump_jsonl(rows: list[dict], fp: TextIO) -> None:
    for r in rows:
        fp.write(json.dumps(r, ensure_ascii=False) + "\n")


def _write_jsonl(rows: list[dict], out: str | None, stdout: TextIO) -> bytes:
    """有 out 写文件（utf-8 + LF），否则写 stdout；返回写出的 UTF-8 字节串。"""
    buf = io.StringIO()
    _dump_jsonl(rows, buf)
    text = buf.getvalue()
    if out is None:
        stdout.write(text)
    else:
        with open(out, "w", encoding="utf-8", newline="") as f:
            f.write(text)
    return text.encode("utf-8")


def _write_json(obj, path: Path) -> None:
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        f.write(json.dumps(obj, ensure_ascii=False, indent=2) + "\n")


def _write_text(text: str, out: str | None, stdout: TextIO) -> bytes:
    if out is None:
        stdout.write(text)
    else:
        with open(out, "w", encoding="utf-8", newline="") as f:
            f.write(text)
    return text.encode("utf-8")


def _write_csv(header: list[str], rows: list[list[str]], out: str | None, stdout: TextIO) -> bytes:
    """CSV 写到 out（utf-8 + LF，无 BOM），无 out 时写 stdout。返回 UTF-8 字节串。"""
    text = render_csv_text(header, rows)
    return _write_text(text, out, stdout)


# ---------------------------------------------------------------------------
# 子命令（原有 5 个保持全兼容）
# ---------------------------------------------------------------------------
def _info_stream(args, stdout: TextIO, stderr: TextIO) -> TextIO:
    return stdout if getattr(args, "out", None) else stderr


def _cmd_normalize(args, stdin, stdout, stderr) -> int:
    rows = _read_jsonl(args.input, stdin, need_field=args.field is None)
    out = []
    for r in rows:
        field = args.field or r["field"]
        norm, conf = normalize_with_confidence(r["value"], field)
        out.append({**r, "normalized": norm, "confidence": conf})
    _write_jsonl(out, args.out, stdout)
    changed = sum(1 for r in out if r["normalized"] != r["value"])
    print(f"normalize：共 {len(out)} 行，规范值与原值不同 {changed} 行", file=_info_stream(args, stdout, stderr))
    return EXIT_OK


def _cmd_dedupe(args, stdin, stdout, stderr) -> int:
    rows = _read_jsonl(args.input, stdin)
    fn = dedupe if args.plain else dedupe_adaptive
    try:
        groups = fn(rows, args.threshold)
    except (TypeError, ValueError) as e:
        raise CliError(f"dedupe 失败：{e}") from None
    group_of = {id(r): g_no for g_no, g in enumerate(groups) for r in g}
    out = [{**r, "_group": group_of[id(r)]} for r in rows]
    _write_jsonl(out, args.out, stdout)
    multi = sum(1 for g in groups if len(g) > 1)
    mode = "plain" if args.plain else "adaptive"
    print(f"dedupe（{mode}，threshold={args.threshold}）：共 {len(rows)} 行 → {len(groups)} 组"
          f"（其中多行组 {multi} 个，可去掉 {len(rows) - len(groups)} 行）",
          file=_info_stream(args, stdout, stderr))
    return EXIT_OK


def _backup_path(out: Path) -> Path:
    """y.jsonl → y.backup.json；其余如 y.csv → y.csv.backup.json。"""
    return out.with_name(out.stem + ".backup.json") if out.suffix == ".jsonl" else \
        out.with_name(out.name + ".backup.json")


def _format_governance_summary(gov: dict, dry_run: bool) -> str:
    c = gov["counts"]
    pol = gov["policy"]
    lines = [
        f"企业级数据治理审计（{'dry-run 预览，未落盘' if dry_run else '已应用，可回滚'}）",
        f"预设：{pol['preset']} | strict_compliance={pol['strict_compliance']} | 自动修改阈值={pol['auto_fix_threshold']:.2f} | 裁决={gov['verdict']}",
        f"三色计数：绿 {c['green']}（自动修正 {c['auto_fixed']}） | 黄 {c['yellow']}（待审/严监管拦截） | 红 {c['red']}（阻断） | 跨列冲突 {c['cross_column_violations']}",
    ]
    for f in gov.get("crosscheck", {}).get("findings", [])[:10]:
        lines.append(f"  [跨列-{f['source']}] {f['message']}")
    return "\n".join(lines)


def _cmd_audit(args, stdin, stdout, stderr) -> int:
    gov_mode = any([
        args.preset is not None,
        args.config is not None,
        args.emit_receipt is not None,
        args.format is not None,
        (args.input != "-" and Path(args.input).suffix.lower() in (".csv", ".xlsx")),
    ])

    # ---- 既有路径（无新参数且为 JSONL）：100% 保持原行为与原输出 ----
    if not gov_mode:
        rows = _read_jsonl(args.input, stdin)
        if not args.apply:
            print(format_report(audit(rows, dry_run=True)), file=stdout)
            return EXIT_OK

        if args.out is None:
            if args.input == "-":
                raise CliError("从 stdin 读入时 --apply 必须配 --out（没有可推导的输出文件名）")
            src = Path(args.input)
            out = src.with_name(src.stem + ".cleaned.jsonl")
        else:
            out = Path(args.out)
        bak = _backup_path(out)
        if not args.force:
            for p in (out, bak):
                if p.exists():
                    raise CliError(f"拒绝覆盖已存在的文件：{p}（确认要覆盖请加 --force）")

        cleaned, backup = apply(rows)
        _write_json(backup, bak)
        _write_jsonl(cleaned, str(out), stdout)
        report = audit(rows, dry_run=False)
        print(format_report(report), file=stdout)
        print(f"已写清洗结果：{out}", file=stdout)
        print(f"已写备份（含 checksum）：{bak}", file=stdout)
        print(f"回滚：python -m zhclean.cli rollback --cleaned {out} --backup {bak}", file=stdout)
        return EXIT_OK

    # ---- v2.0 企业级治理路径 ----
    policy = load_policy(preset=args.preset, config_path=args.config)
    try:
        tabular = load_tabular(path=args.input, fmt=args.format, stdin=stdin)
    except (FileNotFoundError, ValueError, RuntimeError) as e:
        raise CliError(str(e)) from None

    out_path: Path | None = None
    bak_path: Path | None = None
    out_sha: str | None = None
    bak_checksum: str | None = None

    if tabular.is_narrow_jsonl and tabular.narrow_rows is not None:
        gov = govern_narrow_rows(
            tabular.narrow_rows,
            input_sha256=tabular.sha256,
            source_name=tabular.source_name,
            policy=policy,
        )
        if args.apply:
            if args.out is None:
                if args.input == "-":
                    raise CliError("从 stdin 读入时 --apply 必须配 --out")
                src = Path(args.input)
                out_path = src.with_name(src.stem + ".cleaned.jsonl")
            else:
                out_path = Path(args.out)
            bak_path = _backup_path(out_path)
            if not args.force:
                for p in (out_path, bak_path):
                    if p.exists():
                        raise CliError(f"拒绝覆盖已存在的文件：{p}（确认要覆盖请加 --force）")
            backup = {
                "rows": tabular.narrow_rows,
                "checksum": _jsonl_checksum(tabular.narrow_rows, gov["cleaned_rows"]),
            }
            bak_checksum = backup["checksum"]
            _write_json(backup, bak_path)
            written = _write_jsonl(gov["cleaned_rows"], str(out_path), stdout)
            out_sha = sha256_bytes(written)
    else:
        gov = govern_table(tabular, policy=policy)
        if args.apply:
            if args.out is None:
                if args.input == "-":
                    raise CliError("从 stdin 读入时 --apply 必须配 --out")
                src = Path(args.input)
                out_path = src.with_name(src.stem + ".cleaned.csv")
            else:
                out_path = Path(args.out)
            bak_path = _backup_path(out_path)
            if not args.force:
                for p in (out_path, bak_path):
                    if p.exists():
                        raise CliError(f"拒绝覆盖已存在的文件：{p}（确认要覆盖请加 --force）")
            backup = build_csv_backup(
                gov["header"], gov["original_rows"], gov["cleaned_rows"],
                original_bytes=tabular.raw_bytes,
            )
            bak_checksum = backup["checksum"]
            _write_json(backup, bak_path)
            written = _write_csv(gov["header"], gov["cleaned_rows"], str(out_path), stdout)
            out_sha = sha256_bytes(written)

    print(_format_governance_summary(gov, dry_run=not args.apply), file=stdout)
    if args.apply and out_path and bak_path:
        print(f"已写清洗结果：{out_path}", file=stdout)
        print(f"已写备份（含 SHA-256 checksum）：{bak_path}", file=stdout)
        print(f"回滚：zhclean rollback --cleaned {out_path} --backup {bak_path}", file=stdout)

    if args.emit_receipt:
        receipt = build_receipt(
            gov,
            dry_run=not args.apply,
            input_path=args.input if args.input != "-" else "<stdin>",
            output_path=str(out_path) if out_path else None,
            output_sha256=out_sha,
            backup_path=str(bak_path) if bak_path else None,
            backup_checksum=bak_checksum,
        )
        _write_json(receipt, Path(args.emit_receipt))
        print(f"已写审计回执（DataQualityReceipt v1.0）：{args.emit_receipt}", file=stdout)
    return EXIT_OK


def _cmd_rollback(args, stdin, stdout, stderr) -> int:
    try:
        backup = json.loads(_read_text(args.backup, stdin))
    except json.JSONDecodeError as e:
        raise CliError(f"备份文件不是合法 JSON：{args.backup}（{e.msg}）") from None

    # CSV 表级备份回滚（含 SHA-256 双向绑定校验）
    if isinstance(backup, dict) and backup.get("format") == "csv":
        cleaned_bytes = _read_bytes(args.cleaned, stdin)
        try:
            restored_bytes = rollback_csv_backup(cleaned_bytes, backup)
        except ValueError as e:
            raise CliError(f"回滚被拒：{e}") from None
        if args.out is None:
            stdout.write(restored_bytes.decode("utf-8-sig"))
        else:
            Path(args.out).write_bytes(restored_bytes)
        print(
            f"rollback：已恢复 CSV {len(backup['rows'])} 行（SHA-256 checksum 校验通过）",
            file=_info_stream(args, stdout, stderr),
        )
        return EXIT_OK

    # 既有 JSONL 回滚路径（100% 保持原行为）
    cleaned = _read_jsonl(args.cleaned, stdin)
    try:
        restored = rollback(cleaned, backup)
    except ValueError as e:
        raise CliError(f"回滚被拒：{e}") from None
    _write_jsonl(restored, args.out, stdout)
    print(f"rollback：已恢复 {len(restored)} 行（checksum 校验通过）", file=_info_stream(args, stdout, stderr))
    return EXIT_OK


def _cmd_table(args, stdin, stdout, stderr) -> int:
    """整表清洗：默认保持既有 CSV 行为；带 v2.0 治理参数时启用画像 + 三层策略 + SHA-256 备份/回执。"""
    gov_mode = any([
        args.preset is not None,
        args.config is not None,
        args.auto_profile,
        args.emit_receipt is not None,
        args.apply,
        args.format is not None,
        (args.input != "-" and Path(args.input).suffix.lower() in (".xlsx", ".jsonl")),
    ])

    if not gov_mode:
        text = _read_text(args.input, stdin)
        try:
            result = clean_table(io.StringIO(text), columns=args.columns, dedupe=args.dedupe)
        except ValueError as e:
            raise CliError(f"整表清洗失败：{e}") from None
        _write_csv(result["header"], result["rows"], args.out, stdout)
        rep = result["report"]
        dd = f"，去重后去掉 {rep['dedupe']['removed']} 行" if rep["dedupe"]["applied"] else ""
        print(f"table：共 {rep['rows_in']} 行 × {rep['cols']} 列，改了 {result['changed_cells']} 格"
              f"，输出 {result['rows_out']} 行{dd}", file=_info_stream(args, stdout, stderr))
        return EXIT_OK

    policy = load_policy(preset=args.preset, config_path=args.config)
    try:
        tabular = load_tabular(path=args.input, fmt=args.format, stdin=stdin)
        gov = govern_table(tabular, policy=policy, columns=args.columns)
    except (FileNotFoundError, ValueError, RuntimeError) as e:
        raise CliError(f"整表治理失败：{e}") from None

    cleaned_rows = gov["cleaned_rows"]
    dd_removed = 0
    if args.dedupe:
        base_map = {c: t for c, t in gov["column_mapping"].items() if t in TABLE_FIELDS}
        if base_map:
            cleaned_rows, dd_info = _dedupe_rows(cleaned_rows, gov["header"], base_map)
            dd_removed = dd_info["removed"]

    out_path: str | None = args.out
    bak_path: Path | None = None
    bak_checksum: str | None = None
    if args.apply:
        if out_path is None:
            if args.input == "-":
                raise CliError("从 stdin 读入时 --apply 必须配 --out")
            src = Path(args.input)
            out_path = str(src.with_name(src.stem + ".cleaned.csv"))
        p_out = Path(out_path)
        bak_path = _backup_path(p_out)
        if not args.force:
            for p in (p_out, bak_path):
                if p.exists():
                    raise CliError(f"拒绝覆盖已存在的文件：{p}（确认要覆盖请加 --force）")
        backup = build_csv_backup(
            gov["header"], gov["original_rows"], cleaned_rows,
            original_bytes=tabular.raw_bytes,
        )
        bak_checksum = backup["checksum"]
        _write_json(backup, bak_path)

    written = _write_csv(gov["header"], cleaned_rows, out_path, stdout)
    out_sha = sha256_bytes(written)

    if args.emit_receipt:
        receipt = build_receipt(
            gov,
            dry_run=not args.apply and out_path is None,
            input_path=args.input if args.input != "-" else "<stdin>",
            output_path=out_path,
            output_sha256=out_sha if (args.apply or out_path is not None) else None,
            backup_path=str(bak_path) if bak_path else None,
            backup_checksum=bak_checksum,
        )
        _write_json(receipt, Path(args.emit_receipt))

    c = gov["counts"]
    dd_txt = f"，去重去掉 {dd_removed} 行" if args.dedupe else ""
    info = stdout if out_path else stderr
    print(
        f"table（预设={gov['policy']['preset']}，裁决={gov['verdict']}）："
        f"共 {len(gov['original_rows'])} 行 × {len(gov['header'])} 列，"
        f"绿 {c['green']}（自动改 {c['auto_fixed']}）/ 黄 {c['yellow']} / 红 {c['red']} / 跨列冲突 {c['cross_column_violations']}，"
        f"输出 {len(cleaned_rows)} 行{dd_txt}",
        file=info,
    )
    if bak_path:
        print(f"已写备份（含 SHA-256 checksum）：{bak_path}", file=info)
    if args.emit_receipt:
        print(f"已写审计回执（DataQualityReceipt v1.0）：{args.emit_receipt}", file=info)
    return EXIT_OK


# ---------------------------------------------------------------------------
# v2.0 新增子命令：profile / report / serve / mcp
# ---------------------------------------------------------------------------
def _cmd_profile(args, stdin, stdout, stderr) -> int:
    try:
        tabular = load_tabular(path=args.input, fmt=args.format, stdin=stdin)
    except (FileNotFoundError, ValueError, RuntimeError) as e:
        raise CliError(str(e)) from None

    prof = profile_table(tabular)
    text = json.dumps(prof, ensure_ascii=False, indent=2) + "\n"
    _write_text(text, args.out, stdout)
    s = prof["summary"]
    print(
        f"profile：共 {prof['rows']} 行 × {prof['columns_count']} 列，"
        f"识别基础字段 {len(s['base_columns'])} 列、严监管字段 {len(s['regulated_columns'])} 列、"
        f"未知 {len(s['unknown_columns'])} 列",
        file=_info_stream(args, stdout, stderr),
    )
    return EXIT_OK


def _cmd_report(args, stdin, stdout, stderr) -> int:
    use_demo = args.demo or args.input is None
    default_preset = "pharma_gxp" if use_demo else "general"
    preset = args.preset or (None if args.config else default_preset)
    policy = load_policy(preset=preset, config_path=args.config)

    if use_demo:
        tabular = get_pharma_demo_table()
    else:
        try:
            tabular = load_tabular(path=args.input, fmt=args.format, stdin=stdin)
        except (FileNotFoundError, ValueError, RuntimeError) as e:
            raise CliError(str(e)) from None

    gov = govern_table(tabular, policy=policy)
    receipt = build_receipt(gov, dry_run=True, input_path=tabular.source_name)
    html_text = render_html_report(gov, receipt)
    _write_text(html_text, args.out, stdout)

    if args.emit_receipt:
        _write_json(receipt, Path(args.emit_receipt))

    info = _info_stream(args, stdout, stderr)
    c = gov["counts"]
    print(
        f"report（HTML 零外链，预设={gov['policy']['preset']}，裁决={gov['verdict']}）："
        f"{tabular.source_name}（{len(tabular.rows)} 行 × {len(tabular.header)} 列），"
        f"绿 {c['green']} / 黄 {c['yellow']} / 红 {c['red']} / 跨列冲突 {c['cross_column_violations']}",
        file=info,
    )
    if args.out:
        print(f"已生成离线交互审计报告：{args.out}", file=info)
    if args.emit_receipt:
        print(f"已写审计回执（DataQualityReceipt v1.0）：{args.emit_receipt}", file=info)
    return EXIT_OK


def _cmd_serve(args, stdin, stdout, stderr) -> int:
    run_server(host=args.host, port=args.port)
    return EXIT_OK


def _cmd_mcp(args, stdin, stdout, stderr) -> int:
    return serve_stdio()


# ---------------------------------------------------------------------------
# 参数解析
# ---------------------------------------------------------------------------
def _columns_arg(s: str) -> dict[str, str]:
    """解析 `列名=字段,列名=字段` → {列名: 字段}。"""
    out: dict[str, str] = {}
    for part in s.split(","):
        part = part.strip()
        if not part:
            continue
        col, eq, field = part.partition("=")
        col, field = col.strip(), field.strip()
        if not eq or not col or not field:
            raise argparse.ArgumentTypeError(f"列映射须写成 列名=字段，收到 {part!r}")
        if field not in ALL_TABLE_COLUMNS:
            raise argparse.ArgumentTypeError(f"字段须是合法类型之一 {ALL_TABLE_COLUMNS}，收到 {field!r}")
        if col in out:
            raise argparse.ArgumentTypeError(f"列名重复：{col}")
        out[col] = field
    if not out:
        raise argparse.ArgumentTypeError("列映射不能为空")
    return out


def _threshold_arg(s: str) -> float:
    try:
        v = float(s)
    except ValueError:
        raise argparse.ArgumentTypeError(f"阈值须是数字，收到 {s!r}") from None
    if not 0.0 <= v <= 1.0:
        raise argparse.ArgumentTypeError(f"阈值须在 [0,1]，收到 {s}（注意不是 0~100）")
    return v


def build_parser() -> argparse.ArgumentParser:
    p = _Parser(
        prog="zhclean",
        description="中文脏数据净化器（v2.0 企业级严监管数据治理）：规范化 / 去重 / 审计 / 整表 / 回滚 / 画像 / 离线报告 / MCP",
        epilog="退出码：0 成功；1 运行错（文件/数据/校验问题）；2 参数错或 strict_compliance 策略违规",
    )
    sub = p.add_subparsers(dest="command", metavar="<子命令>", parser_class=_Parser)
    inp = dict(default="-", help="输入 jsonl（每行 id/field/value；缺省或 - 读 stdin）")

    # 1. normalize
    n = sub.add_parser("normalize", help="字段级规范化：输出行加 normalized 与 confidence")
    n.add_argument("--input", **inp)
    n.add_argument("--field", choices=FIELDS, help="强制按此字段类型清洗（缺省用每行自带的 field）")
    n.add_argument("--out", help="输出 jsonl（缺省写 stdout）")
    n.set_defaults(func=_cmd_normalize)

    # 2. dedupe
    d = sub.add_parser("dedupe", help="两级去重（默认 adaptive）：输出行加 _group 组序号")
    d.add_argument("--input", **inp)
    mode = d.add_mutually_exclusive_group()
    mode.add_argument("--adaptive", action="store_true", help="按字段自适应配置（默认）")
    mode.add_argument("--plain", action="store_true", help="退回全局 fuzz.ratio + 单一阈值")
    d.add_argument("--threshold", type=_threshold_arg, default=DEFAULT_THRESHOLD,
                   help=f"相似度阈值 [0,1]（缺省 {DEFAULT_THRESHOLD}；adaptive 下只作用于未单独配置的字段）")
    d.add_argument("--out", help="输出 jsonl（缺省写 stdout）")
    d.set_defaults(func=_cmd_dedupe)

    # 3. audit
    a = sub.add_parser("audit", help="清洗报告与严监管审计（默认 dry-run；--apply 落盘+备份；--emit-receipt 导出回执）")
    a.add_argument("--input", default="-", help="输入文件（JSONL / CSV / 可选 XLSX；缺省或 - 读 stdin）")
    a.add_argument("--format", choices=("csv", "jsonl", "xlsx"), help="显式指定输入格式")
    a.add_argument("--preset", choices=BUILTIN_PRESETS, help="启用内置治理预设（general / pharma_gxp / finance）")
    a.add_argument("--config", help="自定义 YAML 治理规则路径（仍受 Layer 1 strict_compliance 硬守卫约束）")
    a.add_argument("--emit-receipt", help="导出标准 DataQualityReceipt v1.0 JSON 到指定路径")
    a.add_argument("--apply", action="store_true", help="真正应用：写 --out 与旁边的 <out>.backup.json")
    a.add_argument("--out", help="--apply 时的输出路径")
    a.add_argument("--force", action="store_true", help="--apply 时允许覆盖已存在的输出/备份文件")
    a.set_defaults(func=_cmd_audit)

    # 4. rollback
    r = sub.add_parser("rollback", help="用 --apply 的备份恢复原数据（支持 JSONL 与 CSV，SHA-256 不匹配即拒绝）")
    r.add_argument("--cleaned", required=True, help="清洗结果文件（JSONL 或 CSV）")
    r.add_argument("--backup", required=True, help="对应的 .backup.json")
    r.add_argument("--out", help="恢复结果路径（缺省写 stdout）")
    r.set_defaults(func=_cmd_rollback)

    # 5. table
    t = sub.add_parser("table", help="整表清洗与治理：CSV/JSONL/XLSX 逐格规范化（+ 可选画像、策略、去重、回滚备份与回执）")
    t.add_argument("--input", default="-", help="输入表格（CSV / JSONL / 可选 XLSX；缺省或 - 读 stdin）")
    t.add_argument("--format", choices=("csv", "jsonl", "xlsx"), help="显式指定输入格式")
    t.add_argument("--columns", type=_columns_arg,
                   help="列名=字段 映射，逗号分隔（如 姓名=person,批号=batch_no）；缺省按列名匹配或自动画像")
    t.add_argument("--auto-profile", action="store_true", help="启用零字典自动字段画像")
    t.add_argument("--preset", choices=BUILTIN_PRESETS, help="内置治理预设（general / pharma_gxp / finance）")
    t.add_argument("--config", help="自定义 YAML 治理规则路径")
    t.add_argument("--emit-receipt", help="导出标准 DataQualityReceipt v1.0 JSON 到指定路径")
    t.add_argument("--apply", action="store_true", help="带 SHA-256 备份落盘（支持 zhclean rollback 验真恢复）")
    t.add_argument("--force", action="store_true", help="--apply 时允许覆盖已存在的输出/备份文件")
    t.add_argument("--out", help="输出 CSV（缺省写 stdout）")
    t.add_argument("--dedupe", action="store_true", help="清洗后整行去重（组保留首行）")
    t.set_defaults(func=_cmd_table)

    # 6. profile
    pr = sub.add_parser("profile", help="零字典自动字段画像（支持 CSV / JSONL / 可选 XLSX，推断 8 基础 + 4 严监管字段）")
    pr.add_argument("--input", default="-", help="输入文件（CSV / JSONL / 可选 XLSX；缺省或 - 读 stdin）")
    pr.add_argument("--format", choices=("csv", "jsonl", "xlsx"), help="显式指定输入格式")
    pr.add_argument("--out", help="输出 JSON 路径（缺省写 stdout）")
    pr.set_defaults(func=_cmd_profile)

    # 7. report
    rp = sub.add_parser("report", help="生成单文件零外链离线交互式审计报告（--html；内置合成脱敏药企样例）")
    rp.add_argument("--html", action="store_true", help="生成单文件零外链离线 HTML 报告")
    rp.add_argument("--input", help="输入表格文件（CSV / JSONL / 可选 XLSX）；缺省时自动运行内置药企样例")
    rp.add_argument("--demo", action="store_true", help="运行内置 100% 合成脱敏药企临床/批记录脏数据样例")
    rp.add_argument("--format", choices=("csv", "jsonl", "xlsx"), help="显式指定输入格式")
    rp.add_argument("--preset", choices=BUILTIN_PRESETS, help="内置治理预设（demo 默认 pharma_gxp，文件默认 general）")
    rp.add_argument("--config", help="自定义 YAML 治理规则路径")
    rp.add_argument("--emit-receipt", help="同步导出标准 DataQualityReceipt v1.0 JSON")
    rp.add_argument("--out", help="输出 HTML 文件路径（缺省写 stdout）")
    rp.set_defaults(func=_cmd_report)

    # 8. serve
    sv = sub.add_parser("serve", help="启动本地轻量离线 dry-run 演示台（纯标准库，默认仅监听 127.0.0.1）")
    sv.add_argument("--host", default="127.0.0.1", help="监听地址（默认 127.0.0.1）")
    sv.add_argument("--port", type=int, default=8765, help="监听端口（默认 8765）")
    sv.set_defaults(func=_cmd_serve)

    # 9. mcp
    mc = sub.add_parser("mcp", help="启动标准 stdio MCP Server（暴露只读工具 profile 与 audit_dry_run）")
    mc.set_defaults(func=_cmd_mcp)

    return p


def main(argv: list[str] | None = None, stdin: TextIO | None = None,
         stdout: TextIO | None = None, stderr: TextIO | None = None) -> int:
    """CLI 主函数。stdin/stdout/stderr 可注入（测试用）；返回退出码，不抛 SystemExit。"""
    stdin = sys.stdin if stdin is None else stdin
    stdout = sys.stdout if stdout is None else stdout
    stderr = sys.stderr if stderr is None else stderr
    if stdout is sys.stdout and stderr is sys.stderr:
        utf8_stdio()
    parser = build_parser()
    try:
        args = parser.parse_args(argv)
    except SystemExit as e:
        return e.code if isinstance(e.code, int) else EXIT_USAGE
    if args.command is None:
        parser.print_help(stderr)
        print("参数错误：缺少子命令", file=stderr)
        return EXIT_USAGE
    try:
        return args.func(args, stdin, stdout, stderr)
    except PolicyViolationError as e:
        print(f"合规策略错误：{e}", file=stderr)
        return EXIT_USAGE
    except CliError as e:
        print(f"错误：{e}", file=stderr)
        return EXIT_RUNTIME
    except FileNotFoundError as e:
        print(f"错误：{e}", file=stderr)
        return EXIT_RUNTIME
    except OSError as e:
        print(f"错误：文件读写失败：{e}", file=stderr)
        return EXIT_RUNTIME


if __name__ == "__main__":
    raise SystemExit(main())
