#!/usr/bin/env python3
"""Trusted audit fixture: reads only the stopped artifact and emits one strict JSON object."""

from __future__ import annotations

import json
import sys
from pathlib import Path

artifact = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
target = sys.argv[2]
source = artifact["source"]
if f"theorem {target}" not in source and f"lemma {target}" not in source:
    raise SystemExit(2)
axioms = ["sorryAx"] if "sorry" in source else []
sys.stdout.write(json.dumps({"target_declaration": target, "transitive_axioms": axioms}))
