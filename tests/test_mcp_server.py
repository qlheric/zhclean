"""标准 stdio MCP Server 真实子进程端到端测试（NDJSON 与 Content-Length 双帧协议 + 违规守卫阴性对照）。

F: 验证 initialize / tools/list / tools/call(profile, audit_dry_run) / ping 及违规 YAML 触发 isError=true 且进程不崩
R: src/zhclean/mcp_server.py、src/zhclean/cli.py
A: uv run --project . pytest tests/test_mcp_server.py -q
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

from zhclean import __version__

ROOT = Path(__file__).resolve().parents[1]


def _encode_lsp(msg: dict) -> bytes:
    raw = json.dumps(msg, ensure_ascii=False).encode("utf-8")
    return f"Content-Length: {len(raw)}\r\n\r\n".encode("ascii") + raw


def _decode_lsp_stream(data: bytes) -> list[dict]:
    msgs: list[dict] = []
    pos = 0
    while pos < len(data):
        sep = data.find(b"\r\n\r\n", pos)
        assert sep != -1, f"残缺 LSP 帧：{data[pos:]!r}"
        header = data[pos:sep].decode("ascii")
        length = int(header.split(":", 1)[1].strip())
        body_start = sep + 4
        body_end = body_start + length
        msgs.append(json.loads(data[body_start:body_end].decode("utf-8")))
        pos = body_end
    return msgs


def test_mcp_stdio_ndjson_end_to_end_and_policy_violation():
    """真实子进程运行 `python -m zhclean.mcp_server`（NDJSON 帧）：初始化、列工具、画像、干跑审计、拦截违规 YAML、容错保活。"""
    requests = [
        {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2024-11-05"}},
        {"jsonrpc": "2.0", "method": "notifications/initialized"},
        {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
        {
            "jsonrpc": "2.0",
            "id": 3,
            "method": "tools/call",
            "params": {
                "name": "profile",
                "arguments": {
                    "content": "c1,c2,c3\nSUBJ-001,LOT-20260315-01,50mg\nSUBJ-002,LOT-20260315-01,100mg/day\n",
                    "format": "csv",
                },
            },
        },
        {
            "jsonrpc": "2.0",
            "id": 4,
            "method": "tools/call",
            "params": {
                "name": "audit_dry_run",
                "arguments": {"demo": True, "preset": "pharma_gxp"},
            },
        },
        # 能红阴性对照：违规 YAML 必须返回 isError=true，绝不崩溃或放行
        {
            "jsonrpc": "2.0",
            "id": 5,
            "method": "tools/call",
            "params": {
                "name": "audit_dry_run",
                "arguments": {
                    "demo": True,
                    "preset": "pharma_gxp",
                    "config_yaml": "auto_fix_threshold: 0.70\n",
                },
            },
        },
        # 容错保活：报错后仍能正常响应 ping
        {"jsonrpc": "2.0", "id": 6, "method": "ping"},
    ]
    payload = ("\n".join(json.dumps(r, ensure_ascii=False) for r in requests) + "\n").encode("utf-8")
    p = subprocess.run(
        [sys.executable, "-m", "zhclean.mcp_server"],
        input=payload,
        capture_output=True,
        cwd=ROOT,
        timeout=15,
    )
    assert p.returncode == 0, p.stderr.decode("utf-8", errors="replace")
    responses = [json.loads(line) for line in p.stdout.decode("utf-8").splitlines() if line.strip()]
    assert [r["id"] for r in responses] == [1, 2, 3, 4, 5, 6]

    # 1. initialize
    assert responses[0]["result"]["serverInfo"] == {"name": "zhclean", "version": __version__}
    # 2. tools/list
    tool_names = [t["name"] for t in responses[1]["result"]["tools"]]
    assert tool_names == ["profile", "audit_dry_run"]
    # 3. profile
    prof_res = responses[2]["result"]
    assert prof_res["isError"] is False
    prof_json = json.loads(prof_res["content"][0]["text"])
    assert prof_json["inferred_mapping"] == {"c1": "subject_id", "c2": "batch_no", "c3": "dosage"}
    # 4. audit_dry_run
    audit_res = responses[3]["result"]
    assert audit_res["isError"] is False
    audit_json = json.loads(audit_res["content"][0]["text"])
    assert audit_json["verdict"] == "BLOCK"
    assert audit_json["receipt"]["schema_version"] == "1.0"
    assert audit_json["receipt"]["output"]["dry_run"] is True
    # 5. 阴性对照：strict_compliance 违规返回 isError=true
    err_res = responses[4]["result"]
    assert err_res["isError"] is True
    err_json = json.loads(err_res["content"][0]["text"])
    assert err_json["error_type"] == "PolicyViolationError"
    # 6. ping
    assert responses[5]["result"] == {}


def test_mcp_cli_entry_content_length_framing():
    """真实子进程运行 `python -m zhclean.cli mcp`（Content-Length LSP 帧协议）。"""
    stream = b"".join([
        _encode_lsp({"jsonrpc": "2.0", "id": 10, "method": "initialize", "params": {"protocolVersion": "2025-03-26"}}),
        _encode_lsp({"jsonrpc": "2.0", "id": 11, "method": "tools/list"}),
    ])
    p = subprocess.run(
        [sys.executable, "-m", "zhclean.cli", "mcp"],
        input=stream,
        capture_output=True,
        cwd=ROOT,
        timeout=15,
    )
    assert p.returncode == 0
    msgs = _decode_lsp_stream(p.stdout)
    assert [m["id"] for m in msgs] == [10, 11]
    assert msgs[0]["result"]["protocolVersion"] == "2025-03-26"
    assert len(msgs[1]["result"]["tools"]) == 2
