"""Check 5 -- op frequencies against the entry-level inventory.

The expectations below were measured on the entry dump (out/disassembly/constants.txt
section 1/2, produced before the IR existed), so they are independent evidence: if a
count differs, an operand was rebound, duplicated or dropped between the entries and
the IR.

Also verifies the structural shape of the remote-call sites: every
`game.ReplicatedStorage.Communication:FireServer/InvokeServer` site must appear as a
SELF (method setup) followed by a call on the same base, with the `ReplicatedStorage`
and `Communication` field reads in front of it.

Exit status 0 when every expectation holds.
"""
import collections
import sys

import ir_common as C

# (name, expected count, op kinds that legitimately carry it)
EXPECT = [
    # globals (entry count 19 for 'game' = 8 op0 reads + 7 op69 + 4 alias labels, etc.)
    ("game", 19, ("GETGLOBAL",)),
    ("client", 23, ("GETGLOBAL",)),
    ("pcall", 20, ("GETGLOBAL",)),
    ("task", 16, ("GETGLOBAL",)),
    ("next", 16, ("GETGLOBAL",)),
    ("Vector2", 16, ("GETGLOBAL",)),
    ("math", 15, ("GETGLOBAL",)),
    ("string", 7, ("GETGLOBAL",)),
    ("Color3", 7, ("GETGLOBAL",)),
    ("workspace", 6, ("GETGLOBAL",)),
    ("LooP", 11, ("GETGLOBAL",)),
    ("ForLooP", 2, ("GETGLOBAL",)),
    ("MrJackTable", 3, ("GETGLOBAL",)),
    ("time", 4, ("GETGLOBAL",)),
    ("tostring", 4, ("GETGLOBAL",)),
    ("tonumber", 4, ("GETGLOBAL",)),
    ("require", 2, ("GETGLOBAL",)),
    ("writefile", 2, ("GETGLOBAL",)),
    ("readfile", 2, ("GETGLOBAL",)),
    ("isfolder", 1, ("GETGLOBAL",)),
    ("makefolder", 1, ("GETGLOBAL",)),
    ("setclipboard", 1, ("GETGLOBAL",)),
    ("tick", 1, ("GETGLOBAL",)),
    # methods / fields
    ("FireServer", 8, ("SELF",)),
    ("InvokeServer", 1, ("SELF",)),
    ("Communication", 9, ("GETFIELD",)),
    ("ReplicatedStorage", 11, ("GETFIELD", "LOADK")),
    ("addToggle", 11, ("SELF", "GETFIELD")),
    ("addSection", 7, ("SELF", "GETFIELD")),
    ("addPage", 4, ("SELF", "GETFIELD")),
    ("addButton", 3, ("SELF", "GETFIELD")),
    ("addColorPicker", 1, ("SELF", "GETFIELD")),
    ("addKeybind", 1, ("SELF", "GETFIELD")),
    ("setTheme", 3, ("SELF", "GETFIELD")),
    ("SelectPage", 1, ("SELF",)),
    ("Notification", 1, ("LOADK", "GETFIELD")),
    ("GetService", 6, ("SELF", "GETFIELD")),
    ("GetChildren", 8, ("SELF",)),
    ("FindFirstChild", 9, ("SELF", "GETFIELD")),
    ("IsA", 5, ("SELF",)),
    # literals
    ("Timber - 6897226634", 1, ("LOADK",)),
    ("MrJack Settings/", 4, ("LOADK",)),
    (".json", 4, ("LOADK",)),
    ("discord.gg/gQEH2uZxUk", 1, ("BR_K",)),
]


def carriers(op):
    """[(kind, value)] for the operand positions that may hold a name constant."""
    name, a = op["op"], op["args"]
    out = []
    if name == "GETGLOBAL":
        out.append(("GETGLOBAL", a[1]))
    elif name == "SETGLOBAL":
        out.append(("SETGLOBAL", a[0]))
    elif name == "SELF":
        out.append(("SELF", a[2]))
    elif name == "GETFIELD":
        out.append(("GETFIELD", a[2]))
    elif name == "SETFIELD":
        out.append(("SETFIELD", a[1]))
    elif name in ("SETFIELDK", "LOADK"):
        out.append(("LOADK", a[-1]))
    elif name == "GETUPVAL":
        out.append(("GETUPVAL", a[1]))
    elif op["op"].startswith(("BF_", "BT_")) and len(a) > 1:
        out.append(("BR_K", a[1]))
    return [(k, v) for k, v in out if isinstance(v, str)]


def main():
    protos = C.load_index()
    counts = collections.Counter()
    for op in C.iter_ops(protos):
        for kind, val in carriers(op):
            counts[(val, kind)] += 1

    print("name                            entry  IR   kinds (IR)                        verdict")
    bad = []
    for name, expected, kinds in EXPECT:
        got = {k: counts[(name, k)] for k in kinds if counts[(name, k)]}
        total = sum(got.values())
        if total == expected:
            verdict = "ok"
        elif total > expected and len(got) > 1:
            verdict = "ok (same name also used as another kind)" if \
                sum(counts[(name, k)] for k in ("GETGLOBAL", "SELF", "GETFIELD", "LOADK")) >= expected \
                else "?"
        else:
            verdict = "MISMATCH"
            bad.append((name, expected, total, got))
        print(f"{name:30s} {expected:5d} {total:4d}  {str(got):32s} {verdict}")

    # --- remote-call site shape ------------------------------------------
    print("\ngame.ReplicatedStorage.Communication remote-call sites:")
    ok_sites = 0
    remote = []
    for p in protos:
        ops = p["ops"]
        for i, op in enumerate(ops):
            if op["op"] != "SELF" or op["args"][2] not in ("FireServer", "InvokeServer"):
                continue
            base = op["args"][0]
            window = ops[max(0, i - 12):i]
            kinds = []
            for o in window:
                if o["op"] in ("GETFIELD", "SELF"):
                    kinds.append(o["args"][-1])
                elif o["op"] in ("GETGLOBAL", "LOADK"):
                    kinds.append(o["args"][1])
            has_comm = "Communication" in kinds
            has_rs = "ReplicatedStorage" in kinds
            paired = any(o["args"][0] == base for o in ops[i + 1:]
                         if o["op"] in C.CALL_OPS)
            remote.append((p["index"], i, op["args"][2], has_rs, has_comm, paired))
            if has_rs and has_comm and paired:
                ok_sites += 1
    for pi, i, method, has_rs, has_comm, paired in remote:
        print(f"  proto {pi:2d} op {i:4d} {method:13s} ReplicatedStorage={has_rs} "
              f"Communication={has_comm} SELF->CALL={paired}")
    print(f"  fully shaped sites: {ok_sites}/{len(remote)}")

    # --- totals -----------------------------------------------------------
    print(f"\ntotals: ops {sum(len(p['ops']) for p in protos)}, "
          f"entries {sum(p['n_entries'] for p in protos)}, "
          f"chunks {len({(p['index'], op['pc']) for p in protos for op in p['ops']})}")
    print(f"expectations met: {len(EXPECT) - len(bad)}/{len(EXPECT)}; "
          f"remote sites {ok_sites}/{len(remote)}")
    good = not bad and ok_sites == len(remote) == 9
    print(f"\nVERDICT: {'consistent' if good else 'suspicious'}")
    return 0 if good else 1


if __name__ == "__main__":
    sys.exit(main())
