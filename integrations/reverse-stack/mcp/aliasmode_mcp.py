#!/usr/bin/env python3
"""Small stdio MCP bridge for the AliasMode desktop Local API.

REVA runs optional MCP servers in Docker. AliasMode's own MCP helper expects the
desktop's private runtime descriptor and a local Playwright runtime, so this
bridge talks to the documented loopback Local API instead (14 operations).

Set ALIASMODE_LOCAL_API_URL (default http://host.docker.internal:50400) and,
when Settings > Developer > Require a key is on, ALIASMODE_API_KEY.
"""
from __future__ import annotations

import json
import os
import sys
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Dict, List

SERVER_NAME = "aliasmode-reva"
SERVER_VERSION = "0.1.0"


def _base() -> str:
    return os.environ.get("ALIASMODE_LOCAL_API_URL", "http://127.0.0.1:50400").rstrip("/")


def _rewrite_ws(value: Any) -> Any:
    host = os.environ.get("ALIASMODE_WS_HOST") or urllib.parse.urlparse(_base()).hostname
    if not host or host in ("127.0.0.1", "localhost"):
        return value
    if isinstance(value, str):
        return value.replace("://127.0.0.1:", f"://{host}:").replace("://localhost:", f"://{host}:")
    if isinstance(value, list):
        return [_rewrite_ws(item) for item in value]
    if isinstance(value, dict):
        return {key: _rewrite_ws(item) for key, item in value.items()}
    return value


def _api(method: str, path: str, query: Dict[str, Any] | None = None, body: Any = None) -> Dict[str, Any]:
    params: Dict[str, Any] = {}
    for key, value in (query or {}).items():
        if value is None:
            continue
        if isinstance(value, (dict, list)):
            value = json.dumps(value, separators=(",", ":"))
        params[key] = value
    url = _base() + path
    if params:
        url += "?" + urllib.parse.urlencode(params)
    data = json.dumps(body).encode("utf-8") if body is not None else None
    headers = {"Accept": "application/json"}
    if data is not None:
        headers["Content-Type"] = "application/json"
    key = os.environ.get("ALIASMODE_API_KEY")
    if key:
        headers["Authorization"] = "Bearer " + key
    request = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(request, timeout=120) as response:
            raw = response.read()
    except urllib.error.HTTPError as exc:
        raw = exc.read()
        try:
            payload = json.loads(raw)
        except Exception:
            raise RuntimeError(f"AliasMode HTTP {exc.code}: {raw[:300]!r}") from exc
        raise RuntimeError(f"AliasMode HTTP {exc.code}: {payload.get('msg', payload)}") from exc
    try:
        payload = json.loads(raw)
    except Exception as exc:
        raise RuntimeError("AliasMode returned invalid JSON") from exc
    if payload.get("code") != 0:
        raise RuntimeError(str(payload.get("msg") or "AliasMode request failed"))
    return payload.get("data") or {}


def _pick(args: Dict[str, Any], keys: List[str]) -> Dict[str, Any]:
    return {key: args[key] for key in keys if key in args and args[key] is not None}


CREATE_KEYS = [
    "name", "group_id", "domain_name", "username", "password", "email",
    "email_password", "emailPassword", "fakey", "twofa", "user_proxy_config",
    "fingerprint_config", "engine", "chromium_runtime",
]
UPDATE_KEYS = [
    "name", "username", "password", "email", "email_password", "emailPassword",
    "fakey", "twofa", "user_proxy_config",
]


def _call(name: str, args: Dict[str, Any]) -> Any:
    if name == "aliasmode_status":
        return _api("GET", "/api/v1/status")
    if name == "aliasmode_groups_list":
        return _api("GET", "/api/v1/group/list",
                    {"page": args.get("page", 1), "page_size": args.get("page_size", 100)})
    if name == "aliasmode_group_create":
        return _api("POST", "/api/v1/group/create", body={"group_name": args["group_name"]})
    if name == "aliasmode_profiles_list":
        query = _pick(args, ["page", "page_size", "group_id", "user_sort"])
        return _api("GET", "/api/v1/user/list", query)
    if name == "aliasmode_profile_create":
        body = dict(args.get("payload") or {}) if isinstance(args.get("payload"), dict) else {}
        body.update(_pick(args, CREATE_KEYS))
        return _api("POST", "/api/v1/user/create", body=body)
    if name == "aliasmode_profile_update":
        body = dict(args.get("payload") or {}) if isinstance(args.get("payload"), dict) else {}
        body.update(_pick(args, UPDATE_KEYS))
        body["user_id"] = args["user_id"]
        return _api("POST", "/api/v1/user/update", body=body)
    if name == "aliasmode_profile_delete":
        ids = args.get("user_ids")
        if ids is None and args.get("user_id"):
            ids = [args["user_id"]]
        return _api("POST", "/api/v1/user/delete", body={"user_ids": list(ids or [])})
    if name == "aliasmode_profile_new_identity":
        return _api("POST", "/api/v2/browser-profile/new-identity",
                    body={"profile_id": args["user_id"]})
    if name == "aliasmode_browser_start":
        data = _api("GET", "/api/v1/browser/start", {
            "user_id": args["user_id"],
            "launch_args": args.get("launch_args"),
        })
        return _rewrite_ws(data)
    if name == "aliasmode_browser_stop":
        return _api("GET", "/api/v1/browser/stop", {"user_id": args["user_id"]})
    if name == "aliasmode_browser_active":
        return _rewrite_ws(_api("GET", "/api/v1/browser/active", {"user_id": args["user_id"]}))
    if name == "aliasmode_browser_cookies":
        return _api("GET", "/api/v1/browser/cookies",
                    {"user_id": args["user_id"], "urls": args.get("urls")})
    if name == "aliasmode_profile_delete_cache":
        return _api("POST", "/api/v2/browser-profile/delete-cache", body={
            "profile_id": args.get("user_id") or args.get("profile_id"),
            "type": args.get("type") or ["image_file"],
        })
    raise ValueError(f"unknown tool: {name}")

