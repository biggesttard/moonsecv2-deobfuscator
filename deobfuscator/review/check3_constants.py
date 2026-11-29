"""Check 3 -- constants carried by the IR.

A. every string operand of LOADK / GETFIELD / SETFIELD / SETFIELDK / SETIDXK /
   SELF / GETGLOBAL / SETGLOBAL / BF_*_K / BT_*_K is present in the constant
   inventory of out/disassembly/constants.txt.  That file truncates constants
   longer than 80 characters and marks them `..<N chars total>`, so an inventory
   entry is matched by prefix plus total length.
B. every such string is literally present in the entry the op claims to encode
   (an entry-shift detector, independent of the shape table).
C. the multiset of float and boolean operands in the IR equals the one in the
   entry dump (they are unambiguous, unlike integers, which double as registers).
   Float operands are collected from *every* argument position, because a handler
   may take its constant in the "A" slot (see check4).
D. inventory strings that never become an IR constant, for the record.

Exit status 0 when A, B and C hold.
"""
import collections
import re
import sys

import ir_common as C

K_POSITIONS = {
    "LOADK": [1],
    "GETFIELD": [2],
    "SETFIELD": [1],
    "SETFIELDK": [1, 2],
    "SETIDXK": [2],
    "SELF": [2],
    "GETGLOBAL": [1],
    "SETGLOBAL": [0],
    "MULK": [1],
    "ADDK": [2], "SUBK": [2], "DIVK": [2], "MODK": [2], "POWK": [2],
}
for _c in ("EQ", "NE", "LT", "LE"):
    K_POSITIONS[f"BF_{_c}_K"] = [1]
    K_POSITIONS[f"BT_{_c}_K"] = [1]

TRUNC = re.compile(r"\.\.<(\d+) chars total>\Z")


def inventory():
    """{unescaped string: (count, truncated?)} with truncation info preserved."""
    rows = {}
    for line in open(C.CONSTANTS, encoding="ascii").read().split("\n"):
        m = re.match(r"\s*(\d+)\s+\"(.*?)\"\s+ops=", line)
        if not m:
            continue
        count, body = int(m.group(1)), m.group(2)
        t = TRUNC.search(body)
        if t:
            rows[C.unescape(body[:t.start()])] = (count, int(t.group(1)), True)
        else:
            rows[C.unescape(body)] = (count, None, False)
    return rows


def in_inventory(value, inv):
    if value in inv:
        return True
    if not isinstance(value, str):
        return False
    for prefix, (count, total, truncated) in inv.items():
        if truncated and total == len(value) and value.startswith(prefix):
            return True
    return False


def main():
    protos = C.load_index()
    instrs = C.load_protos()
    inv = inventory()

    str_args = collections.Counter()
    not_in_inventory = []
    not_in_entry = []
    floats_ir = collections.Counter()
    bools_ir = collections.Counter()
    used_inventory = set()

    for op in C.iter_ops(protos):
        for pos, val in enumerate(op["args"]):
            if isinstance(val, bool):
                bools_ir[val] += 1
            elif isinstance(val, float):
                floats_ir[val] += 1
        positions = K_POSITIONS.get(op["op"])
        if not positions:
            continue
        src = C.entries(instrs[op["path_key"]])
        e = C.entry_at(src, op["pc"], op["k"])
        fields = (e.get(2), e.get(3), e.get(4))
        for pos in positions:
            if pos >= len(op["args"]):
                not_in_inventory.append((op, f"constant position {pos} missing"))
                continue
            val = op["args"][pos]
            if not isinstance(val, str):
                continue
            str_args[val] += 1
            if in_inventory(val, inv):
                used_inventory.add(val)
            else:
                not_in_inventory.append((op, f"string {val!r} not in constants.txt"))
            if val not in fields:
                not_in_entry.append((op, f"{val!r} not in entry fields {fields}"))

    floats_dump = collections.Counter()
    bools_dump = collections.Counter()
    for path_key, proto in instrs.items():
        for key, rec in C.entries(proto).items():
            for f in (rec.get(2), rec.get(3), rec.get(4)):
                if isinstance(f, bool):
                    bools_dump[f] += 1
                elif isinstance(f, float):
                    floats_dump[f] += 1

    print(f"constant-carrying ops: {sum(1 for op in C.iter_ops(protos) if op['op'] in K_POSITIONS)}")
    print(f"string constant operands: {sum(str_args.values())} occurrences, "
          f"{len(str_args)} distinct")
    print(f"A strings absent from constants.txt: {len(not_in_inventory)}")
    for op, msg in not_in_inventory[:20]:
        print(f"  {C.op_label(op)}: {msg}")
    print(f"B strings absent from the entry they encode: {len(not_in_entry)}")
    for op, msg in not_in_entry[:20]:
        print(f"  {C.op_label(op)}: {msg}")
    print(f"\nC float operands: IR {dict(floats_ir)}")
    print(f"  entry dump     : {dict(floats_dump)}")
    print(f"  equal: {floats_ir == floats_dump}")
    print(f"  boolean operands: IR {dict(bools_ir)} vs entry dump {dict(bools_dump)} "
          f"equal: {bools_ir == bools_dump}")

    # inventory strings that are still unaccounted for (truncated names compare by prefix)
    unused = []
    for s, (count, total, truncated) in inv.items():
        if truncated:
            if not any(k.startswith(s) and len(k) == total for k in used_inventory):
                unused.append((s, count))
        elif s not in used_inventory:
            unused.append((s, count))
    print(f"\nD inventory strings never used as an IR constant: {len(unused)}/{len(inv)}")
    for s, n in sorted(unused, key=lambda kv: -kv[1])[:20]:
        print(f"  x{n} {s!r}")

    bad = len(not_in_inventory) + len(not_in_entry)
    bad += 0 if floats_ir == floats_dump else 1
    bad += 0 if bools_ir == bools_dump else 1
    print(f"\nVERDICT: {'consistent' if bad == 0 else 'suspicious'} ({bad} problems)")
    return 0 if bad == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
