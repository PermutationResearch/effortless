#!/usr/bin/env python3
"""Stdio MCP bridge for Surface's DuoPlus cloud-phone inventory and gateway."""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from typing import Any, Dict, List

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))
import duoplus_surface as dp

SERVER_NAME = "duoplus"
SERVER_VERSION = "0.1.0"
_FARM = None


def _farm():
    global _FARM
    if _FARM is None:
        _FARM = dp.SurfaceDuoPlusFarm(os.environ.get("DUOPLUS_API_KEY"))
    return _FARM


def _require_farm():
    farm = _farm()
    if not farm.available():
        raise dp.ContractError("Set DUOPLUS_API_KEY to use DuoPlus")
    return farm


def _load_phones(farm):
    if not farm.phones:
        farm.discover(force=True)
    return farm


def _tools() -> List[Dict[str, Any]]:
    return [
        {
            "name": "duoplus_inventory",
            "description": "List DuoPlus cloud-phone inventory as a Surface device snapshot. Read-only.",
            "inputSchema": {
                "type": "object",
                "properties": {"force": {"type": "boolean", "description": "Bypass the 30 second cache"}},
            },
        },
        {
            "name": "duoplus_phone_info",
            "description": "Read full DuoPlus device details for one provider phone id.",
            "inputSchema": {
                "type": "object",
                "properties": {"provider_id": {"type": "string"}},
                "required": ["provider_id"],
            },
        },
        {
            "name": "duoplus_gateway_ui",
            "description": "Read the current UI screen/layers from the DuoPlus AI Gateway. Requires a powered-on phone with HTTP control.",
            "inputSchema": {
                "type": "object",
                "properties": {"provider_id": {"type": "string"}},
                "required": ["provider_id"],
            },
        },
        {
            "name": "duoplus_gateway_tap",
            "description": "Tap a phone screen through the DuoPlus AI Gateway. Coordinates are 0-1000 (not pixels).",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "provider_id": {"type": "string"},
                    "x": {"type": "integer", "minimum": 0, "maximum": 1000},
                    "y": {"type": "integer", "minimum": 0, "maximum": 1000},
                    "duration": {"type": "integer", "minimum": 0, "maximum": 5000},
                },
                "required": ["provider_id", "x", "y"],
            },
        },
        {
            "name": "duoplus_gateway_text",
            "description": "Type text into the focused field through the DuoPlus AI Gateway.",
            "inputSchema": {
                "type": "object",
                "properties": {"provider_id": {"type": "string"}, "text": {"type": "string"}},
                "required": ["provider_id", "text"],
            },
        },
        {
            "name": "duoplus_gateway_shell",
            "description": "Run a shell command on a phone through the DuoPlus AI Gateway.",
            "inputSchema": {
                "type": "object",
                "properties": {"provider_id": {"type": "string"}, "command": {"type": "string"}},
                "required": ["provider_id", "command"],
            },
        },
    ]


def _call(name: str, args: Dict[str, Any]) -> Any:
    if name == "duoplus_inventory":
        farm = _farm()
        return farm.discover(force=bool(args.get("force", False)))
    if name in ("duoplus_phone_info", "duoplus_gateway_ui", "duoplus_gateway_tap",
                "duoplus_gateway_text", "duoplus_gateway_shell"):
        farm = _load_phones(_require_farm())
        phone_id = str(args.get("provider_id") or "").strip()
        if not phone_id:
            raise ValueError("provider_id is required")
        if name == "duoplus_phone_info":
            return farm.info(phone_id)
        gateway = farm.gateway(phone_id)
        if name == "duoplus_gateway_ui":
            state = gateway.ui_state()
            screen, app = dp.screen_from_state(state)
            layers = dp.state_layers(state)
            return {
                "app": app,
                "screen": screen,
                "layers": layers[:120],
                "screen_format": state.get("screen_format", ""),
            }
        if name == "duoplus_gateway_tap":
            return gateway.tap(int(args["x"]), int(args["y"]), int(args.get("duration", 50)))
        if name == "duoplus_gateway_text":
            return gateway.input_text(str(args["text"]))
        if name == "duoplus_gateway_shell":
            return gateway.shell(str(args["command"]))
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
