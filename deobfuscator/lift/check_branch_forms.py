"""Derive the branch convention for FORLOOP / TFORCALL from the payload itself.

For every such op we know the entry record it consumed, the chunk it belongs to,
its snippet index k and the chunk span. The dispatcher adds one to the pc after
every arm, and an arm may skip one extra entry with `d=d+k`, so the candidate
resume points are small sets; the real one is the candidate that is actually a
chunk head (and, for the taken path, that the stored target is a valid entry).
"""
import json
import os
import sys
from collections import Counter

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
    index = json.load(open(os.path.join(ROOT, "out", "ir", "index.json"), encoding="utf-8"))

    tally = Counter()
    for info in index["prototypes"]:
        proto = protos[info["index"]][1]
        instrs = proto.get(1)
        heads = set(int(k) for k in info["pc_map"])
        chunks = ir.chunk_prototype(instrs, handlers)
        for ch in chunks:
            span = len(ch.entries)
            for k, raw in enumerate(ch.vsnips):
                norm = ir.normalize(raw)
                key = ir.canonical(norm)
                if not (key.startswith(("local n=F2;local", "local \\S+=F2;local n=l[o+2]"))
                        or "k=l[$T+2];if(k>0)" in key or "l[$T+2];if($T>0)" in key):
                    if "k=l[" not in key and "l[o+2]" not in key:
                        continue
                rec = ch.entries[k]
                t = rec.get(3)
                cand_t = [c for c in (t, t + 1) if c in heads]
                base = ch.start + k
                cand_f = [c for c in (base + 1, base + 2, ch.start + span, ch.start + span + 1)
                          if c in heads]
                tally[f"k={k}/{span} target_ok={bool(cand_t)}"] += 1
                print(f"proto {info['index']:2d} label {ch.label:<4d} chunk {ch.start:<5d} "
                      f"span {span:<3d} k {k:<2d} e[3]={t} t+1_in_heads={t + 1 in heads} "
                      f"e3_in_heads={t in heads} fall_candidates={cand_f}")

    print()
    for key, n in tally.most_common():
        print(f"{n:4d}  {key}")


if __name__ == "__main__":
    main()
