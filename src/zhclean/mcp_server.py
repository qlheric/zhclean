"""标准 stdio MCP Server（纯标准库零依赖，暴露只读工具 profile 与 audit_dry_run）。

F: 实现 MCP JSON-RPC 2.0 over stdio（同时兼容 Content-Length 帧与按行 NDJSON 帧）
R: governance/io_table.py、governance/profiler.py、governance/policy.py、governance/engine.py、governance/receipt.py
A: `zhclean mcp` 或 `python -m zhclean.mcp_server`
S: 严格只读无写盘副作用；违反 strict_compliance 硬守卫返回明确 MCP isError=true，绝不崩溃或静默放行
"""

from __future__ import annotations

import json
import sys
from typing import Any, BinaryIO

from . import __version__
from .governance.engine import govern_narrow_rows, govern_table
from .governance.io_table import get_pharma_demo_table, load_tabular
from .governance.policy import PolicyViolationError, load_policy
from .governance.profiler import profile_table
from .governance.receipt import build_receipt

SUPPORTED_PROTOCOL_VERSIONS = ("2025-03-26", "2024-11-05")
DEFAULT_PROTOCOL_VERSION = "2024-11-05"

TOOLS_SPEC: list[dict[str, Any]] = [
    {
        "name": "profile",
        "description": "零字典自动字段画像：基于空值率、唯一率、正则命中率、值域分布与长度熵推断 8 类基础字段 + 4 类严监管扩展字段（batch_no / dosage / sop_version / subject_id）。严格只读。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "本地文件路径（CSV / JSONL / 可选 XLSX）"},
                "content": {"type": "string", "description": "直接传入的 CSV 或 JSONL 文本内容（与 path 二选一）"},
                "format": {"type": "string", "enum": ["csv", "jsonl", "xlsx"], "description": "可选显式格式"},
                "demo": {"type": "boolean", "description": "为 true 时直接画像内置合成脱敏药企样例"},
            },
        },
    },
    {
        "name": "audit_dry_run",
        "description": "企业级严监管三色 Dry-Run 审计：执行自动画像、三层规则裁决（含 strict_compliance >= 0.95 与严监管字段 flag_only 硬守卫）、跨列逻辑一致性检查，并返回 DataQualityReceipt v1.0。严格只读不落盘。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "本地文件路径（CSV / JSONL / 可选 XLSX）"},
                "content": {"type": "string", "description": "直接传入的 CSV 或 JSONL 文本内容"},
                "format": {"type": "string", "enum": ["csv", "jsonl", "xlsx"], "description": "可选显式格式"},
                "demo": {"type": "boolean", "description": "为 true 时审计内置合成脱敏药企样例"},
                "preset": {
                    "type": "string",
                    "enum": ["general", "pharma_gxp", "finance"],
                    "description": "内置治理预设（默认 pharma_gxp 当 demo=true，否则 general）",
                },
                "config_yaml": {"type": "string", "description": "可选自定义 YAML 策略覆写文本（仍受 Layer 1 硬下限守卫约束）"},
            },
        },
    },
]


def _load_from_args(args: dict[str, Any]):
    if args.get("demo"):
        return get_pharma_demo_table()
    path = args.get("path")
    content = args.get("content")
    fmt = args.get("format")
    if path is None and content is None:
        raise ValueError("必须提供 path、content 或设置 demo=true")
    return load_tabular(path=path, content=content, fmt=fmt)


