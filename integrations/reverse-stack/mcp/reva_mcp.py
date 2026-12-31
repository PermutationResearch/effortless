#!/usr/bin/env python3
"""BINNY plugin server for a self-hosted REVA workbench.

MCP over stdio, standard library only. Reads REVA_URL/REVA_TOKEN from the
environment when present; BINNY strips most environment variables, so in
BINNY use $BINNY_PLUGIN_DATA/reva.json: {"url": "http://127.0.0.1:3000",
"token": "..."}.
"""
import json
import os
import queue
import re
import sys
import threading
import urllib.error
import urllib.parse
import urllib.request

SESSION_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,127}$")
TOOL_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}$")
VIEWS = {"pseudocode", "assembly", "functions", "strings", "hex"}
DEFAULT_TIMEOUT = 60


class ToolError(Exception):
    """A failure the model should read."""


def _config():
    url = (os.environ.get("REVA_URL") or "").strip()
    token = (os.environ.get("REVA_TOKEN") or "").strip()
    if not url:
        candidates = []
        data = os.environ.get("BINNY_PLUGIN_DATA")
        if data:
            candidates.append(os.path.join(data, "reva.json"))
        candidates.append(os.path.join(os.getcwd(), "reva.json"))
        for path in candidates:
            try:
                with open(path, "r", encoding="utf-8") as f:
                    cfg = json.load(f)
                if isinstance(cfg, dict):
                    url = str(cfg.get("url") or cfg.get("REVA_URL") or "").strip()
                    token = str(cfg.get("token") or cfg.get("REVA_TOKEN") or token).strip()
                if url:
                    break
            except FileNotFoundError:
                continue
            except (OSError, ValueError) as e:
                raise ToolError("cannot read REVA config %s: %s" % (path, e))
    if not url:
        raise ToolError("REVA is not configured. Write {\"url\":\"http://127.0.0.1:3000\",\"token\":\"...\"} to $BINNY_PLUGIN_DATA/reva.json, or set REVA_URL and REVA_TOKEN.")
    parsed = urllib.parse.urlparse(url)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise ToolError("REVA url must be an http(s) URL, got %r" % url)
    return url.rstrip("/"), token


