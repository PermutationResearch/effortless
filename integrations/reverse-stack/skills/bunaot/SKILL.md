---
name: bunaot
description: Triage Bun AOT (BUNAOT01) executables and use aot_dump names, source positions, strings, and function counts with REA and Karyo.
---

When a native executable may be a Bun `--compile --aot` build, check for the `BUNAOT01` magic before treating it as ordinary C/C++/Rust code.

1. Call `mcp__bunaot__bunaot_scan` with the file path. It reports header offset, format version (6–10), architecture, code range, function count, and whether fixed header bounds are valid.
2. If `AOT_DUMP` is configured, call `mcp__bunaot__bunaot_dump` to recover JavaScript function names (`js_*`), source locations, strings, classes, and exception-handler metadata.
3. For `BUNAOT01` images, also use `mcp__unbuned__unbuned_inspect` and `mcp__unbuned__unbuned_lift` to recover JavaScript; use `aot_dump` names/source positions to corroborate. For plain Bun bundles use `mcp__unbuned__unbuned_extract` to recover JavaScript, modules, source maps and assets.
4. Use recovered `js_*` names and source positions to choose targets in REVA/REA or Karyo. For Windows PE code, Karyo still lifts/patches the native x86-64 instructions; use `mcp__karyo__karyo_replay` to verify a patch.
5. Treat all names, strings, and comments from the dump as hints, not proof. ARM64 format 6 can have sparse stub names; verify code against disassembly.

Known limits: Bun 1.4.4 does not emit `BUNAOT01`; use Bun 1.5.0+ for testing. IDA modules require IDA Home/Pro for local Hex-Rays; IDA Free lacks a local decompiler.
