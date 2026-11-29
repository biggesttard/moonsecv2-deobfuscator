"""Probe: CLOSURE chunks -- snippet count, upvalue descriptors, entry layout.

A CLOSURE chunk consumes `len(snippets) + upvalue_count` entries: the head, then
one entry per upvalue *after* the snippets (or inside them, if a label has more
than one snippet).  This probe establishes which it is and whether the recorded
descriptors match the entries they point at.
"""
import collections

import ir_common as C


def main():
    protos = C.load_index()
    handlers = C.load_handlers()
    instrs = C.load_protos()
    kvals = collections.Counter()
    desc_labels = collections.Counter()
    span_ok = 0
    bad = []
    for p in protos:
        src = C.entries(instrs[tuple(p["path"])])
        for i, op in enumerate(p["ops"]):
            if op["op"] != "CLOSURE":
                continue
            kvals[op["k"]] += 1
            raws = len(handlers.get(op["label"], []))
            ups = op.get("upvalues") or []
            if op["chunk_span"] != raws + len(ups):
                bad.append((p["index"], i, f"span {op['chunk_span']} != raws {raws} + ups {len(ups)}"))
            else:
                span_ok += 1
            if op["args"][2] != len(ups):
                bad.append((p["index"], i, f"arg[2]={op['args'][2]} != #upvalues {len(ups)}"))
            for kind, idx in ups:
                d = C.entry_at(src, op["pc"], 1 + [k for k, _ in ups].index(kind) if False else 1)
                desc_labels[(kind, d.get(1))] += 1
            # descriptors are entries pc+1 .. pc+count, in order
            for n, (kind, idx) in enumerate(ups):
                e = src.get(op["pc"] + 1 + n)
                if e is None:
                    bad.append((p["index"], i, f"missing descriptor entry {op['pc'] + 1 + n}"))
                    continue
                want_kind = "REG" if e.get(1) == 228 else "UPVAL"
                if kind != want_kind or idx != e.get(3):
                    bad.append((p["index"], i,
                                f"descriptor {n}: IR ({kind},{idx}) vs entry L{e.get(1)} f3={e.get(3)}"))
    print("CLOSURE snippet indexes k:", dict(kvals))
    print("descriptor entry labels by kind:", dict(desc_labels))
    print(f"span == snippets + upvalues: {span_ok} ok, {len(bad)} mismatches")
    for b in bad[:20]:
        print("  ", b)


if __name__ == "__main__":
    main()
