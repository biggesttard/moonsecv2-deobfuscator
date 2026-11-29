"""Stage 5: validate the fused-handler model against the real instruction stream.

Model: a dispatcher case body for label L is a concatenation of per-instruction
snippets separated by `d=d+o;e=n[d];`. The first snippet belongs to the
instruction that dispatched to L; snippet k belongs to the k-th instruction after
it. This implies, for every instruction i in every prototype:

  * snippet k's field references exist in instruction i+k, and
  * snippet k equals the first snippet of instruction i+k's own label.

Both are checked here. If they hold everywhere, each instruction can be lifted
from the first snippet of its own label alone.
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
OUTDIR = os.path.join(ROOT, "out", "dispatch")
SPLIT = re.compile(r"d=d\+o;e=n\[d\];")
DECL = re.compile(r"^(?:local\s+[A-Za-z_][A-Za-z0-9_]*(?:\s*,\s*[A-Za-z_][A-Za-z0-9_]*)*\s*;?\s*)+")


def normalize(frag):
    frag = DECL.sub("", frag.strip())
    frag = re.sub(r"\s+", " ", frag)
    # A trailing `break` only terminates the dispatcher arm; it is not part of
    # the instruction's semantics.
    frag = re.sub(r"\s*;?\s*break\s*;?$", "", frag).strip()
    frag = re.sub(r"\be\[(\d+)\]", "F\\1", frag)
    frag = re.sub(r"\bl\[F(\d+)\]", "R\\1", frag)
    return frag.strip()


def fields_used(frag):
    return {int(m) for m in re.findall(r"\be\[(\d+)\]", frag)}


def split_frags(body):
    return [p for p in SPLIT.split(body)]


def collect(proto, out):
    out.append(proto)
    kids = proto.get(2)
    if isinstance(kids, dict):
        for kid in kids.values():
            if isinstance(kid, dict):
                collect(kid, out)


def main():
    with open(OPCODES, encoding="utf-8") as fh:
        rows = json.load(fh)
    handlers = {r["value"]: split_frags(r["body"]) for r in rows}

    dump = binread.load(os.path.join(ROOT, "out", "unpacked", "protos.bin"))
    protos = []
    collect(dump["root"], protos)

    field_mismatch = 0
    shape_mismatch = 0
    checked_frags = 0
    missing_label = Counter()
    mismatch_samples = []
    overrun = 0

    for pi, proto in enumerate(protos):
        instrs = proto.get(1)
        if not isinstance(instrs, dict):
            continue
        idxs = sorted(instrs)
        pos = {k: j for j, k in enumerate(idxs)}
        for i in idxs:
            ins = instrs[i]
            label = ins.get(1)
            frags = handlers.get(label)
            if frags is None:
                missing_label[label] += 1
                continue
            for k, frag in enumerate(frags):
                j = pos[i] + k
                if j >= len(idxs):
                    overrun += 1
                    break
                nxt = instrs[idxs[j]]
                checked_frags += 1
                need = fields_used(frag)
                have = {f for f in nxt if f != 1}
                if not need <= have:
                    field_mismatch += 1
                    if len(mismatch_samples) < 12:
                        mismatch_samples.append(("field", pi, i, k, sorted(need), sorted(have), frag[:110]))
                    continue
                nlabel = nxt.get(1)
                nfrags = handlers.get(nlabel)
                if nfrags and k > 0 and normalize(frags[k]) != normalize(nfrags[0]):
                    shape_mismatch += 1
                    if len(mismatch_samples) < 12:
                        mismatch_samples.append(("shape", pi, i, k, normalize(frags[k])[:90],
                                                 normalize(nfrags[0])[:90], label, nlabel))

    print(f"prototypes={len(protos)} checked_snippets={checked_frags}")
    print(f"field mismatches={field_mismatch}  shape mismatches={shape_mismatch}  overrun={overrun}")
    print(f"labels without handler: {dict(missing_label)}")
    for s in mismatch_samples:
        print("  ", s)

    with open(os.path.join(OUTDIR, "fusion_check.json"), "w", encoding="utf-8") as fh:
        json.dump({"field_mismatch": field_mismatch, "shape_mismatch": shape_mismatch,
                   "checked": checked_frags, "missing": dict(missing_label),
                   "samples": mismatch_samples}, fh, indent=1)


if __name__ == "__main__":
    main()
