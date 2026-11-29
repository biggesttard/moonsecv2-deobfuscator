"""Check 2 -- global names in the IR.

Every GETGLOBAL / SETGLOBAL name must be a plausible Lua identifier: ASCII letters,
digits and underscore, not starting with a digit, no control characters, no exotic
whitespace (the payload's global names came from string constants, so a name with
whitespace or a control byte would be an operand mis-binding, not a name).

Also compares the IR's name set with the global-name vocabulary documented in
out/recon/payload_overview.md (27 names in opcode-69 lookup form + the 2 alias
labels), and reports names the earlier recon did not list.

Exit status 0 when every name is a valid identifier.
"""
import collections
import re
import sys

import ir_common as C

IDENT = re.compile(r"[A-Za-z_][A-Za-z0-9_]*\Z")
LUA_KEYWORDS = {
    "and", "break", "do", "else", "elseif", "end", "false", "for", "function", "if",
    "in", "local", "nil", "not", "or", "repeat", "return", "then", "true", "until",
    "while",
}

# Global names documented in out/recon/payload_overview.md section 3.4
# (opcode-69 lookup form, plus __secureeq/pCESKFYP under their alias labels).
DOCUMENTED = {
    "pcall": 20, "task": 14, "Vector2": 14, "LooP": 11, "client": 11, "game": 7,
    "next": 6, "MrJackTable": 3, "string": 3, "time": 3, "FRLjmfMcurfb": 3,
    "IrisNotificationMrJack": 2, "loadstring": 2, "math": 2,
    "IrisNotificationUserMrJack": 2, "ForLooP": 2, "type": 1, "wait": 1,
    "Color3": 1, "passlolbruh": 1, "Enum": 1, "workspace": 1, "Instance": 1,
    "isfolder": 1, "makefolder": 1, "tostring": 1, "tonumber": 1,
    "__secureeq": 1, "pCESKFYP": 1,
}


def main():
    protos = C.load_index()
    instrs = C.load_protos()
    names = collections.Counter()
    per_proto = collections.Counter()
    sites = collections.defaultdict(list)
    bad = []
    for op in C.iter_ops(protos):
        if op["op"] == "GETGLOBAL":
            reg, name = op["args"]
            kind = "GETGLOBAL"
        elif op["op"] == "SETGLOBAL":
            name, reg = op["args"]
            kind = "SETGLOBAL"
        else:
            continue
        names[name] += 1
        per_proto[op["proto"]] += 1
        sites[name].append((op["proto"], op["index"], kind))
        problem = None
        if not isinstance(name, str):
            problem = f"name is {type(name).__name__}"
        elif not IDENT.match(name):
            problem = f"not an identifier: {name!r}"
        elif name in LUA_KEYWORDS:
            problem = f"Lua keyword used as a global name: {name!r}"
        elif any(ord(ch) < 32 or ord(ch) > 126 for ch in name):
            problem = f"control/non-ASCII character in {name!r}"
        if problem:
            bad.append((op, problem))

    gets = sum(1 for _ in ())
    total = sum(names.values())
    print(f"GETGLOBAL + SETGLOBAL ops: {total}")
    print(f"distinct names: {len(names)}")
    print(f"invalid names: {len(bad)}")
    for op, msg in bad[:20]:
        print(f"  {C.op_label(op)}: {msg}")

    print("\nname                          count  protypes")
    for name, n in names.most_common():
        protos_with = sorted({p for p, _, _ in sites[name]})
        flag = "" if name in DOCUMENTED else "   <-- not in earlier recon"
        print(f"{name:28s} {n:5d}  {protos_with}{flag}")

    new = {k: v for k, v in names.items() if k not in DOCUMENTED}
    missing = {k: v for k, v in DOCUMENTED.items() if k not in names}
    print(f"\nnames the IR adds beyond the documented 29: {len(new)}")
    for k, v in sorted(new.items()):
        print(f"  {k!r} x{v}  first at {sites[k][0][0]}/{sites[k][0][1]}")
    print(f"\ndocumented names absent from the IR: {len(missing)}")
    for k, v in sorted(missing.items()):
        print(f"  {k!r} (recon count {v})")

    print(f"\nVERDICT: {'consistent' if not bad else 'broken'} "
          f"({len(bad)} invalid identifiers, {len(names)} distinct names)")
    return 0 if not bad else 1


if __name__ == "__main__":
    sys.exit(main())
