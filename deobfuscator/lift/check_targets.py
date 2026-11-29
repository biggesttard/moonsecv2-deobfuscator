"""Diagnostic: explain IR branch targets that do not land on a chunk head.

Every jump in the payload sets the pc to an entry index, and the dispatcher then
reads `n[pc]`, so a target must be a chunk head. A miss means either the chunk
walk is misaligned (a handler consumes a different number of entries than the
table assumes) or the shape of the branching snippet was misread.
"""
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
DEOB = os.path.dirname(HERE)
ROOT = os.path.dirname(DEOB)
sys.path.insert(0, DEOB)
import binread  # noqa: E402


def collect(proto, path, out):
    out.append((path, proto))
    kids = proto.get(2)
    if isinstance(kids, dict):
        for k in sorted(kids, key=str):
            kid = kids[k]
            if isinstance(kid, dict):
                collect(kid, path + [k], out)


def main():
    idx = json.load(open(os.path.join(ROOT, "out", "ir", "index.json"), encoding="utf-8"))
    dump = binread.load(os.path.join(ROOT, "out", "unpacked", "protos.bin"))
    protos = []
    collect(dump["root"], [], protos)

    shown = 0
    total = 0
    for info in idx["prototypes"]:
        bad = [op for op in info["ops"] if "bad_target" in op]
        total += len(bad)
        if not bad or shown >= 5:
            continue
        instrs = protos[info["index"]][1].get(1)
        heads = {int(k): v for k, v in info["pc_map"].items()}
        print(f"--- proto {info['index']} ({len(bad)} bad targets, "
              f"{len(instrs)} entries, {len(heads)} chunks)")
        for op in bad[:3]:
            t = op["bad_target"]
            lo = max(1, min(heads) if heads else 1)
            near = [p for p in sorted(heads) if abs(p - t) <= 6]
            print(f"  op ir#{op['pc']} {op['op']}{op['args']} target={t} "
                  f"rec={instrs.get(t)} nearest heads={near}")
            for pc in range(max(1, t - 3), min(t + 3, len(instrs)) + 1):
                rec = instrs.get(pc)
                lab = rec.get(1) if rec else None
                print(f"      pc={pc:<5d} head={'Y' if pc in heads else '.'} label={lab} rec={rec}")
        shown += 1
    print(f"\ntotal bad targets: {total}")


if __name__ == "__main__":
    main()
