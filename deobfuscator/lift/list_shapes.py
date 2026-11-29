"""Print canonical snippet shapes with counts, to drive the shape table."""
import json
import os
import sys
from collections import Counter

HERE = os.path.dirname(os.path.abspath(__file__))
DEOB = os.path.dirname(HERE)
ROOT = os.path.dirname(DEOB)
sys.path.insert(0, HERE)
sys.path.insert(0, DEOB)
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

    counts = Counter()
    sigs = {}
    chunks_total = 0
    for path, proto in protos:
        instrs = proto.get(1)
        if not isinstance(instrs, dict):
            continue
        chunks = ir.chunk_prototype(instrs, handlers)
        chunks_total += len(chunks)
        for ch in chunks:
            for k, raw in enumerate(ch.vsnips):
                norm = ir.normalize(raw)
                can = ir.canonical(norm)
                counts[can] += 1
                sigs.setdefault(can, set()).add(
                    tuple((f, type(ch.entries[k].get(f)).__name__) for f in ir.fields_used(norm))
                )

    print(f"chunks={chunks_total} canonical shapes={len(counts)}")
    for can, n in counts.most_common():
        sig = " | ".join(str(sorted(s)) for s in sorted(sigs[can], key=str))
        print(f"x{n:<5} {can}")
        if len(sigs[can]) > 1:
            print(f"        {sig}")


if __name__ == "__main__":
    main()
