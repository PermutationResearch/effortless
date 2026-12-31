#!/usr/bin/env python3
"""Offline end-to-end demo: Karyo MCP + unbuned MCP over stdio.

Requires a Karyo checkout (the pinned submodule or sibling gate/karyo) with its
native Python extension built. No network, API keys or external services.
"""
from __future__ import annotations

import json
import os
import shutil
import struct
import subprocess
import sys
import tempfile
from pathlib import Path

STACK = Path(__file__).resolve().parent
MCP = STACK / "mcp"
FIXTURES = STACK / "tests" / "fixtures"


def _run_mcp(script, requests, *, env=None, python=None):
    child_env = os.environ.copy()
    child_env.update(env or {})
    payload = "\n".join(json.dumps(request) for request in requests) + "\n"
    proc = subprocess.run(
        [python or sys.executable, "-B", str(script)],
        input=payload,
        text=True,
        capture_output=True,
        env=child_env,
        timeout=120,
    )
    if proc.returncode != 0:
        raise RuntimeError(f"{script.name} exited {proc.returncode}: {proc.stderr.strip()}")
    messages = [json.loads(line) for line in proc.stdout.splitlines() if line.strip()]
    by_id = {message.get("id"): message for message in messages if message.get("id") is not None}
    return by_id


def _text(response):
    if response.get("result", {}).get("isError"):
        raise RuntimeError(response["result"]["content"][0]["text"])
    return response["result"]["content"][0]["text"]


def _bun_pe_fixture(section_data: bytes) -> bytes:
    pe_offset = 0x80
    raw_offset = 0x200
    data = bytearray(raw_offset + len(section_data))
    data[:2] = b"MZ"
    data[0x3C:0x40] = struct.pack("<I", pe_offset)
    data[pe_offset:pe_offset + 4] = b"PE\x00\x00"
    data[pe_offset + 6:pe_offset + 8] = struct.pack("<H", 1)
    data[pe_offset + 20:pe_offset + 22] = struct.pack("<H", 0)
    section = pe_offset + 24
    data[section:section + 8] = b".bun\x00\x00\x00\x00"
    data[section + 8:section + 12] = struct.pack("<I", len(section_data))
    data[section + 16:section + 20] = struct.pack("<I", len(section_data))
    data[section + 20:section + 24] = struct.pack("<I", raw_offset)
    data[raw_offset:raw_offset + len(section_data)] = section_data
    return bytes(data)


def _karyo_home() -> Path:
    configured = os.environ.get("KARYO_HOME", "").strip()
    candidates = [
        Path(configured).expanduser() if configured else None,
        STACK.parents[2] / "gate" / "karyo",
        STACK / "engines" / "karyo",
    ]
    for candidate in candidates:
        if candidate and (candidate / "python" / "karyo").is_dir():
            return candidate.resolve()
    raise RuntimeError("Karyo checkout not found; run integrations/reverse-stack/bootstrap.sh")


def _demo_karyo():
    karyo_home = _karyo_home()
    karyo_python = os.environ.get("REVERSE_PYTHON") or shutil.which("python3.12") or sys.executable
    with tempfile.TemporaryDirectory() as workspace:
        responses = _run_mcp(
            MCP / "karyo_mcp.py",
            [
                {"jsonrpc": "2.0", "id": 1, "method": "initialize",
                 "params": {"protocolVersion": "2024-11-05"}},
                {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
                {"jsonrpc": "2.0", "id": 3, "method": "tools/call",
                 "params": {"name": "karyo_language", "arguments": {"path": "test.exe"}}},
                {"jsonrpc": "2.0", "id": 4, "method": "tools/call",
                 "params": {"name": "karyo_trace_cfg",
                            "arguments": {"path": "test.exe",
                                          "executed_pcs": ["0x140001000", "0x140001004", "0x140001008"]}}},
            ],
            env={
                "KARYO_HOME": str(karyo_home),
                "KARYO_INPUT_ROOT": str(FIXTURES),
                "KARYO_MCP_WORKSPACE": workspace,
                "REVERSE_PYTHON": karyo_python,
            },
            python=karyo_python,
        )
        tools = [tool["name"] for tool in responses[2]["result"]["tools"]]
        language = json.loads(_text(responses[3]))
        cfg = json.loads(_text(responses[4]))
        return {
            "karyo_home": str(karyo_home),
            "tools": len(tools),
            "binary_language": language["binary"].get("language"),
            "region_count": len(language.get("regions", [])),
            "trace_cfg_blocks": cfg.get("block_count"),
        }


def _demo_unbuned():
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        (root / "demo.exe").write_bytes(_bun_pe_fixture(b'// @bun\nconsole.log("effortless");\n'))
        responses = _run_mcp(
            MCP / "unbuned_mcp.py",
            [
                {"jsonrpc": "2.0", "id": 1, "method": "initialize",
                 "params": {"protocolVersion": "2024-11-05"}},
                {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
                {"jsonrpc": "2.0", "id": 3, "method": "tools/call",
                 "params": {"name": "unbuned_inspect", "arguments": {"path": "demo.exe"}}},
                {"jsonrpc": "2.0", "id": 4, "method": "tools/call",
                 "params": {"name": "unbuned_extract",
                            "arguments": {"path": "demo.exe", "output": "out", "modules": True}}},
            ],
            env={"REVERSE_INPUT_ROOT": directory},
        )
        inspect = json.loads(_text(responses[3]))
        extracted = json.loads(_text(responses[4]))
        return {
            "tools": len(responses[2]["result"]["tools"]),
            "kind": inspect.get("kind"),
            "modules": inspect.get("manifest", {}).get("module_count"),
            "extracted_files": extracted.get("files", []),
        }


def main():
    summary = {"karyo": _demo_karyo(), "unbuned": _demo_unbuned()}
    print(json.dumps(summary, indent=2))


if __name__ == "__main__":
    main()