def _tool(name: str, description: str, props: Dict[str, Any] | None = None, required: List[str] | None = None) -> Dict[str, Any]:
    return {
        "name": name,
        "description": description,
        "inputSchema": {
            "type": "object",
            "properties": props or {},
            "required": required or [],
        },
    }


def _tools() -> List[Dict[str, Any]]:
    user_id = {"type": "string", "description": "AliasMode profile id (AdsPower user_id)"}
    page = {"type": "integer", "minimum": 1}
    header = {"type": "object", "description": "Optional AdsPower-shaped fields"}
    return [
        _tool("aliasmode_status", "Check the local AliasMode API and lifecycle admission counters."),
        _tool("aliasmode_groups_list", "List AliasMode profile groups.", {"page": page, "page_size": page}),
        _tool("aliasmode_group_create", "Create/register a profile group by name.",
              {"group_name": {"type": "string", "minLength": 1}}, ["group_name"]),
        _tool("aliasmode_profiles_list", "List profiles, optionally filtered by group.",
              {"page": page, "page_size": page, "group_id": {"type": "string"},
               "user_sort": {"type": "string", "description": "JSON sort object, e.g. {\"created_time\":\"asc\"}"}}),
        _tool("aliasmode_profile_create",
              "Create an antidetect browser profile. Defaults to Chromium; pass engine=firefox for AliasMode Firefox. "
              "Pass proxy/fingerprint fields inside user_proxy_config and fingerprint_config.",
              {"name": {"type": "string"}, "group_id": {"type": "string"}, "engine": {"type": "string", "enum": ["chromium", "firefox"]},
               "chromium_runtime": {"type": "string", "enum": ["aliasmode", "cloakbrowser"]},
               "domain_name": {"type": "string"}, "username": {"type": "string"}, "password": {"type": "string"},
               "email": {"type": "string"}, "email_password": {"type": "string"}, "fakey": {"type": "string"},
               "user_proxy_config": {"type": "object"}, "fingerprint_config": {"type": "object"}, "payload": header}),
        _tool("aliasmode_profile_update", "Update a closed profile's name, credentials or proxy.",
              {"user_id": user_id, "name": {"type": "string"}, "username": {"type": "string"},
               "password": {"type": "string"}, "email": {"type": "string"}, "email_password": {"type": "string"},
               "fakey": {"type": "string"}, "user_proxy_config": {"type": "object", "description": "Use proxy_soft=no_proxy to remove the proxy"},
               "payload": header}, ["user_id"]),
        _tool("aliasmode_profile_delete", "Delete (Trash) profiles; browsers are stopped first.",
              {"user_ids": {"type": "array", "items": {"type": "string"}}, "user_id": user_id},),
        _tool("aliasmode_profile_new_identity", "Wipe browser data and assign a new fingerprint (no undo).",
              {"user_id": user_id}, ["user_id"]),
        _tool("aliasmode_profile_delete_cache", "Clear a profile's on-disk browser caches.",
              {"user_id": user_id, "profile_id": {"type": "string"}, "type": {"type": "array", "items": {"type": "string"}}}),
        _tool("aliasmode_browser_start",
              "Start a profile browser and return a CDP WebSocket (ws.puppeteer) or Playwright URL (ws.playwright). "
              "Treat the returned URL as a secret.",
              {"user_id": user_id, "launch_args": {"type": "array", "items": {"type": "string"}}}, ["user_id"]),
        _tool("aliasmode_browser_stop", "Stop a profile browser, capturing session state.", {"user_id": user_id}, ["user_id"]),
        _tool("aliasmode_browser_active", "Check whether a profile browser is running and get its endpoint.",
              {"user_id": user_id}, ["user_id"]),
        _tool("aliasmode_browser_cookies", "Read cookies from a running browser (values are credentials).",
              {"user_id": user_id, "urls": {"type": "string", "description": "Comma-separated URLs"}}, ["user_id"]),
    ]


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
                "content": [{"type": "text", "text": json.dumps(result, ensure_ascii=False)}],
                "isError": False,
            }})
        except Exception as exc:
            _write({"jsonrpc": "2.0", "id": msg_id, "result": {
                "content": [{"type": "text", "text": f"{type(exc).__name__}: {exc}"}],
                "isError": True,
            }})
        return
    if msg_id is not None:
        _write({"jsonrpc": "2.0", "id": msg_id, "error": {
            "code": -32601, "message": f"Method not found: {method}"}})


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
