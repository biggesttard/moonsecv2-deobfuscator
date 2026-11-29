"""Shared helpers for the IR review scripts (moonsec v2 payload IR).

Read-only: loads out/ir/index.json, the decoded prototypes (out/unpacked/protos.bin)
and the handler snippets (out/dispatch/opcodes.json). Nothing here writes anything
except when a script explicitly writes a report.

The op/argument role table below is derived from deobfuscator/lift/SEMANTICS.md
only -- it is deliberately independent of deobfuscator/lift/shapes.py, so a review
finding is not circular.
"""
import json
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
DEOB = os.path.dirname(HERE)
ROOT = os.path.dirname(DEOB)
sys.path.insert(0, DEOB)
import binread  # noqa: E402

IR = os.path.join(ROOT, "out", "ir", "index.json")
OPCODES = os.path.join(ROOT, "out", "dispatch", "opcodes.json")
BIN = os.path.join(ROOT, "out", "unpacked", "protos.bin")
CONSTANTS = os.path.join(ROOT, "out", "disassembly", "constants.txt")

# --- argument roles, from SEMANTICS.md ------------------------------------
# R = register slot, K = constant (string or number literal), T = branch target
# (IR op index), N = small integer / count.
# CALL args are [A, last, ret]: `last` is a top/range bound only for handlers
# whose snippet passes a register range (see call_form()); otherwise it is an
# operand the handler ignores, so it is marked "u" (unused) here.
ROLES = {
    "MOVE": "RR",
    "LOADK": "RK",
    "BOOL": "RN",
    "BOOL_SKIP": "RN",
    "NEWTABLE": "R",
    "GETFIELD": "RRK",
    "GETIDX": "RRR",
    "SETFIELD": "RKR",
    "SETFIELDK": "RKK",
    "SETIDX": "RRR",
    "SETIDXK": "RRK",
    "GETGLOBAL": "RK",
    "SETGLOBAL": "KR",
    "GETUPVAL": "RN",
    "SETUPVAL": "NR",
    "SELF": "RRK",
    "CALL": "R?N",
    "CALLTOP": "RN",
    "CALLFIXED": "RR",
    "TAILCALL": "R?",
    "RETURN": "N",             # RETURN N [A...] -- variable, see return_args()
    "RETURN_MULTI": "R",
    "JMP": "T",
    "CLOSURE": "RNN",          # [A, child proto, upvalue count]
    "CLOSEUPVAL": "N",
    "CLOSE": "RR",
    "CONCAT": "RRR",
    "FORLOOP": "RTT",          # [A, taken target, fall-through target]
    "TFORCALL": "RNTT",
    "NOT": "RR",
    "LEN": "RR",
    "ADD": "RRR", "SUB": "RRR", "MUL": "RRR", "DIV": "RRR", "MOD": "RRR", "POW": "RRR",
    "ADDK": "RRK", "SUBK": "RRK", "DIVK": "RRK", "MODK": "RRK", "POWK": "RRK",
    "MULK": "RKR",
    "RAW": "",
}
for _c in ("EQ", "NE", "LT", "LE"):
    ROLES[f"BF_{_c}_R"] = "RRT T".replace(" ", "")
    ROLES[f"BT_{_c}_R"] = "RRTT"
    ROLES[f"BF_{_c}_K"] = "RKTT"
    ROLES[f"BT_{_c}_K"] = "RKTT"
ROLES["BF_TRUTHY"] = "RTT"
ROLES["BT_TRUTHY"] = "RTT"
ROLES["BF_FALSY"] = "RTT"
ROLES["BT_FALSY"] = "RTT"
ROLES["FORLOOP"] = "RT"

CALL_OPS = ("CALL", "CALLTOP", "CALLFIXED", "TAILCALL")
BRANCH_OPS = tuple(n for n in ROLES if n.startswith(("BF_", "BT_")))


def load_index():
    return json.load(open(IR, encoding="utf-8"))["prototypes"]


def load_protos():
    """path(tuple) -> instruction dict, using the same DFS order as the IR index."""
    dump = binread.load(BIN)
    out = []

    def walk(node, path):
        out.append((tuple(path), node))
        kids = node.get(2)
        if isinstance(kids, dict):
            for k in sorted(kids, key=str):
                if isinstance(kids[k], dict):
                    walk(kids[k], path + [k])

    walk(dump["root"], [])
    return {p: n for p, n in out}


def load_handlers():
    rows = json.load(open(OPCODES, encoding="utf-8"))
    split = re.compile(r"d=d\+o;e=n\[d\];")
    return {r["value"]: split.split(r["body"]) for r in rows}


def snippet(handlers, op):
    parts = handlers.get(op["label"])
    if not parts or op["k"] >= len(parts):
        return ""
    return parts[op["k"]]


def call_form(text):
    """Classify how a call handler builds its argument list.

    none  -- no argument expression (`l[A]()`)
    one   -- a single register argument (`l[A+1]`)
    range -- `N(l, A+1, e[3])`, i.e. field 3 is the last argument register
    top   -- `N(l, A+1, j)`, i.e. the argument list ends at the dynamic top
    """
    start = None
    for m in re.finditer(r"\]\(", text):
        start = m.end() - 1
        break
    if start is None:
        return "none"
    depth = 0
    end = None
    for i in range(start, len(text)):
        if text[i] == "(":
            depth += 1
        elif text[i] == ")":
            depth -= 1
            if depth == 0:
                end = i
                break
    inner = text[start + 1:end] if end else ""
    inner = inner.strip()
    if not inner:
        return "none"
    if inner.startswith("N("):
        return "top" if re.search(r",\s*j\s*$", inner[:-1]) else "range"
    return "one"


def inventory_strings():
    """String constants from out/disassembly/constants.txt (section 1)."""
    rows = {}
    text = open(CONSTANTS, encoding="ascii").read().split("\n")
    for line in text:
        m = re.match(r"\s*(\d+)\s+\"(.*?)\"\s+ops=", line)
        if m:
            rows[unescape(m.group(2))] = int(m.group(1))
    return rows


def unescape(text):
    out, i = [], 0
    while i < len(text):
        ch = text[i]
        if ch == "\\" and i + 1 < len(text):
            nxt = text[i + 1]
            simple = {"n": "\n", "r": "\r", "t": "\t", "0": "\0", "\\": "\\", '"': '"',
                      "a": "\a", "b": "\b", "v": "\v", "f": "\f"}
            if nxt in simple:
                out.append(simple[nxt])
                i += 2
                continue
            if nxt == "x":
                out.append(chr(int(text[i + 2:i + 4], 16)))
                i += 4
                continue
        out.append(ch)
        i += 1
    return "".join(out)


def op_label(op):
    """Short, unambiguous '<proto>/<op index>' citation."""
    return f"proto {op['proto']} op {op['index']} (pc {op['pc']}, L{op['label']})"


def iter_ops(protos):
    for p in protos:
        for i, op in enumerate(p["ops"]):
            rec = dict(op)
            rec["proto"] = p["index"]
            rec["path"] = p["path"]
            rec["path_key"] = tuple(p["path"])
            rec["index"] = i
            yield rec


def entries(proto_record):
    """Instruction map of a prototype (field 1), keyed by 1-based entry index."""
    return proto_record.get(1) or {}


def entry_at(instrs, pc, k):
    """The entry a chunk's snippet k claims to encode.

    A prototype's entry array is contiguous 1..n (verified by check_entry_map),
    so snippet k of the chunk that starts at `pc` reads entry pc + k.
    """
    return instrs.get(pc + k)
