"""Probe: does each IR operand's declared role match how the handler uses that field?

SUPERSEDED -- keep for the record only.  This heuristic treats a bare `e[N]` as "field
N holds a constant", but the handlers routinely copy a *register number* into a temp
(`a=e[2]; ... l[a]`), so it reports ~149 false mismatches, almost all of them SELF/CLOSE/
CONCAT sites.  The reliable discriminations are in `probe_branch_order.py` (constant-first
comparison family) and in `check4_registers.py` (bounds: a constant cannot be a register
slot), which is what `out/recon/ir_review.md` is based on.

The handler snippet is the authority: `l[e[3]]` means field 3 is a register, a bare
`e[4]` read as a value means field 4 is a constant, `d=e[3]` means field 3 is a branch
target.  For every op this probe compares that with the role the IR op name
(SEMANTICS.md) assigns to the operand bound from the same field.
"""
import collections
import re

import ir_common as C

REG_USE = re.compile(r"l\[e\[(\d)\]")
BARE_USE = re.compile(r"(?<![\[\d])e\[(\d)\]")


def field_uses(snippet):
    regs, consts = set(), set()
    masked = REG_USE.sub("l@R@", snippet)
    for m in re.finditer(r"l\[e\[(\d)\]", snippet):
        regs.add(int(m.group(1)))
    # registers used with an offset, e.g. l[e[2]+1] or l[a+k] where a=e[2]
    for m in BARE_USE.finditer(masked):
        consts.add(int(m.group(1)))
    return regs, consts


# which entry field each IR arg came from (established by probe_binding.py)
ARG_FIELD = {
    "MOVE": [2, 3], "LOADK": [2, 3], "BOOL": [2, 3], "BOOL_SKIP": [2, 3],
    "NEWTABLE": [2],
    "GETFIELD": [2, 3, 4], "GETIDX": [2, 3, 4],
    "SETFIELD": [2, 3, 4], "SETFIELDK": [2, 3, 4], "SETIDX": [2, 3, 4], "SETIDXK": [2, 3, 4],
    "GETGLOBAL": [2, 3], "SETGLOBAL": [3, 2], "GETUPVAL": [2, 3], "SETUPVAL": [3, 2],
    "SELF": [2, 3, 4], "CONCAT": [2, 3, 4],
    "NOT": [2, 3], "LEN": [2, 3],
    "ADD": [2, 3, 4], "SUB": [2, 3, 4], "MUL": [2, 3, 4], "DIV": [2, 3, 4],
    "MOD": [2, 3, 4], "POW": [2, 3, 4],
    "ADDK": [2, 3, 4], "SUBK": [2, 3, 4], "MULK": [2, 3, 4], "DIVK": [2, 3, 4],
    "MODK": [2, 3, 4], "POWK": [2, 3, 4],
    "CLOSE": [2, 3], "CLOSURE": [2, 3],
}


def main():
    protos = C.load_index()
    handlers = C.load_handlers()
    mismatches = []
    checked = 0
    for op in C.iter_ops(protos):
        name = op["op"]
        roles = C.ROLES.get(name, "")
        fields = ARG_FIELD.get(name)
        if fields is None:
            continue
        snip = C.snippet(handlers, op)
        if not snip:
            continue
        regs, consts = field_uses(snip)
        for pos, role in enumerate(roles):
            if pos >= len(fields) or pos >= len(op["args"]):
                continue
            if role not in ("R", "K"):
                continue
            field = fields[pos]
            checked += 1
            if role == "R" and field not in regs and field in consts:
                mismatches.append((op, pos, field, "R", "constant", snip))
            elif role == "K" and field in regs and field not in consts:
                mismatches.append((op, pos, field, "K", "register", snip))
    print(f"role positions checked: {checked}")
    print(f"role mismatches: {len(mismatches)}")
    by_op = collections.Counter(m[0]["op"] for m in mismatches)
    by_label = collections.Counter(m[0]["label"] for m in mismatches)
    print("by op:", dict(by_op))
    print("by label:", dict(by_label))
    seen = set()
    for op, pos, field, role, actual, snip in mismatches:
        key = (op["label"], pos, role)
        if key in seen:
            continue
        seen.add(key)
        print(f"\n  {C.op_label(op)} {op['op']} args={op['args']} entry field e[{field}] "
              f"is a {actual} but the op name makes arg{pos} an {role}")
        print(f"    snippet: {snip.strip()[:120]}")


if __name__ == "__main__":
    main()
