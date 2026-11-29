"""Stage 5b: test two readings of the instruction stream.

Reading A: one dispatcher entry per instruction (fused bodies replay following
           instructions that are themselves formed ops).
Reading B: an entry with label L is a chunk head whose handler body is a K-snippet
           fused sequence; the following K-1 entries only carry operands.

A must leave room for every entry as an independent op; B must partition each
prototype exactly and the filler entries must not look like chunk heads.
"""
import json
import os
import re
import sys
from collections import Counter

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import binread

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OPCODES = os.path.join(ROOT, "out", "dispatch", "opcodes.json")
SPLIT = re.compile(r"d=d\+o;e=n\[d\];")


def collect(proto, out):
    out.append(proto)
    kids = proto.get(2)
    if isinstance(kids, dict):
        for kid in kids.values():
            if isinstance(kid, dict):
                collect(kid, out)


def main():
    rows = json.load(open(OPCODES, encoding="utf-8"))
    handlers = {r["value"]: SPLIT.split(r["body"]) for r in rows}

    dump = binread.load(os.path.join(ROOT, "out", "unpacked", "protos.bin"))
    protos = []
    collect(dump["root"], protos)

    print(f"{'proto':>6} {'entries':>8} {'chunks':>7} {'covered':>8} {'exact':>6} {'filler_labels':>20}")
    total_bad = 0
    filler = Counter()
    for pi, proto in enumerate(protos):
        instrs = proto.get(1)
        if not isinstance(instrs, dict):
            continue
        idxs = sorted(instrs)
        pos = {k: j for j, k in enumerate(idxs)}
        i = 0
        chunks = 0
        covered = 0
        ok = True
        labels_consumed = Counter()
        while i < len(idxs):
            ins = instrs[idxs[i]]
            label = ins.get(1)
            frags = handlers.get(label)
            if frags is None:
                ok = False
                break
            k = len(frags)
            if i + k > len(idxs):
                ok = False
                break
            for j in range(i + 1, i + k):
                fl = instrs[idxs[j]].get(1)
                filler[fl] += 1
                labels_consumed[fl] += 1
            chunks += 1
            covered += k
            i += k
        exact = "yes" if (ok and covered == len(idxs)) else "NO"
        if exact == "NO":
            total_bad += 1
        print(f"{pi:>6} {len(idxs):>8} {chunks:>7} {covered:>8} {exact:>6} "
              f"{str(sorted(labels_consumed.items())[:4]):>20}")

    print(f"\nprototypes that did not partition exactly: {total_bad}")
    print(f"label values on operand-carrying entries: {dict(sorted(filler.items()))}")


if __name__ == "__main__":
    main()
