"""Probe: infer, per IR op name, which entry field each argument came from.

For every arg position the script tries the candidates f2/f3/f4, the constant 0,
(f4-1) and the boolean of f3, and reports which candidate matched all instances.
Anything that matches no candidate is a binding anomaly worth reporting.
"""
import collections

import ir_common as C

CANDS = {
    "f2": lambda f: f[0],
    "f3": lambda f: f[1],
    "f4": lambda f: f[2],
    "0": lambda f: 0,
    "f4-1": lambda f: (f[2] - 1) if isinstance(f[2], int) else f[2],
    "f3!=0": lambda f: bool(f[1]),
}


def main():
    protos = C.load_index()
    instrs = C.load_protos()
    per_op = collections.defaultdict(list)
    for op in C.iter_ops(protos):
        src = C.entries(instrs[op["path_key"]])
        entry = C.entry_at(src, op["pc"], op["k"])
        f = (entry.get(2), entry.get(3), entry.get(4))
        per_op[op["op"]].append((op, f))

    for name in sorted(per_op):
        rows = per_op[name]
        if name == "RAW":
            continue
        nargs = max(len(op["args"]) for op, _ in rows)
        cols = []
        for pos in range(nargs):
            hits = []
            for cand, fn in CANDS.items():
                ok = all(_eq(fn(f), op["args"][pos]) for op, f in rows
                         if len(op["args"]) > pos)
                if ok:
                    hits.append(cand)
            cols.append("/".join(hits) or "??")
        print(f"{len(rows):5d}  {name:14s} args: " +
              "  ".join(f"[{i}]={c}" for i, c in enumerate(cols)))
        if any(c == "??" for c in cols):
            for op, f in rows[:4]:
                print(f"        proto {op['proto']} pc{op['pc']} k{op['k']} "
                      f"entry f2={f[0]!r} f3={f[1]!r} f4={f[2]!r} -> args {op['args']}")


def _eq(a, b):
    if isinstance(a, bool) or isinstance(b, bool):
        return a == b
    if isinstance(a, float) or isinstance(b, float):
        return isinstance(a, (int, float)) and isinstance(b, (int, float)) and a == b
    return a == b


if __name__ == "__main__":
    main()
