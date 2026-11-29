"""Probe: how CALL/SELF operands relate to the entry fields they come from.

Prints, per call op: the entry it claims to encode (pc + k), that entry's raw
f2/f3/f4, the IR args, and the argument form of the handler snippet.
"""
import collections
import sys

import ir_common as C


def main():
    protos = C.load_index()
    handlers = C.load_handlers()
    instrs = C.load_protos()
    forms = collections.Counter()
    rets = collections.Counter()
    rows = []
    for op in C.iter_ops(protos):
        if op["op"] not in ("CALL", "CALLTOP", "CALLFIXED", "TAILCALL"):
            continue
        entry = C.entry_at(C.entries(instrs[op["path_key"]]), op["pc"], op["k"])
        text = C.snippet(handlers, op)
        form = C.call_form(text)
        forms[(op["op"], form)] += 1
        if op["op"] == "CALL":
            rets[op["args"][2]] += 1
        rows.append((op, entry, form))
    print("call forms:", dict(forms))
    print("CALL ret values:", dict(rets))
    print()
    print("first 40 calls: proto/op pc k | entry f2 f3 f4 | IR args | form | snippet")
    for op, entry, form in rows[:40]:
        f = (entry.get(2), entry.get(3), entry.get(4))
        print(f"{op['proto']:3d}/{op['index']:<4d} pc{op['pc']:<4d} k{op['k']} | "
              f"{f[0]!r:6} {f[1]!r:14} {f[2]!r:6} | {op['args']} | {form:5s} | "
              f"{C.snippet(handlers, op)[:70]}")


if __name__ == "__main__":
    main()
