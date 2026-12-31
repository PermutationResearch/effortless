#!/usr/bin/env python3
"""Find and summarize BUNAOT01 (Bun AOT) headers in raw binaries/containers.

The IDA loader at https://github.com/19h/ida-bun-aot-loader parses the full
format. This dependency-free scanner is for fast triage: locate the BUNAOT01
header, report format/architecture and validate the fixed header bounds.
"""
import argparse
import json
import struct
import sys

MAGIC = b"BUNAOT01"
ARCH = {0: "arm64", 1: "x86_64"}
SECTIONS = [
    "Functions", "FunctionStarts", "CodeGranules", "InnerEntries", "Frames",
    "FrameMaps", "ClosureWords", "Positions", "FaultSites", "SideTables",
    "SharedCodeCopies", "Strings", "LongStrings", "Text", "Identifiers",
    "StringConstants", "NamesOfSites", "StringHeaders", "RegExps",
    "RegExpHashes", "RegExpDetails", "WebAssemblyDirectory", "ProgramTables",
    "StubAddresses", "StubReturnSites", "MethodTable", "SlotHandlers",
    "InlinedStrings",
]


def _u32(data, off):
    return struct.unpack_from("<I", data, off)[0]


def _u64(data, off):
    return struct.unpack_from("<Q", data, off)[0]


def parse_header(data, offset=0):
    """Parse the fixed 388-byte BUNAOT01 header at offset."""
    if len(data) - offset < 388:
        raise ValueError("header truncated (%d bytes available)" % (len(data) - offset))
    if data[offset:offset + 8] != MAGIC:
        raise ValueError("missing BUNAOT01 magic")
    version = _u32(data, offset + 72)
    arch = data[offset + 90]
    size = _u64(data, offset + 32)
    code_off = _u64(data, offset + 40)
    code_size = _u64(data, offset + 48)
    exec_size = _u64(data, offset + 64)
    errors = []
    if version < 6 or version > 10:
        errors.append("unsupported format version %d" % version)
    if arch not in ARCH:
        errors.append("unknown architecture %d" % arch)
    if size > len(data) - offset:
        errors.append("image size %d exceeds container bytes %d" % (size, len(data) - offset))
    if code_off > size:
        errors.append("codeOffset %d exceeds image size %d" % (code_off, size))
    if exec_size > code_size:
        errors.append("executableSize %d exceeds codeSize %d" % (exec_size, code_size))
    sections = []
    last_end = 0
    for i, name in enumerate(SECTIONS):
        so, ss = struct.unpack_from("<II", data, offset + 112 + 8 * i)
        if ss == 0:
            continue
        if so < last_end or so + ss > code_off:
            errors.append("section %s is out of place" % name)
        last_end = max(last_end, so + ss)
        sections.append({"index": i, "name": name, "offset": so, "size": ss})
    return {
        "offset": offset,
        "valid": not errors,
        "errors": errors,
        "format_version": version,
        "architecture": ARCH.get(arch, "unknown"),
        "size": size,
        "code_offset": code_off,
        "code_size": code_size,
        "executable_size": exec_size,
        "address": _u64(data, offset + 56),
        "function_count": _u32(data, offset + 336),
        "functions_end": _u32(data, offset + 344),
        "shared_code_size": _u32(data, offset + 352),
        "flags": _u32(data, offset + 384),
        "is_obfuscated": bool(_u32(data, offset + 384) & 1),
        "sections": sections,
    }


def scan(data):
    """Return every BUNAOT01 header found in data."""
    found = []
    pos = 0
    while True:
        pos = data.find(MAGIC, pos)
        if pos < 0:
            break
        try:
            found.append(parse_header(data, pos))
        except ValueError as exc:
            found.append({"offset": pos, "valid": False, "errors": [str(exc)]})
        pos += 1
    return found


def main(argv=None):
    ap = argparse.ArgumentParser(description="Scan a file for BUNAOT01 headers")
    ap.add_argument("file")
    args = ap.parse_args(argv)
    with open(args.file, "rb") as f:
        data = f.read()
    hits = scan(data)
    if not hits:
        print("no BUNAOT01 header found", file=sys.stderr)
        return 1
    print(json.dumps(hits, indent=2))
    return 0 if any(h.get("valid") for h in hits) else 1


if __name__ == "__main__":
    raise SystemExit(main())
