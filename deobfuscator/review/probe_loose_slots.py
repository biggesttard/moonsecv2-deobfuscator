"""Probe: register slots that are never defined in their own prototype.

A frame slot that is read but never written in the same prototype cannot be a
register of that frame, which is a reliable way to catch a constant recorded in a
register-role operand (and does not need a hard-coded window size).
"""
import collections

import ir_common as C

DEST_POS = {
    "MOVE": 0, "LOADK": 0, "BOOL": 0, "BOOL_SKIP": 0, "NEWTABLE": 0,
    "GETFIELD": 0, "GETIDX": 0, "GETGLOBAL": 0, "GETUPVAL": 0,
    "ADD": 0, "SUB": 0, "MUL": 0, "DIV": 0, "MOD": 0, "POW": 0,
    "ADDK": 0, "SUBK": 0, "MULK": 0, "DIVK": 0, "MODK": 0, "POWK": 0,
    "NOT": 0, "LEN": 0, "CONCAT": 0, "CLOSURE": 0,
}


def main():
    protos = C.load_index()
    for p in protos:
        defined = set()
        for op in p["ops"]:
            pos = DEST_POS.get(op["op"])
            if pos is not None and isinstance(op["args"][pos], int):
                defined.add(op["args"][pos])
        uses = collections.defaultdict(list)
        for i, op in enumerate(p["ops"]):
            roles = C.ROLES.get(op["op"], "")
            for k, role in enumerate(roles):
                if k >= len(op["args"]):
                    break
                if role == "R" and op["op"] != "RETURN":
                    uses[op["args"][k]].append((i, op))
            if op["op"] == "SELF":
                uses[op["args"][0] + 1].append((i, op))
        loose = {v: u for v, u in uses.items() if v not in defined}
        if loose:
            print(f"proto {p['index']} path={p['path']} defined={sorted(defined)}")
            for v, u in sorted(loose.items(), key=lambda kv: str(kv[0])):
                print(f"   read-only slot {v!r}: " +
                      ", ".join(f"op{i} {o['op']}{o['args']} L{o['label']}"
                                for i, o in u[:4]))


if __name__ == "__main__":
    main()
