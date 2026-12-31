#!/usr/bin/env python3
"""Stdio MCP bridge for Bun AOT (BUNAOT01) triage and aot_dump output."""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any, Dict, List

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))
import bunaot_scan

SERVER_NAME = "bunaot"
SERVER_VERSION = "0.1.0"


def _input_root() -> Path:
    return Path(os.environ.get("REVERSE_INPUT_ROOT") or os.environ.get("KARYO_INPUT_ROOT") or Path.cwd()).expanduser().resolve()


def _resolve(value: Any) -> Path:
    if value is None or not str(value).strip():
        raise ValueError("path is required")
    path = Path(str(value)).expanduser()
    if not path.is_absolute():
        path = _input_root() / path
    path = path.resolve()
    try:
        path.relative_to(_input_root())
    except ValueError as exc:
        raise ValueError(f"path must be inside {_input_root()}: {value}") from exc
    if not path.is_file():
        raise ValueError(f"file not found: {value}")
    return path


def _tools() -> List[Dict[str, Any]]:
    return [
        {
            "name": "bunaot_scan",
            "description": "Scan a raw image or ELF/PE/Mach-O for BUNAOT01 headers and report format, architecture, code range, function count and validity.",
            "inputSchema": {
                "type": "object",
                "properties": {"path": {"type": "string", "description": "Path inside REVERSE_INPUT_ROOT"}},
                "required": ["path"],
            },
        },
        {
            "name": "bunaot_dump",
            "description": "Run the configured aot_dump binary on a Bun AOT executable and return its item dump.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "Path inside REVERSE_INPUT_ROOT"},
                    "timeout": {"type": "number", "minimum": 1, "maximum": 600},
                },
                "required": ["path"],
            },
        },
    ]


def _call(name: str, args: Dict[str, Any]) -> Any:
    path = _resolve(args.get("path"))
    if name == "bunaot_scan":
        data = path.read_bytes()
        hits = bunaot_scan.scan(data)
        return {"path": str(path), "size": len(data), "headers": hits}
    if name == "bunaot_dump":
        dump = (os.environ.get("AOT_DUMP") or os.environ.get("BUNAOT_DUMP") or "").strip()
        if not dump:
            raise RuntimeError("AOT_DUMP is not configured; set it to a built aot_dump executable")
        timeout = max(1.0, min(float(args.get("timeout", 60)), 600.0))
        proc = subprocess.run([dump, str(path), "--items"], capture_output=True, text=True, timeout=timeout)
        return {"path": str(path), "exit_code": proc.returncode, "stdout": proc.stdout[:200000], "stderr": proc.stderr[:20000]}
    raise ValueError(f"unknown tool: {name}")


def _write(obj: Any) -> None:
    sys.stdout.write(json.dumps(obj, ensure_ascii=False, default=str) + "\n")
    sys.stdout.flush()


def _handle(msg: Dict[str, Any]) -> None:
    method = msg.get("method")
    msg_id = msg.get("id")
    if method == "initialize":
        requested = (msg.get("params") or {}).get("protocolVersion")
        _write({"jsonrpc": "2.0", "id": msg_id, "result": {
            "protocolVersion": requested or "2024-11-05",
            "capabilities": {"tools": {"listChanged": False}},
            "serverInfo": {"name": SERVER_NAME, "version": SERVER_VERSION},
        }})
        return
    if method in ("notifications/initialized", "notifications/cancelled"):
        return
    if method == "ping":
        _write({"jsonrpc": "2.0", "id": msg_id, "result": {}})
        return
    if method == "tools/list":
        _write({"jsonrpc": "2.0", "id": msg_id, "result": {"tools": _tools()}})
        return
    if method == "tools/call":
        params = msg.get("params") or {}
        try:
            result = _call(str(params.get("name")), params.get("arguments") or {})
            _write({"jsonrpc": "2.0", "id": msg_id, "result": {
                "content": [{"type": "text", "text": json.dumps(result, ensure_ascii=False, default=str)}],
                "isError": False,
            }})
        except Exception as exc:
            _write({"jsonrpc": "2.0", "id": msg_id, "result": {
                "content": [{"type": "text", "text": f"{type(exc).__name__}: {exc}"}],
                "isError": True,
            }})
        return
    if msg_id is not None:
        _write({"jsonrpc": "2.0", "id": msg_id, "error": {"code": -32601, "message": f"Method not found: {method}"}})


def main() -> None:
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except Exception as exc:
            _write({"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": str(exc)}})
            continue
        if isinstance(msg, dict):
            _handle(msg)


if __name__ == "__main__":
    main()
