"""Stage 7: build the primitive IR for every prototype.

Reads the decoded prototypes and the shape table, emits:
  out/ir/index.json        machine readable IR (one entry per prototype)
  out/ir/proto_<n>.ilu     readable listing with chunk pcs and resolved targets
and reports coverage: every snippet must map to a shape, every branch target must
land on a chunk head.
"""
import json
import os
import re
import sys
from collections import Counter

HERE = os.path.dirname(os.path.abspath(__file__))
DEOB = os.path.dirname(HERE)
ROOT = os.path.dirname(DEOB)
sys.path.insert(0, HERE)
sys.path.insert(0, DEOB)
import binread  # noqa: E402
import ir  # noqa: E402
import shapes as shape_mod  # noqa: E402


def collect(proto, path, out):
    out.append((path, proto))
    kids = proto.get(2)
    if isinstance(kids, dict):
        for k in sorted(kids, key=str):
            kid = kids[k]
            if isinstance(kid, dict):
                collect(kid, path + [k], out)


def binding_value(rec, role, field):
    if role == "I":
        return field
    val = rec.get(field)
    if role in ("R", "N", "T"):
        if not isinstance(val, int):
            raise ValueError(f"field {field} of {rec} is not an int for role {role}")
    return val


def lookup(key):
    """Exact shape first, then the regex pattern families."""
    entry = shape_mod.SHAPES.get(key)
    if entry is not None:
        return entry
    for pattern, spec in shape_mod.PATTERNS:
        if re.search(pattern, key):
            return spec
    return None


def build_proto(proto, handlers, stats, path):
    instrs = proto.get(1) or {}
    chunks = ir.chunk_prototype(instrs, handlers)
    ops = []
    pc_map = {}
    branch_sites = []
    for ch in chunks:
        pc_map[ch.start] = len(ops)
        span = len(ch.entries)
        for k, raw in enumerate(ch.vsnips):
            norm = ir.normalize(raw)
            key = ir.canonical(norm)
            entry = lookup(key)
            rec = ch.entries[k]
            if entry is None or entry[0] == "RAW":
                # An unmatched shape is a coverage gap; a shape deliberately kept
                # verbatim (MoonSec's inert instruction-record writes) is not.
                stats["raw" if entry is not None else "unmatched"][key] += 1
                ops.append({
                    "op": "RAW", "pc": ch.start, "args": [], "raw": norm,
                    "label": ch.label, "k": k, "chunk_span": span,
                })
                continue
            name, binds = entry
            try:
                args = [binding_value(rec, role, field) for role, field in binds]
            except ValueError as exc:
                stats["bind_errors"] += 1
                ops.append({"op": "RAW", "pc": ch.start, "args": [], "raw": norm,
                            "label": ch.label, "k": k, "chunk_span": span,
                            "error": str(exc)})
                continue
            op = {"op": name, "pc": ch.start, "args": args, "label": ch.label,
                  "k": k, "chunk_span": span, "src": norm}
            if name == "CLOSURE":
                descs = []
                for d in range(1, 1 + (rec.get(4) or 0)):
                    drec = ch.entries[d]
                    kind = "REG" if drec.get(1) == 228 else "UPVAL"
                    descs.append([kind, drec.get(3)])
                op["upvalues"] = descs
            if name == "JMP":
                # The dispatcher advances the pc by one after every arm, so a
                # stored target T resumes at entry T+1.
                branch_sites.append((len(ops), args[-1] + 1, None))
            elif name.startswith("BF_") or name.startswith("BT_"):
                # The arm's own `d=d+k` skips one entry, then the loop advances:
                # fall-through resumes at chunk_start + span + 1.
                branch_sites.append((len(ops), args[-1] + 1, ch.start + span + 1))
            elif name == "FORLOOP":
                # Numeric-for step: jumps back to the body while the loop holds,
                # otherwise falls through to the very next entry (no skip).
                branch_sites.append((len(ops), args[-1] + 1, ch.start + span))
            elif name == "TFORCALL":
                # Generic-for call: `else d=d+o`, so the fall-through skips one.
                branch_sites.append((len(ops), args[-1] + 1, ch.start + span + 1))
            elif name == "BOOL_SKIP":
                # `d=d+k` inside the arm: one entry is always skipped, no branch.
                op["skip"] = 1
            ops.append(op)
    for idx, taken, fall in branch_sites:
        if taken in pc_map:
            ops[idx]["args"][-1] = pc_map[taken]
        else:
            stats["bad_targets"] += 1
            ops[idx]["bad_target"] = taken
        if fall is not None:
            if fall in pc_map:
                ops[idx]["args"].append(pc_map[fall])
            else:
                stats["bad_fallthrough"] += 1
                ops[idx]["bad_fall"] = fall
    stats["ops"] += len(ops)
    stats["chunks"] += len(chunks)
    return {"path": path, "ops": ops, "pc_map": {str(k): v for k, v in pc_map.items()},
            "n_entries": len(instrs)}


def fmt_op(op):
    name = op["op"]
    args = op["args"]
    if name == "RAW":
        return f"RAW {op.get('raw', '')}"
    if name == "CLOSURE":
        ups = ",".join(f"{k}:{v}" for k, v in op.get("upvalues", []))
        return f"CLOSURE R{args[0]} P{args[1]} [{ups}]"
    body = ", ".join("K" + repr(a) if isinstance(a, str) else str(a) for a in args)
    return f"{name} {body}".strip()


def main():
    handlers = ir.load_handlers(os.path.join(ROOT, "out", "dispatch", "opcodes.json"))
    dump = binread.load(os.path.join(ROOT, "out", "unpacked", "protos.bin"))
    protos = []
    collect(dump["root"], [], protos)

    stats = {"unmatched": Counter(), "raw": Counter(), "bind_errors": 0,
             "bad_targets": 0, "bad_fallthrough": 0, "ops": 0, "chunks": 0}
    outdir = os.path.join(ROOT, "out", "ir")
    os.makedirs(outdir, exist_ok=True)
    index = []
    for n, (path, proto) in enumerate(protos):
        info = build_proto(proto, handlers, stats, path)
        info["index"] = n
        index.append(info)
        with open(os.path.join(outdir, f"proto_{n:02d}.ilu"), "w", encoding="utf-8") as fh:
            fh.write(f";; prototype {n} path={path} entries={info['n_entries']} "
                     f"ops={len(info['ops'])}\n")
            for i, op in enumerate(info["ops"]):
                fh.write(f"{i:5d} @pc{op['pc']:<5d} L{op['label']:<4d} {fmt_op(op)}\n")

    with open(os.path.join(outdir, "index.json"), "w", encoding="utf-8") as fh:
        json.dump({"prototypes": index}, fh)

    print(f"prototypes={len(protos)} chunks={stats['chunks']} ops={stats['ops']}")
    print(f"verbatim RAW snippets={sum(stats['raw'].values())} ({len(stats['raw'])} shapes)")
    print(f"unmatched snippets={sum(stats['unmatched'].values())} "
          f"({len(stats['unmatched'])} shapes)  bind_errors={stats['bind_errors']} "
          f"bad_targets={stats['bad_targets']} bad_fallthrough={stats['bad_fallthrough']}")
    for shape, n in stats["unmatched"].most_common(30):
        print(f"  x{n:<4} {shape}")
    ok = not stats["unmatched"] and not stats["bad_targets"] and not stats["bad_fallthrough"]
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