def _call_tool(name: str, arguments: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(arguments, dict):
        return _tool_error("arguments 必须是 JSON 对象", "ValueError")
    try:
        if name == "profile":
            tabular = _load_from_args(arguments)
            result = profile_table(tabular)
            return {
                "content": [{"type": "text", "text": json.dumps(result, ensure_ascii=False, indent=2)}],
                "isError": False,
            }
        if name == "audit_dry_run":
            default_preset = "pharma_gxp" if arguments.get("demo") else "general"
            preset = arguments.get("preset") or (None if arguments.get("config_yaml") else default_preset)
            policy = load_policy(preset=preset, config_yaml=arguments.get("config_yaml"))
            tabular = _load_from_args(arguments)
            if tabular.is_narrow_jsonl and tabular.narrow_rows is not None:
                gov = govern_narrow_rows(
                    tabular.narrow_rows,
                    input_sha256=tabular.sha256,
                    source_name=tabular.source_name,
                    policy=policy,
                )
            else:
                gov = govern_table(tabular, policy=policy)
            receipt = build_receipt(gov, dry_run=True)
            out_obj = {
                "verdict": receipt["verdict"],
                "counts": receipt["counts"],
                "policy": receipt["policy"],
                "cross_column_findings": receipt["cross_column_findings"],
                "receipt": receipt,
            }
            return {
                "content": [{"type": "text", "text": json.dumps(out_obj, ensure_ascii=False, indent=2)}],
                "isError": False,
            }
        return _tool_error(f"未知工具：{name}", "UnknownTool")
    except (PolicyViolationError, FileNotFoundError, ValueError, RuntimeError) as e:
        return _tool_error(str(e), type(e).__name__)


def _tool_error(message: str, err_type: str) -> dict[str, Any]:
    return {
        "content": [
            {
                "type": "text",
                "text": json.dumps({"error": message, "error_type": err_type}, ensure_ascii=False),
            }
        ],
        "isError": True,
    }


def handle_rpc_request(msg: dict[str, Any]) -> dict[str, Any] | None:
    """处理单条 JSON-RPC 2.0 消息；通知（无 id）返回 None。"""
    req_id = msg.get("id")
    method = msg.get("method")
    params = msg.get("params") or {}

    if not isinstance(method, str):
        if req_id is None:
            return None
        return {"jsonrpc": "2.0", "id": req_id, "error": {"code": -32600, "message": "Invalid Request"}}

    if method == "initialize":
        client_ver = params.get("protocolVersion") if isinstance(params, dict) else None
        proto = client_ver if client_ver in SUPPORTED_PROTOCOL_VERSIONS else DEFAULT_PROTOCOL_VERSION
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {
                "protocolVersion": proto,
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "zhclean", "version": __version__},
            },
        }

    if method.startswith("notifications/"):
        return None

    if method == "ping":
        return {"jsonrpc": "2.0", "id": req_id, "result": {}}

    if method == "tools/list":
        return {"jsonrpc": "2.0", "id": req_id, "result": {"tools": TOOLS_SPEC}}

    if method == "tools/call":
        if not isinstance(params, dict) or "name" not in params:
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "error": {"code": -32602, "message": "tools/call 缺少 name 参数"},
            }
        res = _call_tool(str(params["name"]), params.get("arguments") or {})
        return {"jsonrpc": "2.0", "id": req_id, "result": res}

    if req_id is None:
        return None
    return {
        "jsonrpc": "2.0",
        "id": req_id,
        "error": {"code": -32601, "message": f"Method not found: {method}"},
    }


def _read_message(in_stream: BinaryIO) -> tuple[dict[str, Any] | None, str, bool]:
    """读取一条 MCP 消息。返回 (解析后的消息或 None, 帧格式 'lsp'|'ndjson', 是否 EOF)。"""
    while True:
        line = in_stream.readline()
        if not line:
            return None, "ndjson", True
        stripped = line.strip()
        if not stripped:
            continue

        # 1) LSP / Content-Length framing
        if stripped.lower().startswith(b"content-length:"):
            headers = [stripped]
            while True:
                h = in_stream.readline()
                if not h or h in (b"\r\n", b"\n"):
                    break
                headers.append(h.strip())
            length = 0
            for h in headers:
                low = h.lower()
                if low.startswith(b"content-length:"):
                    length = int(h.split(b":", 1)[1].strip())
            body = in_stream.read(length) if length > 0 else b""
            return json.loads(body.decode("utf-8")), "lsp", False

        # 2) Newline-delimited JSON-RPC 2.0 framing
        return json.loads(stripped.decode("utf-8")), "ndjson", False


def _write_message(out_stream: BinaryIO, payload: dict[str, Any], framing: str) -> None:
    raw = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    if framing == "lsp":
        header = f"Content-Length: {len(raw)}\r\n\r\n".encode("ascii")
        out_stream.write(header + raw)
    else:
        out_stream.write(raw + b"\n")
    out_stream.flush()


def serve_stdio(in_stream: BinaryIO | None = None, out_stream: BinaryIO | None = None) -> int:
    """运行标准 stdio MCP Server 主循环，直到 stdin EOF。"""
    inp = sys.stdin.buffer if in_stream is None else in_stream
    out = sys.stdout.buffer if out_stream is None else out_stream

    while True:
        try:
            msg, framing, is_eof = _read_message(inp)
        except (ValueError, UnicodeDecodeError) as e:
            _write_message(
                out,
                {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": f"Parse error: {e}"}},
                "ndjson",
            )
            continue
        if is_eof:
            break
        if not isinstance(msg, dict):
            _write_message(
                out,
                {"jsonrpc": "2.0", "id": None, "error": {"code": -32600, "message": "Invalid Request"}},
                framing,
            )
            continue
        resp = handle_rpc_request(msg)
        if resp is not None:
            _write_message(out, resp, framing)
    return 0


def main() -> int:
    return serve_stdio()


if __name__ == "__main__":
    raise SystemExit(main())
