#!/usr/bin/env python3
"""Stdio MCP bridge for unbuned: Bun bundle extraction and Bun AOT JS lifting."""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any, Dict, List

HERE = Path(__file__).resolve().parent
STACK = HERE.parent
DEFAULT_HOME = STACK / "tools" / "unbuned"

SERVER_NAME = "unbuned"
SERVER_VERSION = "0.1.0"


def _input_root() -> Path:
    return Path(os.environ.get("REVERSE_INPUT_ROOT") or os.environ.get("KARYO_INPUT_ROOT") or Path.cwd()).expanduser().resolve()


def _tool_home() -> Path:
    return Path(os.environ.get("UNBUNED_HOME") or DEFAULT_HOME).expanduser().resolve()


def _script() -> Path:
    script = _tool_home() / "unbuned.py"
    if not script.is_file():
        raise RuntimeError(f"unbuned.py not found under {_tool_home()}; set UNBUNED_HOME")
    return script


def _resolve_input(value: Any) -> Path:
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


def _resolve_output(value: Any, stem: str) -> Path:
    root = _input_root()
    if value is None or not str(value).strip():
        path = root / "unbuned-out" / stem
    else:
        path = Path(str(value)).expanduser()
        if not path.is_absolute():
            path = root / path
        path = path.resolve()
    try:
        path.relative_to(root)
    except ValueError as exc:
        raise ValueError(f"output must be inside {root}: {value}") from exc
    if path.exists() and not path.is_dir():
        raise ValueError(f"output is a file: {value}")
    return path


def _run_cli(args: List[str], timeout: float) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, str(_script()), *args],
        capture_output=True,
        text=True,
        timeout=timeout,
        cwd=str(_tool_home()),
    )


def _result_summary(proc: subprocess.CompletedProcess, path: Path, output: Path) -> Dict[str, Any]:
    files: List[str] = []
    file_count = 0
    if output.is_dir():
        for entry in sorted(output.rglob("*")):
            if entry.is_file():
                file_count += 1
                if len(files) < 200:
                    files.append(str(entry.relative_to(output)))
    return {
        "path": str(path),
        "output": str(output),
        "exit_code": proc.returncode,
        "file_count": file_count,
        "files": files,
        "stdout": proc.stdout[:200000],
        "stderr": proc.stderr[:20000],
    }


def _tools() -> List[Dict[str, Any]]:
    return [
        {
            "name": "unbuned_inspect",
            "description": "Inspect a Bun-compiled executable or Bun AOT (BUNAOT01) image without writing files. Reports bundle sections/modules or AOT format, architecture, function count and flags.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "Path inside REVERSE_INPUT_ROOT"},
                    "timeout": {"type": "number", "minimum": 1, "maximum": 300},
                },
                "required": ["path"],
            },
        },
        {
            "name": "unbuned_extract",
            "description": "Extract JavaScript from a Bun-compiled executable, optionally splitting modules and recovering source maps, assets and bytecode. For AOT images it writes image tables.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "Path inside REVERSE_INPUT_ROOT"},
                    "output": {"type": "string", "description": "Optional output dir inside REVERSE_INPUT_ROOT"},
                    "all": {"type": "boolean", "description": "Dump modules, sources, assets, manifests and bytecode"},
                    "modules": {"type": "boolean"},
                    "sources": {"type": "boolean"},
                    "assets": {"type": "boolean"},
                    "bytecode": {"type": "boolean"},
                    "format": {"type": "boolean", "description": "Reformat extracted JavaScript"},
                    "skip_existing": {"type": "boolean"},
                    "quiet": {"type": "boolean", "default": True},
                    "timeout": {"type": "number", "minimum": 1, "maximum": 3600},
                },
                "required": ["path"],
            },
        },
        {
            "name": "unbuned_lift",
            "description": "Lift Bun AOT native functions back to readable JavaScript, grouped by original source module. For large images use lift_count for a quick sample first.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "Path inside REVERSE_INPUT_ROOT"},
                    "output": {"type": "string", "description": "Optional output dir inside REVERSE_INPUT_ROOT"},
                    "lift_first": {"type": "integer", "minimum": 0, "default": 0},
                    "lift_count": {"type": "integer", "minimum": 1, "description": "Lift only this many units; omit for all"},
                    "jobs": {"type": "integer", "minimum": 1},
                    "quiet": {"type": "boolean", "default": True},
                    "timeout": {"type": "number", "minimum": 1, "maximum": 7200},
                },
                "required": ["path"],
            },
        },
    ]


def _call(name: str, args: Dict[str, Any]) -> Any:
    path = _resolve_input(args.get("path"))
    timeout = max(1.0, min(float(args.get("timeout", 300)), 7200.0))
    if name == "unbuned_inspect":
        proc = _run_cli([str(path), "--inspect", "--json"], timeout=min(timeout, 300.0))
        if proc.returncode != 0:
            raise RuntimeError((proc.stdout + proc.stderr).strip() or f"unbuned inspect exited {proc.returncode}")
        manifest = json.loads(proc.stdout)
        kind = "bun_aot" if manifest.get("format") == "BUNAOT01" else "bun_bundle"
        return {"path": str(path), "kind": kind, "manifest": manifest}
    output = _resolve_output(args.get("output"), path.stem)
    if name == "unbuned_extract":
        cli = [str(path), "-o", str(output), "--quiet"]
        if args.get("all"):
            cli.append("--all")
        if args.get("modules"):
            cli.append("--modules")
        if args.get("sources"):
            cli.append("--sources")
        if args.get("assets"):
            cli.append("--assets")
        if args.get("bytecode"):
            cli.append("--bytecode")
        if args.get("format"):
            cli.append("--format")
        if args.get("skip_existing"):
            cli.append("--skip-existing")
        proc = _run_cli(cli, timeout=timeout)
        result = _result_summary(proc, path, output)
        if proc.returncode != 0:
            raise RuntimeError(json.dumps(result, ensure_ascii=False))
        return result
    if name == "unbuned_lift":
        cli = [str(path), "-o", str(output), "--lift", "--quiet"]
        first = int(args.get("lift_first", 0))
        if first:
            cli.extend(["--lift-first", str(first)])
        count = args.get("lift_count")
        if count is not None:
            cli.extend(["--lift-count", str(int(count))])
        jobs = args.get("jobs")
        if jobs is not None:
            cli.extend(["-j", str(int(jobs))])
        proc = _run_cli(cli, timeout=timeout)
        result = _result_summary(proc, path, output)
        if proc.returncode != 0:
            raise RuntimeError(json.dumps(result, ensure_ascii=False))
        return result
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
