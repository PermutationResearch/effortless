---
name: aliasmode
description: Drive a local AliasMode antidetect browser through its loopback Local API using the mcp__aliasmode__* tools.
---

Use AliasMode for isolated browser profiles, group management, cookies, and browser lifecycle. The bridge talks to the documented AliasMode Local API; it does not require AliasMode Cloud.

1. Check availability with `mcp__aliasmode__aliasmode_status`.
2. List groups/profiles before creating anything. Profile creation fields are intentionally permissive; pass proxy and fingerprint objects inside `user_proxy_config` and `fingerprint_config`.
3. Start a browser with `mcp__aliasmode__aliasmode_browser_start`; the returned `ws.puppeteer` or `ws.playwright` URL is a control credential and is rewritten for the configured host.
4. Stop browsers after use. `profile_new_identity` and `profile_delete` are destructive; confirm the target profile id first.
5. Treat cookies and browser URLs as secrets; do not put them in reports.

If AliasMode requires an API key, set `ALIASMODE_API_KEY` in the MCP environment. If the Local API is unreachable, check `ALIASMODE_LOCAL_API_URL` (default `http://127.0.0.1:50400`).
