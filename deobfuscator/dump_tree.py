"""Stage 2: human-readable dumps of the decoded payload (out/unpacked/protos.bin).

Reads the tagged binary produced by stage 1 (see deobfuscator/lua/serialize.lua)
and writes:

  out/disassembly/protos.txt     every prototype: header line, then one line per
                                 instruction with all raw operand fields, escaped.
  out/disassembly/constants.txt  the string vocabulary and the numeric operand
                                 histograms, sorted by frequency.

Nothing here interprets opcodes. Operands are printed positionally (f2/f3/f4) so
later stages can attach semantics without this dump having to guess any.
"""
import os
import sys
from collections import Counter, defaultdict

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import binread

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BIN = os.path.join(ROOT, "out", "unpacked", "protos.bin")
OUTDIR = os.path.join(ROOT, "out", "disassembly")

STR_LIMIT = 80
FIELDS = (2, 3, 4)


# --------------------------------------------------------------------------- #
# safe rendering
# --------------------------------------------------------------------------- #
_NAMED = {0x5C: "\\\\", 0x22: '\\"', 0x0A: "\\n", 0x0D: "\\r", 0x09: "\\t",
          0x00: "\\0", 0x07: "\\a", 0x08: "\\b", 0x0B: "\\v", 0x0C: "\\f"}


def _esc_bytes(data):
    """Escape bytes to printable ASCII. Never emits a raw control/non-ASCII byte."""
    out = []
    for b in data:
        if b in _NAMED:
            out.append(_NAMED[b])
        elif 0x20 <= b <= 0x7E:
            out.append(chr(b))
        else:
            out.append("\\x%02x" % b)
    return "".join(out)


def _raw(value):
    if isinstance(value, bytes):
        return value
    return value.encode("utf-8", "surrogateescape")


def render_str(value, limit=STR_LIMIT):
    """Quote + escape a constant; truncate the escaped form to ~limit chars."""
    raw = _raw(value)
    text = _esc_bytes(raw)
    if len(text) > limit:
        text = text[:limit] + "..<%d chars total>" % len(raw)
    return '"' + text + '"'


def render_num(value):
    if isinstance(value, bool):                       # before int on purpose
        return "true" if value else "false"
    if isinstance(value, int):
        return str(value)
    if isinstance(value, float):
        if value != value:
            return "nan"
        if value == float("inf"):
            return "inf"
        if value == float("-inf"):
            return "-inf"
        return repr(value)                            # shortest round-trip form
    if value is None:
        return "nil"
    if isinstance(value, (str, bytes)):
        return render_str(value)
    return repr(value)


def render_operand(value):
    return render_str(value) if isinstance(value, (str, bytes)) else render_num(value)


# --------------------------------------------------------------------------- #
# prototype walk
# --------------------------------------------------------------------------- #
def collect(node, path, out):
    """Depth-first walk over [2] = child prototypes, in key order."""
    out.append((path, node))
    kids = node.get(2)
    if isinstance(kids, dict):
        for key in sorted(kids, key=lambda k: (str(type(k)), k)):
            kid = kids[key]
            if isinstance(kid, dict):
                collect(kid, path + [key], out)


def describe(node):
    """Field [3]/[4] of the prototype record ([1] is instructions, [2] children)."""
    f4 = node.get(4)
    f4_txt = "{}" if isinstance(f4, dict) and not f4 else render_str(repr(f4))
    return "f3=%s f4=%s" % (render_num(node.get(3)), f4_txt)


def sorted_keys(mapping):
    return sorted(mapping, key=lambda k: (str(type(k)), k))