def _api(method, path, body=None, timeout=DEFAULT_TIMEOUT):
    url, token = _config()
    data = None
    headers = {"Accept": "application/json"}
    if body is not None:
        data = json.dumps(body).encode("utf-8")
        headers["Content-Type"] = "application/json"
    if token:
        headers["Authorization"] = "Bearer " + token
    req = urllib.request.Request(url + path, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read()
            if not raw:
                return {}
            ctype = resp.headers.get("Content-Type", "")
            text = raw.decode("utf-8", "replace")
            if "json" in ctype or text.lstrip().startswith(("{", "[")):
                try:
                    return json.loads(text)
                except ValueError:
                    return text
            return text
    except urllib.error.HTTPError as e:
        text = e.read().decode("utf-8", "replace")[:2000]
        raise ToolError("REVA %s %s -> HTTP %s: %s" % (method, path, e.code, text))
    except urllib.error.URLError as e:
        raise ToolError("cannot reach REVA at %s: %s" % (url, e.reason))
    except OSError as e:
        raise ToolError("REVA request failed: %s" % e)


def _sid(session_id):
    value = str(session_id or "").strip()
    if not SESSION_RE.match(value):
        raise ToolError("invalid REVA session_id")
    return value


def _tool_name(tool):
    value = str(tool or "").strip()
    if not TOOL_RE.match(value):
        raise ToolError("invalid REVA tool name")
    return value


def _json(value):
    return json.dumps(value, ensure_ascii=False, indent=2)


def _compact_session(data):
    if not isinstance(data, dict):
        return data
    keep = (
        "id", "filename", "size", "fileCount", "createdAt", "updatedAt",
        "ownerId", "busy", "activeJobId", "container", "availableTools",
        "files", "findings", "artifacts", "latestJob", "goals", "workspace",
    )
    out = {k: data[k] for k in keep if k in data}
    # availableTools may be tool descriptors or names; keep names + descriptions.
    tools = data.get("availableTools")
    if isinstance(tools, list):
        names = []
        for item in tools:
            if isinstance(item, str):
                names.append(item)
            elif isinstance(item, dict):
                names.append(item.get("name") or item.get("tool") or item)
        out["availableTools"] = names
    return out


def _summary_list(data):
    if not isinstance(data, dict):
        return data
    out = {}
    for key in ("sessions", "limit", "used", "sandboxQuota"):
        if key in data:
            out[key] = data[key]
    return out


class Server:
    def __init__(self, name, version="0.1.0"):
        self.info = {"name": name, "version": version}
        self.tools = {}
        self.out = threading.Lock()

    def tool(self, name, description, properties=None, required=()):
        schema = {"type": "object", "properties": properties or {}, "additionalProperties": False}
        if required:
            schema["required"] = list(required)

        def register(fn):
            self.tools[name] = (fn, {"name": name, "description": description, "inputSchema": schema})
            return fn
        return register

    def run(self):
        calls = queue.Queue()
        threading.Thread(target=self._work, args=(calls,), daemon=True).start()
        for line in sys.stdin.buffer:
            try:
                msg = json.loads(line)
            except ValueError:
                continue
            if isinstance(msg, dict) and "method" in msg and "id" in msg:
                calls.put(msg)
        os._exit(0)

    def _work(self, calls):
        while True:
            msg = calls.get()
            reply = {"jsonrpc": "2.0", "id": msg["id"]}
            try:
                reply["result"] = self._handle(msg["method"], msg.get("params") or {})
            except LookupError as e:
                reply["error"] = {"code": -32601, "message": str(e)}
            with self.out:
                sys.stdout.write(json.dumps(reply) + "\n")
                sys.stdout.flush()

    def _handle(self, method, params):
        if method == "initialize":
            return {"protocolVersion": params.get("protocolVersion", "2025-06-18"),
                    "capabilities": {"tools": {}}, "serverInfo": self.info}
        if method == "ping":
            return {}
        if method == "tools/list":
            return {"tools": [t[1] for t in self.tools.values()]}
        if method == "tools/call" and params.get("name") in self.tools:
            fn = self.tools[params["name"]][0]
            try:
                return self._text(fn(**(params.get("arguments") or {})))
            except ToolError as e:
                return self._text(str(e), True)
            except Exception as e:
                return self._text("%s: %s" % (type(e).__name__, e), True)
        raise LookupError("unknown method or tool")

    @staticmethod
    def _text(text, error=False):
        if not isinstance(text, str):
            text = _json(text)
        return {"content": [{"type": "text", "text": text}], "isError": error}


srv = Server("reva")


@srv.tool("server_info", "Show REVA server information and the authenticated account/model, if REVA is configured.")
def server_info():
    info = _api("GET", "/api/server/info")
    out = {"server": info}
    try:
        out["auth"] = _api("GET", "/api/auth/me")
    except ToolError as e:
        out["auth"] = {"authenticated": False, "note": str(e)}
    return out


@srv.tool("sessions_list", "List REVA sessions visible to the configured account, with sandbox quota.")
def sessions_list():
    return _summary_list(_api("GET", "/api/sessions"))


@srv.tool("session_get", "Read one REVA session: filename, files, container status, findings, artifacts and available REA/Karyo tool names.",
          {"session_id": {"type": "string", "description": "REVA session id"}}, ("session_id",))
def session_get(session_id):
    return _compact_session(_api("GET", "/api/sessions/" + _sid(session_id)))


@srv.tool("session_inspect", "Read pseudocode, assembly, function list, strings or a hex slice from a file in a REVA session.",
          {
              "session_id": {"type": "string", "description": "REVA session id"},
              "relPath": {"type": "string", "description": "Exact file path from the session's files list"},
              "view": {"type": "string", "enum": sorted(VIEWS), "description": "Inspector view"},
              "location": {"type": "string", "description": "Function name/hex address for pseudocode or assembly; optional filter for strings"},
              "offset": {"type": "integer", "description": "Zero-based file offset for hex"},
          }, ("session_id", "relPath", "view"))
def session_inspect(session_id, relPath, view, location=None, offset=None):
    if view not in VIEWS:
        raise ToolError("view must be one of: " + ", ".join(sorted(VIEWS)))
    body = {"relPath": str(relPath), "view": view}
    if location is not None:
        if len(str(location)) > 256:
            raise ToolError("location must be at most 256 characters")
        body["location"] = str(location)
    if offset is not None:
        try:
            off = int(offset)
        except (TypeError, ValueError):
            raise ToolError("offset must be an integer")
        if off < 0:
            raise ToolError("offset must be >= 0")
        body["offset"] = off
    return _api("POST", "/api/sessions/%s/inspect" % _sid(session_id), body, timeout=120)


@srv.tool("session_tool", "Call a REA or optional MCP tool (including Karyo) exposed by a REVA session. Use read-only analysis tools; available names come from session_get.",
          {
              "session_id": {"type": "string", "description": "REVA session id"},
              "tool": {"type": "string", "description": "Tool name from session availableTools"},
              "args": {"type": "object", "description": "Tool arguments object", "additionalProperties": True},
          }, ("session_id", "tool"))
def session_tool(session_id, tool, args=None):
    name = _tool_name(tool)
    arguments = args if isinstance(args, dict) else {}
    return _api("POST", "/api/sessions/%s/tool" % _sid(session_id),
                {"tool": name, "args": arguments}, timeout=180)


@srv.tool("evidence_get", "Fetch stored tool evidence by id from a REVA session.",
          {
              "session_id": {"type": "string", "description": "REVA session id"},
              "evidence_id": {"type": "string", "description": "Evidence id from the session or findings"},
          }, ("session_id", "evidence_id"))
def evidence_get(session_id, evidence_id):
    eid = str(evidence_id or "").strip()
    if not re.match(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}$", eid):
        raise ToolError("invalid REVA evidence_id")
    return _api("GET", "/api/sessions/%s/evidence/%s" % (_sid(session_id), urllib.parse.quote(eid, safe="")), timeout=120)


@srv.tool("session_sandbox", "Read the sandbox/container status for a REVA session.",
          {"session_id": {"type": "string", "description": "REVA session id"}}, ("session_id",))
def session_sandbox(session_id):
    return _api("GET", "/api/sessions/%s/sandbox" % _sid(session_id))


@srv.tool("session_job", "Read the status/result of an async REVA job by id.",
          {
              "session_id": {"type": "string", "description": "REVA session id"},
              "job_id": {"type": "string", "description": "Async job id"},
          }, ("session_id", "job_id"))
def session_job(session_id, job_id):
    jid = str(job_id or "").strip()
    if not re.match(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}$", jid):
        raise ToolError("invalid REVA job_id")
    return _api("GET", "/api/sessions/%s/jobs/%s" % (_sid(session_id), urllib.parse.quote(jid, safe="")), timeout=120)


@srv.tool("findings_export", "Export a session's findings report as JSON, Markdown or SARIF.",
          {
              "session_id": {"type": "string", "description": "REVA session id"},
              "format": {"type": "string", "enum": ["json", "markdown", "sarif"], "description": "Report format"},
          }, ("session_id",))
def findings_export(session_id, format="json"):
    fmt = str(format or "json").strip().lower()
    if fmt == "md":
        fmt = "markdown"
    if fmt not in ("json", "markdown", "sarif"):
        raise ToolError("format must be one of: json, markdown, sarif")
    return _api("GET", "/api/sessions/%s/findings/export?format=%s" % (_sid(session_id), fmt), timeout=120)


@srv.tool("session_report", "Fetch the Markdown analysis report for a REVA session.",
          {"session_id": {"type": "string", "description": "REVA session id"}}, ("session_id",))
def session_report(session_id):
    return _api("GET", "/api/sessions/%s/export.md" % _sid(session_id), timeout=120)


if __name__ == "__main__":
    srv.run()
