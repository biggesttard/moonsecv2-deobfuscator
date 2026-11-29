"""Readability metrics for the lifted output.

Numbers only, so improvements are measurable instead of asserted: size, how many
locals still carry a raw VM register name (`r<k>`), leftover artefacts, and the
IR size it was lifted from.
"""
import json
import os
import re
import sys
from collections import Counter

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
PATH = os.path.join(ROOT, "out", "deobfuscated", "lifted.lua")

REG_RE = re.compile(r"\b[rv]\d+(?:_\d+)?\b")
IDENT_RE = re.compile(r"\b[A-Za-z_]\w*\b")


def main():
    with open(PATH, encoding="ascii") as fh:
        lines = fh.read().split("\n")
    statements = 0
    depth = 0
    max_depth = 0
    raw_regs = Counter()
    idents = Counter()
    envc = 0
    unstructured = 0
    comments = 0
    for ln in lines:
        s = ln.strip()
        if not s:
            continue
        if s.startswith("--"):
            comments += 1
            continue
        if re.match(r"^(local )?function |^if .* then$|^for .* do$|^while .* do$", s):
            depth += 1
            max_depth = max(max_depth, depth)
            continue
        if s in ("end", "end)") or s.startswith("elseif "):
            if s in ("end", "end)"):
                depth = max(0, depth - 1)
            continue
        statements += 1
        envc += ln.count("_ENV.")
        unstructured += ln.count("_pc ==")
        for m in REG_RE.finditer(ln):
            raw_regs[m.group(0)] += 1
        for m in IDENT_RE.finditer(ln):
            idents[m.group(0)] += 1

    idx = os.path.join(ROOT, "out", "ir", "index.json")
    ir_ops = prototypes = None
    if os.path.exists(idx):
        ir = json.load(open(idx, encoding="utf-8"))
        ir_ops = sum(len(p["ops"]) for p in ir["prototypes"])
        prototypes = len(ir["prototypes"])

    print(f"lines                  {len(lines)}")
    print(f"statements             {statements}")
    print(f"max nesting            {max_depth}")
    print(f"identifiers            {len(idents)} distinct")
    print(f"raw register names     {len(raw_regs)} distinct, {sum(raw_regs.values())} uses")
    print(f"_ENV. uses             {envc}")
    print(f"comments               {comments}")
    print(f"pc-machine blocks      {unstructured}")
    if prototypes:
        print(f"IR source              {prototypes} prototypes / {ir_ops} ops "
              f"-> {statements} statements ({statements / ir_ops:.2f} per op)")


if __name__ == "__main__":
    main()