# --------------------------------------------------------------------------- #
# protos.txt
# --------------------------------------------------------------------------- #
def write_protos(protos, path):
    with open(path, "w", encoding="ascii", errors="backslashreplace", newline="\n") as fh:
        fh.write("# payload prototype dump\n")
        fh.write("# source : out/unpacked/protos.bin (stage-1 tagged binary)\n")
        fh.write("# layout : '=== proto <id> path=<p> instrs=<n> children=<c> depth=<d>'\n")
        fh.write("#          then '  <idx>  op=<n>  f2=<v>  f3=<v>  f4=<v>' per instruction\n")
        fh.write("# Operand fields are printed positionally; no opcode semantics are assumed.\n")
        fh.write("# Strings are quoted and escaped (\\n, \\xNN, ..<N chars total> when\n")
        fh.write("# truncated). Floats use repr() (shortest round-trip, full precision).\n")
        fh.write("# prototypes: %d  instructions: %d\n"
                 % (len(protos), sum(len(p.get(1) or {}) for _, p in protos)))
        rendered = 0
        for pnum, (ppath, node) in enumerate(protos):
            instrs = node.get(1)
            show_path = ppath if ppath else "[]"
            if not isinstance(instrs, dict):
                fh.write("\n=== proto %d path=%s instrs=? children=? depth=%d field1=%s %s\n"
                         % (pnum, show_path, len(ppath), type(instrs).__name__, describe(node)))
                continue
            fh.write("\n=== proto %d path=%s instrs=%d children=%d depth=%d %s\n"
                     % (pnum, show_path, len(instrs), len(node.get(2) or {}),
                        len(ppath), describe(node)))
            for idx in sorted_keys(instrs):
                ins = instrs[idx]
                if not isinstance(ins, dict):
                    fh.write("  %4s  <not a table> %s\n" % (idx, render_operand(ins)))
                    continue
                parts = ["%4s  op=%s" % (idx, render_operand(ins.get(1)))]
                for field in FIELDS:
                    if field in ins:
                        parts.append("f%d=%s" % (field, render_operand(ins[field])))
                for key in sorted_keys([k for k in ins if k not in (1,) + FIELDS]):
                    parts.append("f%s=%s" % (key, render_operand(ins[key])))
                fh.write("  " + "  ".join(parts) + "\n")
                rendered += 1
        fh.write("\n# instructions rendered: %d\n" % rendered)


# --------------------------------------------------------------------------- #
# constants.txt
# --------------------------------------------------------------------------- #
def gather(protos):
    strings = Counter()
    string_ops = defaultdict(Counter)
    string_first = {}
    ints = Counter()
    int_field = {2: Counter(), 3: Counter(), 4: Counter()}
    int_ops = defaultdict(Counter)
    floats = Counter()
    float_where = defaultdict(list)
    bools = Counter()
    for ppath, node in protos:
        instrs = node.get(1)
        if not isinstance(instrs, dict):
            continue
        for idx in sorted_keys(instrs):
            ins = instrs[idx]
            if not isinstance(ins, dict):
                continue
            op = ins.get(1)
            for field in FIELDS:
                if field not in ins:
                    continue
                val = ins[field]
                if isinstance(val, bool):
                    bools[val] += 1
                elif isinstance(val, int):
                    ints[val] += 1
                    int_field[field][val] += 1
                    int_ops[val][op] += 1
                elif isinstance(val, float):
                    floats[val] += 1
                    float_where[val].append((ppath, idx, field))
                elif isinstance(val, (str, bytes)):
                    strings[val] += 1
                    string_ops[val][op] += 1
                    string_first.setdefault(val, (ppath, idx))
    return dict(strings=strings, string_ops=string_ops, string_first=string_first,
                ints=ints, int_field=int_field, int_ops=int_ops,
                floats=floats, float_where=float_where, bools=bools)


