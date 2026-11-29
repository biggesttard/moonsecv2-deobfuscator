"""Probe: comparison-branch operand order (register-first vs constant-first).

Some handlers compare an inline constant against a register (`if(e[2]<l[e[4]])`);
the IR records the two operands positionally in entry order, so for those sites the
"register" slot holds a constant and the "constant" slot holds a register.  This
probe lists every comparison branch with its snippet so the two families can be
separated by evidence instead of by guess.
"""
import collections

import ir_common as C


def main():
    protos = C.load_index()
    handlers = C.load_handlers()
    instrs = C.load_protos()
    rows = []
    for op in C.iter_ops(protos):
        if not op["op"].startswith(("BF_", "BT_")):
            continue
        if op["op"] in ("BF_TRUTHY", "BF_FALSY", "BT_TRUTHY", "BT_FALSY"):
            continue
        src = C.entries(instrs[op["path_key"]])
        e = C.entry_at(src, op["pc"], op["k"])
        snip = C.snippet(handlers, op).strip()
        const_first = snip.startswith("if(e[2]") or "if(e[2]<" in snip or "if(e[2]> " in snip
        rows.append((op, e, snip, const_first))
    print(f"comparison branch ops: {len(rows)}")
    kinds = collections.Counter()
    for op, e, snip, cf in rows:
        a = op["args"]
        slot0 = a[0]
        slot1 = a[1]
        reg0 = isinstance(slot0, int) and 0 <= slot0 <= 60
        reg1 = isinstance(slot1, int) and 0 <= slot1 <= 60
        tag = "const-first" if cf else "reg-first"
        kinds[(op["op"], tag, reg0, reg1)] += 1
        if not reg0 or not reg1:
            print(f"  {C.op_label(op)} {op['op']} {a} entry f2={e.get(2)!r} f3={e.get(3)!r} "
                  f"f4={e.get(4)!r} reg0={reg0} reg1={reg1}")
            print(f"      snippet: {snip[:110]}")
    print("\n(op, family, slot0-is-register, slot1-is-register) -> count")
    for k, v in sorted(kinds.items(), key=lambda kv: -kv[1]):
        print(f"  {k}: {v}")


if __name__ == "__main__":
    main()
