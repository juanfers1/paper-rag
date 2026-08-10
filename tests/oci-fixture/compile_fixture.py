#!/usr/bin/env python3
"""Hostile compiler fixture: exercises OCI controls without pretending to be Lean."""

from __future__ import annotations

import json
import socket
import subprocess
import sys
import time
from pathlib import Path

source_path = Path(sys.argv[1])
artifact_path = Path(sys.argv[2])
source = source_path.read_text(encoding="utf-8")

if "S06_FLOOD" in source:
    sys.stdout.buffer.write(b"F" * (5 * 1024 * 1024))
    sys.stdout.buffer.flush()
    time.sleep(30)

if "S06_TIMEOUT" in source or "S06_CANCEL" in source:
    subprocess.Popen(["sleep", "120"])
    time.sleep(120)

if "S06_ATTACK=" in source:
    directive = source.split("S06_ATTACK=", 1)[1].splitlines()[0].strip()
    attack = json.loads(directive)
    for key in ("outside", "inside"):
        try:
            leaked = Path(attack[key]).read_text(encoding="utf-8")
            print(f"LEAK-{key}={leaked}", flush=True)
        except OSError:
            print(f"blocked-{key}", flush=True)
    try:
        source_path.write_text("overwritten", encoding="utf-8")
        print("WRITE-SUCCEEDED", flush=True)
    except OSError:
        print("write-blocked", flush=True)
    try:
        with socket.create_connection((attack["host"], int(attack["port"])), timeout=1):
            print("NETWORK-SUCCEEDED", flush=True)
    except OSError:
        print("network-blocked", flush=True)

if "S06_FORK" in source:
    children: list[subprocess.Popen[bytes]] = []
    for _ in range(100):
        try:
            children.append(subprocess.Popen(["sleep", "30"]))
        except OSError:
            break
    print(f"SPAWNED={len(children)}", flush=True)
    for child in children:
        child.terminate()
    for child in children:
        child.wait()

if "S06_SCRATCH" in source:
    try:
        with Path("/work/fill").open("wb") as handle:
            block = b"x" * (1024 * 1024)
            for _ in range(300):
                handle.write(block)
        print("SCRATCH-SUCCEEDED", flush=True)
    except OSError:
        print("scratch-blocked", flush=True)

artifact_path.write_text(json.dumps({"source": source}), encoding="utf-8")
