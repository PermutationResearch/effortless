---
name: duoplus
description: Inspect and control DuoPlus cloud phones through the Surface DuoPlus adapter and AI-controlled Git Gateway.
---

Use the `mcp__duoplus__*` tools for DuoPlus cloud-phone fleet work. `DUOPLUS_API_KEY` is required and is never returned by the tools.

1. `mcp__duoplus__duoplus_inventory` reads the account inventory as a Surface device envelope. `force` bypasses the 30-second cache. It is read-only.
2. `mcp__duoplus__duoplus_phone_info` reads full provider details for one `provider_id`.
3. `mcp__duoplus__duoplus_gateway_ui` reads the current UI screen, app, and semantic layers. It requires the phone to be powered on (`status == 1`) with HTTP control enabled and routing data (region + ip).
4. `mcp__duoplus__duoplus_gateway_tap`, `duoplus_gateway_text`, and `duoplus_gateway_shell` act through the AI Gateway. Tap coordinates are **0–1000**, not pixels.

State rules:
- Status codes: `0` unconfigured, `1` on, `2` off, `3` expired, `4` renewal due, `10` starting, `11` configuring, `12` configuration failed.
- `powerOn`, `powerOff`, and `restart` are asynchronous; a request acknowledgement is not proof. Re-read inventory/status to confirm the target state.
- Keep provider phone IDs and Surface keys (`duoplus-<id>`) distinct.
- Never print `DUOPLUS_API_KEY`; treat device names, IDs, screen text, and screenshots as private evidence.
