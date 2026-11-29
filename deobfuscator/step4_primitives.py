"""Stage 4: decompose the fused handlers into primitive operations.

Each dispatcher case body is a concatenation of per-instruction snippets
separated by `d=d+o;e=n[d];` (advance pc, fetch next instruction). Splitting on
that boundary and normalizing the field indices exposes the primitive op
vocabulary the payload is built from.
"""
import json
import os
import re
import sys
from collections import Counter, defaultdict

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OPCODES = os.path.join(ROOT, "out", "dispatch", "opcodes.json")
OUTDIR = os.path.join(ROOT, "out", "dispatch")

SPLIT = re.compile(r"d=d\+o;e=n\[d\];")


def normalize(frag):
    """Abstract field indices so equal shapes group together."""
    frag = re.sub(r"\s+", " ", frag.strip())
    frag = re.sub(r"\be\[(\d+)\]", "F\\1", frag)
    frag = re.sub(r"\bl\[F(\d+)\]", "R\\1", frag)
    return frag


def fields_used(frag):
    return sorted({int(m) for m in re.findall(r"\be\[(\d+)\]", frag)})


def main():
    with open(OPCODES, encoding="utf-8") as fh:
        rows = json.load(fh)

    shapes = Counter()
    shape_examples = defaultdict(list)
    total_frags = 0
    for r in rows:
        body = r["body"]
        parts = SPLIT.split(body)
        total_frags += len(parts)
        for idx, part in enumerate(parts):
            norm = normalize(part)
            shapes[norm] += 1
            if len(shape_examples[norm]) < 3:
                shape_examples[norm].append((r["value"], idx, part.strip()[:160]))

    print(f"used opcodes: {len(rows)}")
    print(f"primitive fragments: {total_frags}")
    print(f"distinct primitive shapes: {len(shapes)}")
    print()
    for shape, n in shapes.most_common():
        ex = shape_examples[shape][0][2]
        print(f"x{n:<4} {shape[:150]}")

    with open(os.path.join(OUTDIR, "primitives.txt"), "w", encoding="utf-8") as fh:
        fh.write(f"used opcodes: {len(rows)}\nprimitive fragments: {total_frags}\n"
                 f"distinct shapes: {len(shapes)}\n\n")
        for shape, n in shapes.most_common():
            fh.write(f"=== x{n}  fields={fields_used(shape) if 'e[' in shape else []}\n{shape}\n")
            for opv, idx, ex in shape_examples[shape]:
                fh.write(f"    op {opv}[{idx}]: {ex}\n")
            fh.write("\n")


if __name__ == "__main__":
    main()
