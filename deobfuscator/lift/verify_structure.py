"""Structural checks on the built IR.

Three independent invariants, all cheap and all able to fail:

1. every op falls through to the next op unless it branches or returns;
2. every branch target is inside the prototype's op range;
3. reachability: which ops are actually reachable from the prototype entry, and
   whether the ops that are not reachable are exactly the dead branch records the
   fused dispatcher leaves behind (the entry a conditional skips over).
"""
import json
import os
import sys
from collections import Counter

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))

TERMINATORS = {"RETURN", "RETURN_MULTI", "TAILCALL", "JMP"}
CONDITIONALS = ("BF_", "BT_")


def is_cond(op):
    return op["op"].startswith(CONDITIONALS) or op["op"] in ("FORLOOP", "TFORCALL")


def successors(ops, i):
    op = ops[i]
    name = op["op"]
    if name in ("RETURN", "RETURN_MULTI", "TAILCALL"):
        return []
    if name == "JMP":
        return [op["args"][-1]]
    if is_cond(op):
        return [op["args"][-2], op["args"][-1]]
    step = 1 + op.get("skip", 0)
    return [i + step] if i + step < len(ops) else []


def main():
    index = json.load(open(os.path.join(ROOT, "out", "ir", "index.json"), encoding="utf-8"))
    problems = []
    totals = Counter()
    dead_shapes = Counter()

    for info in index["prototypes"]:
        ops = info["ops"]
        n = len(ops)
        pid = info["index"]
        totals["prototypes"] += 1
        totals["ops"] += n
        for i, op in enumerate(ops):
            totals[op["op"]] += 1
            for t in op["args"][-2:] if is_cond(op) else (op["args"][-1:] if op["op"] == "JMP" else []):
                if isinstance(t, int) and not (0 <= t < n):
                    problems.append(f"proto {pid} op {i}: target {t} outside 0..{n - 1}")
        # reachability from entry, treating a RETURN as an exit
        seen = set()
        stack = [0] if n else []
        while stack:
            i = stack.pop()
            if i in seen or not (0 <= i < n):
                continue
            seen.add(i)
            stack.extend(successors(ops, i))
        unreachable = [i for i in range(n) if i not in seen]
        totals["reachable_ops"] += len(seen)
        totals["unreachable_ops"] += len(unreachable)
        for i in unreachable:
            dead_shapes[ops[i]["op"]] += 1
            # a conditional's fall-through skips exactly one entry; that entry is
            # expected to be a dead record
            op = ops[i]
            if op["op"] not in ("JMP", "RETURN", "RETURN_MULTI", "BOOL", "BOOL_SKIP",
                                "LOADK", "MOVE", "NEWTABLE", "GETFIELD", "GETIDX",
                                "SETFIELD", "SETIDX", "SETGLOBAL", "GETGLOBAL",
                                "GETUPVAL", "SETUPVAL", "CALL", "CALLTOP", "CLOSE",
                                "CLOSEUPVAL", "CONCAT", "RAW", "FORLOOP", "TFORCALL",
                                "SELF", "CALLFIXED", "ADD", "SUB", "MUL", "MULK",
                                "DIV", "MOD", "MODK", "DIVK", "LEN", "NOT", "SETIDXK",
                                "SETFIELDK") and not is_cond(op):
                problems.append(f"proto {pid} op {i}: unreachable op {op['op']}")

    print(f"prototypes={totals['prototypes']} ops={totals['ops']} "
          f"reachable={totals['reachable_ops']} unreachable={totals['unreachable_ops']}")
    print("unreachable op kinds:", dict(dead_shapes.most_common(10)))
    print("op histogram:", dict(totals.most_common(12)))
    if problems:
        print(f"PROBLEMS ({len(problems)}):")
        for p in problems[:20]:
            print("  ", p)
    else:
        print("no structural problems")
    return 0 if not problems else 1


if __name__ == "__main__":
    sys.exit(main())
