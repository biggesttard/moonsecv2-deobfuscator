"""Check 4 -- register sanity.

Register slots are the R-role operands of every op (see ir_common.ROLES), the
`self+1` slot a SELF writes, and the `REG` upvalue descriptors of CLOSURE.

Two independent bounds are applied to every register operand:

  1. absolute: a non-negative integer within the Luau register limit (255);
  2. per prototype: no larger than the highest slot that prototype ever *writes*
     (destination position of a store-like op, or the self slot of a SELF).  A slot
     above that bound can never hold a value, so the operand cannot be a register --
     this is what catches a constant recorded in a register-role slot.

The script also prints the register window used by each prototype (max slot,
distinct slots) and the global slot histogram.

Exit status 0 when no register operand violates either bound.
"""
import collections
import sys

import ir_common as C

LIMIT = 255

DEST_POS = {
    "MOVE": 0, "LOADK": 0, "BOOL": 0, "BOOL_SKIP": 0, "NEWTABLE": 0,
    "GETFIELD": 0, "GETIDX": 0, "GETGLOBAL": 0, "GETUPVAL": 0,
    "ADD": 0, "SUB": 0, "MUL": 0, "DIV": 0, "MOD": 0, "POW": 0,
    "ADDK": 0, "SUBK": 0, "MULK": 0, "DIVK": 0, "MODK": 0, "POWK": 0,
    "NOT": 0, "LEN": 0, "CONCAT": 0, "CLOSURE": 0,
}


def written_slots(proto):
    slots = set()
    for op in proto["ops"]:
        pos = DEST_POS.get(op["op"])
        if pos is not None and pos < len(op["args"]):
            v = op["args"][pos]
            if isinstance(v, int) and not isinstance(v, bool) and 0 <= v <= LIMIT:
                slots.add(v)
        if op["op"] == "SELF":
            slots.add(op["args"][0] + 1)
    return slots


def register_operands(op):
    """[(label, value)] for the register slots of one IR op."""
    name = op["op"]
    a = op["args"]
    out = []
    if name == "RETURN":                 # RETURN N [A...]
        for i, v in enumerate(a[1:], start=1):
            out.append((f"arg{i}", v))
        return out
    for i, role in enumerate(C.ROLES.get(name, "")):
        if i >= len(a):
            break
        if role == "R":
            out.append((f"A{i}", a[i]))
    if name == "SELF":
        out.append(("self+1", a[0] + 1))
    return out


def main():
    protos = C.load_index()
    hist = collections.Counter()
    violations = []
    rows = []
    for p in protos:
        bound = max(written_slots(p) or {0})
        used = set()
        n_reg_ops = 0
        for i, op in enumerate(p["ops"]):
            regs = register_operands(op)
            if regs:
                n_reg_ops += 1
            for lab, v in regs:
                if not isinstance(v, int) or isinstance(v, bool):
                    violations.append((p["index"], i, op, lab, v,
                                       "not an integer slot"))
                    continue
                if v < 0 or v > LIMIT:
                    violations.append((p["index"], i, op, lab, v,
                                       f"outside 0..{LIMIT}"))
                    continue
                if v > bound:
                    violations.append((p["index"], i, op, lab, v,
                                       f"above the highest slot this prototype writes ({bound})"))
                used.add(v)
                hist[v] += 1
            for kind, idx in (op.get("upvalues") or []):
                if kind != "REG":
                    continue
                if not isinstance(idx, int) or not (0 <= idx <= LIMIT):
                    violations.append((p["index"], i, op, "upval-REG", idx, "bad slot"))
                else:
                    used.add(idx)
                    hist[idx] += 1
        rows.append((p["index"], p["path"], p["n_entries"], len(p["ops"]), n_reg_ops,
                     max(used) if used else None, len(used), bound))

    print(f"prototypes: {len(protos)}  register operands: {sum(hist.values())}  "
          f"distinct slots: {len(hist)}  highest slot: {max(hist) if hist else '-'}")
    print("\n  proto  path                      entries  ops  regops  maxslot  distinct  written-bound")
    for pi, path, n, ops, nreg, mx, distinct, bound in rows:
        print(f"  {pi:5d}  {str(path):26s} {n:7d} {ops:5d} {nreg:6d} {str(mx):8s} "
              f"{distinct:8d}  {bound}")
    widths = [r[5] for r in rows if r[5] is not None]
    widths.sort()
    bucket = collections.Counter()
    for w in widths:
        bucket["0-7" if w <= 7 else "8-15" if w <= 15 else "16-31" if w <= 31
               else "32-63" if w <= 63 else "64+"] += 1
    print(f"\nmax-slot distribution: min {widths[0]}, median {widths[len(widths)//2]}, "
          f"max {widths[-1]}")
    print(f"prototypes per max-slot bucket: {dict(bucket)}")

    print(f"\nregister-operand violations: {len(violations)}")
    for pi, i, op, lab, v, why in violations:
        print(f"  proto {pi} op {i} (pc {op['pc']}, L{op['label']}) {op['op']} {op['args']}: "
              f"slot {lab}={v!r} -- {why}")

    print(f"\nVERDICT: {'consistent' if not violations else 'suspicious'} "
          f"({len(violations)} violations)")
    return 0 if not violations else 1


if __name__ == "__main__":
    sys.exit(main())
