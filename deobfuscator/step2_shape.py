"""Stage 1b: characterize the decoded instruction encoding.

Reports, per opcode label: how many instructions carry it, which fields they
populate, and the operand value types. This is what the dispatch map has to line
up with, so it is measured before any handler translation.
"""
import os
import sys
from collections import Counter, defaultdict

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import binread

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def collect(proto, path, out):
    out.append((path, proto))
    kids = proto.get(2)
    if isinstance(kids, dict):
        for i in sorted(kids, key=str):
            kid = kids[i]
            if isinstance(kid, dict):
                collect(kid, path + [i], out)


def main():
    d = binread.load(os.path.join(ROOT, "out", "unpacked", "protos.bin"))
    root = d["root"]
    protos = []
    collect(root, [], protos)
    print(f"prototypes: {len(protos)}")

    per_op = defaultdict(Counter)      # opcode -> field-key signature counter
    op_count = Counter()
    consts = Counter()
    total = 0
    for path, p in protos:
        instrs = p.get(1)
        if not isinstance(instrs, dict):
            print(f"proto {path}: field1 is {type(instrs).__name__}")
            continue
        for i, ins in instrs.items():
            if not isinstance(ins, dict):
                print(f"proto {path} instr {i}: not a table ({ins!r})")
                continue
            total += 1
            op = ins.get(1)
            op_count[op] += 1
            sig = tuple(sorted(k for k in ins if k != 1))
            per_op[op][sig] += 1
            for k, v in ins.items():
                if k != 1:
                    consts[type(v).__name__] += 1
    print(f"total instructions: {total}")
    print(f"distinct opcode labels: {len(op_count)}")
    print(f"label range: {min(op_count)} .. {max(op_count)}")
    print(f"operand value types: {dict(consts)}")
    print("\nlabel  count  field-signatures")
    for op in sorted(op_count, key=lambda x: (str(type(x)), x)):
        sigs = ", ".join(f"{s}x{n}" for s, n in per_op[op].most_common(3))
        print(f"{op!r:>6} {op_count[op]:>6}  {sigs}")

    print("\nprototype field sets:")
    for path, p in protos:
        print(f"  path={path} keys={sorted(p.keys(), key=str)} n_instr="
              f"{len(p.get(1)) if isinstance(p.get(1), dict) else '?'}")


if __name__ == "__main__":
    main()
