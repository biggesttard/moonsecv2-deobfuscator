"""Probe: which IR ops exist, with what argument counts and value types.

Sanity check for deobfuscator/review/ir_common.ROLES before the real checks.
"""
import collections

import ir_common as C


def main():
    protos = C.load_index()
    shapes = collections.Counter()
    for op in C.iter_ops(protos):
        kinds = "".join("s" if isinstance(a, str) else
                        ("b" if isinstance(a, bool) else
                         ("f" if isinstance(a, float) else "i"))
                        for a in op["args"])
        shapes[(op["op"], kinds)] += 1
    print(f"protos={len(protos)} ops={sum(shapes.values())}")
    for (name, kinds), n in sorted(shapes.items()):
        role = C.ROLES.get(name, "??")
        ok = "ok" if len(role) == len(kinds) else "LEN-MISMATCH"
        print(f"{n:5d}  {name:14s} args={kinds or '-':6s} roles={role:6s} {ok}")
    unknown = sorted({n for n, _ in shapes if n not in C.ROLES})
    print("ops missing from role table:", unknown)


if __name__ == "__main__":
    main()
