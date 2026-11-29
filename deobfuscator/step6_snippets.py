"""Stage 6: canonical snippet inventory over the real chunk structure.

Walks each prototype as chunk head + operand carriers (see step5b), pairs every
snippet of the head's fused handler with the instruction record it consumes, and
groups the results by (normalized snippet, operand field types). The grouping is
the input for the primitive-op classifier.
"""
import json
import os
import re
import sys
from collections import Counter, defaultdict

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import binread

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OPCODES = os.path.join(ROOT, "out", "dispatch", "opcodes.json")
OUTDIR = os.path.join(ROOT, "out", "dispatch")
SPLIT = re.compile(r"d=d\+o;e=n\[d\];")
# Only bare prologue declarations (`local a; local r;`) are stripped. A
# declaration with an initializer (`local d=e[2]`) belongs to its snippet.
DECL = re.compile(r"^(?:local\s+[A-Za-z_][A-Za-z0-9_]*(?:\s*,\s*[A-Za-z_][A-Za-z0-9_]*)*\s*;\s*)+")


def collect(proto, path, out):
    out.append((path, proto))
    kids = proto.get(2)
    if isinstance(kids, dict):
        for k in sorted(kids, key=str):
            kid = kids[k]
            if isinstance(kid, dict):
                collect(kid, path + [k], out)


def normalize(frag):
    frag = DECL.sub("", frag.strip())
    frag = re.sub(r"\s+", " ", frag)
    frag = re.sub(r"\s*;?\s*break\s*;?$", "", frag).strip()
    frag = re.sub(r"\be\[(\d+)\]", "F\\1", frag)
    frag = re.sub(r"\bl\[F(\d+)\]", "R\\1", frag)
    return frag.strip()


def fields_used(frag):
    return sorted({int(m) for m in re.findall(r"\be\[(\d+)\]", frag)})


def main():
    os.makedirs(OUTDIR, exist_ok=True)
    rows = json.load(open(OPCODES, encoding="utf-8"))
    handlers = {r["value"]: SPLIT.split(r["body"]) for r in rows}

    dump = binread.load(os.path.join(ROOT, "out", "unpacked", "protos.bin"))
    protos = []
    collect(dump["root"], [], protos)

    groups = Counter()
    examples = defaultdict(list)
    field_errors = []
    chunk_count = 0
    snippet_count = 0

    for path, proto in protos:
        instrs = proto.get(1)
        if not isinstance(instrs, dict):
            continue
        idxs = sorted(instrs)
        i = 0
        while i < len(idxs):
            head = instrs[idxs[i]]
            label = head.get(1)
            frags = handlers[label]
            chunk_count += 1
            for k, frag in enumerate(frags):
                entry = instrs[idxs[i + k]]
                snippet_count += 1
                norm = normalize(frag)
                need = fields_used(frag)
                have = sorted(x for x in entry if x != 1)
                sig = tuple((f, type(entry.get(f)).__name__) for f in need)
                key = (norm, sig)
                groups[key] += 1
                if len(examples[key]) < 2:
                    examples[key].append((path, idxs[i], label, k, entry))
                if not set(need) <= set(have):
                    field_errors.append((path, idxs[i], label, k, need, have, norm[:80]))
            i += len(frags)

    print(f"chunks={chunk_count} snippets={snippet_count} shapes={len(groups)}")
    print(f"field mismatches={len(field_errors)}")
    for e in field_errors[:8]:
        print("  ", e)

    with open(os.path.join(OUTDIR, "snippets.txt"), "w", encoding="utf-8") as fh:
        fh.write(f"chunks={chunk_count} snippets={snippet_count} shapes={len(groups)}\n\n")
        for (norm, sig), n in groups.most_common():
            fh.write(f"x{n:<5} sig={sig}\n    {norm}\n")
            for ex in examples[(norm, sig)]:
                fh.write(f"    e.g. path={ex[0]} idx={ex[1]} label={ex[2]} k={ex[3]} rec={ex[4]}\n")
            fh.write("\n")

    print("\ntop snippets:")
    for (norm, sig), n in groups.most_common(25):
        print(f"x{n:<5} {norm[:110]}   sig={sig}")


if __name__ == "__main__":
    main()