def write_constants(protos, path):
    g = gather(protos)
    strings, string_ops, string_first = g["strings"], g["string_ops"], g["string_first"]
    ints, int_field, int_ops = g["ints"], g["int_field"], g["int_ops"]
    floats, float_where, bools = g["floats"], g["float_where"], g["bools"]

    per_op = defaultdict(Counter)
    for value, ops in string_ops.items():
        for op, n in ops.items():
            per_op[op][value] += n

    with open(path, "w", encoding="ascii", errors="backslashreplace", newline="\n") as fh:
        fh.write("# payload constant vocabulary\n")
        fh.write("# source: out/unpacked/protos.bin (stage-1 tagged binary)\n")
        fh.write("#\n")
        fh.write("# The MoonSec container keeps no constant pool: proto[4] is an empty table\n")
        fh.write("# for all 65 prototypes, and constants are carried inline in the operand\n")
        fh.write("# fields f2/f3/f4 of each instruction.\n")
        fh.write("#  * section 1/2: string operands. These are the payload's vocabulary\n")
        fh.write("#    (global names, member names, string literals).\n")
        fh.write("#  * section 3: numeric operands. Only float/bool operands are certainly\n")
        fh.write("#    literals; the integer fields also hold register slots and branch\n")
        fh.write("#    targets, so section 3.3 is a raw operand histogram, not a literal pool.\n")
        fh.write("# Escape convention: \\n \\t \\r \\0 \\xNN; ..<N chars total> marks truncation.\n")

        fh.write("\n## 1. string constants by frequency (%d distinct, %d occurrences)\n"
                 % (len(strings), sum(strings.values())))
        fh.write("# count  value  ops=<opcode>x<count>  first=<proto path>:<instr idx>\n")
        for value, count in sorted(strings.items(), key=lambda kv: (-kv[1], str(kv[0]))):
            ops = ",".join("%sx%d" % (o, n) for o, n in string_ops[value].most_common(6))
            first = string_first[value]
            fh.write("%5d  %-88s  ops=%-44s first=%s:%s\n"
                     % (count, render_str(value), ops, first[0] or "[]", first[1]))

        fh.write("\n## 2. string constants grouped by the opcode that carries them\n")
        fh.write("# Operand position is included because it is informative: opcode 69 carries\n")
        fh.write("# only f3 strings and its values are recognisable global names (pcall, task,\n")
        fh.write("# game, next, string, math, time, loadstring), while opcodes 0/85/5 carry f4\n")
        fh.write("# strings that are recognisable member/field names (Name, FindFirstChild,\n")
        fh.write("# GetService, addToggle). Opcode 92 carries f3 string literals ('Base',\n")
        fh.write("# 'Auto Farm', ...) and 3 floats, i.e. it is a load-constant form.\n")
        for op in sorted(per_op, key=lambda o: (-sum(per_op[o].values()), o)):
            fh.write("\n# op=%s  string operands=%d  distinct=%d\n"
                     % (op, sum(per_op[op].values()), len(per_op[op])))
            for value, count in sorted(per_op[op].items(), key=lambda kv: (-kv[1], str(kv[0]))):
                fh.write("%5d  %s\n" % (count, render_str(value)))

        fh.write("\n## 3.1 float literals (%d distinct, %d occurrences)\n"
                 % (len(floats), sum(floats.values())))
        for value, count in sorted(floats.items(), key=lambda kv: (-kv[1], kv[0])):
            where = " ".join("%s:%s.f%s" % (p or "[]", i, f) for p, i, f in float_where[value])
            fh.write("%5d  %-12s  %s\n" % (count, repr(value), where))

        fh.write("\n## 3.2 boolean literals (%d occurrences)\n" % sum(bools.values()))
        for value, count in sorted(bools.items(), key=lambda kv: (-kv[1], kv[0])):
            fh.write("%5d  %s\n" % (count, "true" if value else "false"))

        fh.write("\n## 3.3 integer operands (%d distinct, %d occurrences)\n"
                 % (len(ints), sum(ints.values())))
        fh.write("# Histogram of every integer operand in every field. f2 is almost always a\n")
        fh.write("# register slot (small, non-negative); f3/f4 mix slots, branch targets and\n")
        fh.write("# immediates. Do not read this as a literal pool.\n")
        fh.write("# count  value  fields  ops\n")
        for value, count in sorted(ints.items(), key=lambda kv: (-kv[1], kv[0])):
            fields = ",".join("f%s=%d" % (f, int_field[f][value])
                              for f in FIELDS if int_field[f][value])
            ops = ",".join("%sx%d" % (o, n) for o, n in int_ops[value].most_common(5))
            fh.write("%5d  %-6d  %-18s  ops=%s\n" % (count, value, fields, ops))

        fh.write("\n# totals: %d string occurrences (%d distinct), %d integer occurrences "
                 "(%d distinct), %d float occurrences (%d distinct)\n"
                 % (sum(strings.values()), len(strings), sum(ints.values()), len(ints),
                    sum(floats.values()), len(floats)))


def main():
    os.makedirs(OUTDIR, exist_ok=True)
    data = binread.load(BIN)
    protos = []
    collect(data["root"], [], protos)
    protos_txt = os.path.join(OUTDIR, "protos.txt")
    consts_txt = os.path.join(OUTDIR, "constants.txt")
    write_protos(protos, protos_txt)
    write_constants(protos, consts_txt)
    print("prototypes: %d  instructions: %d"
          % (len(protos), sum(len(p.get(1) or {}) for _, p in protos)))
    print("wrote %s" % protos_txt)
    print("wrote %s" % consts_txt)


if __name__ == "__main__":
    main()
