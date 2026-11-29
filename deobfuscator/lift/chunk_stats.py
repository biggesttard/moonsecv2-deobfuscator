"""Chunk statistics per dispatcher label.

`out/dispatch/opcodes.json` counts *entries* carrying a label, and most entries in
the payload are operand carriers whose label field is 0 and which are never
dispatched. This reports the real dispatch frequency: chunk heads per label, the
number of snippets each fused body executes, and the span distribution.
"""
import json
import os
import sys
from collections import Counter, defaultdict

HERE = os.path.dirname(os.path.abspath(__file__))
DEOB = os.path.dirname(HERE)
ROOT = os.path.dirname(DEOB)
sys.path.insert(0, DEOB)
sys.path.insert(0, HERE)
import binread  # noqa: E402
import ir  # noqa: E402


def collect(proto, path, out):
    out.append((path, proto))
    kids = proto.get(2)
    if isinstance(kids, dict):
        for k in sorted(kids, key=str):
            kid = kids[k]
            if isinstance(kid, dict):
                collect(kid, path + [k], out)


def main():
    handlers = ir.load_handlers(os.path.join(ROOT, "out", "dispatch", "opcodes.json"))
    dump = binread.load(os.path.join(ROOT, "out", "unpacked", "protos.bin"))
    protos = []
    collect(dump["root"], [], protos)

    heads = Counter()
    spans = defaultdict(Counter)
    entries = Counter()
    total_entries = 0
    total_heads = 0
    for path, proto in protos:
        instrs = proto.get(1)
        if not isinstance(instrs, dict):
            continue
        for rec in instrs.values():
            entries[rec.get(1)] += 1
            total_entries += 1
        for ch in ir.chunk_prototype(instrs, handlers):
            heads[ch.label] += 1
            spans[ch.label][len(ch.entries)] += 1
            total_heads += 1

    lines = [f"entries={total_entries} chunks={total_heads} distinct labels={len(heads)}", "",
             "label  chunks  entries  spans"]
    for label, n in heads.most_common():
        span_desc = ",".join(f"{s}x{c}" for s, c in sorted(spans[label].items()))
        lines.append(f"{label:>5}  {n:>6}  {entries[label]:>7}  {span_desc}")
    text = "\n".join(lines) + "\n"
    out = os.path.join(ROOT, "out", "dispatch", "label_usage.txt")
    with open(out, "w", encoding="utf-8") as fh:
        fh.write(text)
    print(f"chunks={total_heads} entries={total_entries} labels={len(heads)}")
    print("top dispatched labels:", heads.most_common(8))
    print(f"wrote {os.path.relpath(out, ROOT)}")


if __name__ == "__main__":
    main()
