"""Offline smoke tests for the reverse-stack MCP bridges and preset wiring."""
from __future__ import annotations

import json
import os
import shutil
import struct
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

STACK = Path(__file__).resolve().parents[1]
MCP = STACK / "mcp"
PRESET = STACK.parents[1] / "apps" / "cli" / "config" / "agent-presets" / "reva-karyo"
FIXTURES = Path(__file__).resolve().parent / "fixtures"


def _run_mcp(script: Path, requests, *, env=None, unset=(), python=None, timeout=120):
    child_env = os.environ.copy()
    child_env.update(env or {})
    for key in unset:
        child_env.pop(key, None)
    payload = "\n".join(json.dumps(request) for request in requests) + "\n"
    proc = subprocess.run(
        [python or sys.executable, str(script)],
        input=payload,
        text=True,
        capture_output=True,
        env=child_env,
        timeout=timeout,
    )
    messages = [json.loads(line) for line in proc.stdout.splitlines() if line.strip()]
    by_id = {message.get("id"): message for message in messages if message.get("id") is not None}
    return proc, by_id


def _text(response):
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


class ReverseStackTests(unittest.TestCase):
    def test_preset_has_bridges_and_skills(self):
        text = (PRESET / "agent.cordis.yml").read_text(encoding="utf-8")
        for marker in ("mcp-karyo", "mcp-reva", "mcp-aliasmode", "mcp-bunaot", "mcp-unbuned", "mcp-duoplus",
                       "customSkillDirs"):
            self.assertIn(marker, text)
        self.assertIn("REVA", (PRESET / "preset.yml").read_text(encoding="utf-8"))
        for skill in ("karyo", "reva-workbench", "bunaot", "unbuned", "duoplus", "aliasmode", "reverse-router"):
            self.assertTrue((STACK / "skills" / skill / "SKILL.md").is_file(), skill)

    def test_bunaot_mcp_scan_and_dump_error(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            data = bytearray(388)
            data[0:8] = b"BUNAOT01"
            struct.pack_into("<I", data, 72, 8)
            data[90] = 1
            struct.pack_into("<Q", data, 32, len(data))
            (root / "sample.bin").write_bytes(data)
            requests = [
                {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2024-11-05"}},
                {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
                {"jsonrpc": "2.0", "id": 3, "method": "tools/call",
                 "params": {"name": "bunaot_scan", "arguments": {"path": "sample.bin"}}},
                {"jsonrpc": "2.0", "id": 4, "method": "tools/call",
                 "params": {"name": "bunaot_dump", "arguments": {"path": "sample.bin"}}},
            ]
            proc, by_id = _run_mcp(MCP / "bunaot_mcp.py", requests,
                                   env={"REVERSE_INPUT_ROOT": directory}, unset=("AOT_DUMP", "BUNAOT_DUMP"))
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertEqual(by_id[2]["result"]["tools"][0]["name"], "bunaot_scan")
            scan = json.loads(_text(by_id[3]))
            self.assertTrue(scan["headers"][0]["valid"])
            self.assertEqual(scan["headers"][0]["format_version"], 8)
            self.assertEqual(scan["headers"][0]["architecture"], "x86_64")
            self.assertTrue(by_id[4]["result"]["isError"])
            self.assertIn("AOT_DUMP", _text(by_id[4]))

    def test_duoplus_mcp_offline_inventory(self):
        requests = [
            {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2024-11-05"}},
            {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
            {"jsonrpc": "2.0", "id": 3, "method": "tools/call",
             "params": {"name": "duoplus_inventory", "arguments": {}}},
        ]
        proc, by_id = _run_mcp(MCP / "duoplus_mcp.py", requests, unset=("DUOPLUS_API_KEY",))
        self.assertEqual(proc.returncode, 0, proc.stderr)
        names = [tool["name"] for tool in by_id[2]["result"]["tools"]]
        self.assertIn("duoplus_inventory", names)
        self.assertIn("duoplus_gateway_ui", names)
        payload = json.loads(_text(by_id[3]))
        self.assertEqual(payload["devices"], [])
        self.assertIn("DUOPLUS_API_KEY", payload["problem"])

    def test_unbuned_mcp_inspect_and_extract(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            fixture = _bun_pe_fixture(b'// @bun\nconsole.log("unbuned");\n')
            (root / "sample.exe").write_bytes(fixture)
            requests = [
                {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2024-11-05"}},
                {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
                {"jsonrpc": "2.0", "id": 3, "method": "tools/call",
                 "params": {"name": "unbuned_inspect", "arguments": {"path": "sample.exe"}}},
                {"jsonrpc": "2.0", "id": 4, "method": "tools/call",
                 "params": {"name": "unbuned_extract",
                            "arguments": {"path": "sample.exe", "output": "out", "modules": True}}},
                {"jsonrpc": "2.0", "id": 5, "method": "tools/call",
                 "params": {"name": "unbuned_lift",
                            "arguments": {"path": "sample.exe", "output": "lifted"}}},
            ]
            proc, by_id = _run_mcp(MCP / "unbuned_mcp.py", requests, env={"REVERSE_INPUT_ROOT": directory})
            self.assertEqual(proc.returncode, 0, proc.stderr)
            names = [tool["name"] for tool in by_id[2]["result"]["tools"]]
            self.assertIn("unbuned_inspect", names)
            self.assertIn("unbuned_extract", names)
            self.assertIn("unbuned_lift", names)
            inspect = json.loads(_text(by_id[3]))
            self.assertEqual(inspect["kind"], "bun_bundle")
            self.assertEqual(inspect["manifest"]["module_count"], 1)
            extracted = json.loads(_text(by_id[4]))
            self.assertEqual(extracted["exit_code"], 0)
            self.assertIn("sample.js", extracted["files"])
            self.assertTrue((root / "out" / "sample.js").is_file())
            lifted = json.loads(_text(by_id[5]))
            self.assertEqual(lifted["exit_code"], 0)

    def test_karyo_mcp_language_and_trace_tools(self):
        karyo_python = shutil.which("python3.12") or sys.executable
        karyo_home = next(
            (candidate for candidate in (
                STACK.parents[2] / "gate" / "karyo",
                STACK / "engines" / "karyo",
            ) if (candidate / "python" / "karyo").is_dir()),
            None,
        )
        self.assertIsNotNone(karyo_home, "Karyo checkout not found; init submodules")
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            sample = FIXTURES / "test.exe"
            self.assertTrue(sample.is_file())
            requests = [
                {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2024-11-05"}},
                {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
                {"jsonrpc": "2.0", "id": 3, "method": "tools/call",
                 "params": {"name": "karyo_language", "arguments": {"path": "test.exe"}}},
                {"jsonrpc": "2.0", "id": 4, "method": "tools/call",
                 "params": {"name": "karyo_trace_cfg",
                            "arguments": {"path": "test.exe",
                                          "executed_pcs": ["0x140001000", "0x140001004", "0x140001008"]}}},
            ]
            proc, by_id = _run_mcp(
                MCP / "karyo_mcp.py",
                requests,
                env={
                    "KARYO_HOME": str(karyo_home),
                    "KARYO_INPUT_ROOT": str(FIXTURES),
                    "KARYO_MCP_WORKSPACE": directory,
                    "REVERSE_PYTHON": karyo_python,
                },
                python=karyo_python,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            names = [tool["name"] for tool in by_id[2]["result"]["tools"]]
            self.assertIn("karyo_language", names)
            self.assertIn("karyo_trace_cfg", names)
            self.assertFalse(by_id[3]["result"]["isError"], _text(by_id[3]))
            report = json.loads(_text(by_id[3]))
            self.assertIn("binary", report)
            self.assertIn("regions", report)
            self.assertFalse(by_id[4]["result"]["isError"], _text(by_id[4]))
            cfg = json.loads(_text(by_id[4]))
            self.assertEqual(cfg["entry"], "0x140001000")
            self.assertGreaterEqual(cfg["block_count"], 1)


if __name__ == "__main__":
    unittest.main()
