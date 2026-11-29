"""Probe: inspect the handful of call sites the checks flagged.

Prints the handler snippets of the labels involved plus the IR window around each
suspect op, so a finding can be classified as a real IL/IR defect or a limit of
the checker.
"""
import ir_common as C

SUSPECTS = [
    (0, 352), (0, 410), (20, 4), (23, 6), (42, 6),      # CALLFIXED window != f3
    (12, 141), (13, 21), (50, 18), (60, 10),            # CALL form one, bound = f3
    (4, 30), (12, 137), (13, 6), (50, 12), (60, 4),     # SELF without same-base call
]


def main():
    protos = C.load_index()
    handlers = C.load_handlers()
    instrs = C.load_protos()
    seen_labels = set()
    for pi, oi in SUSPECTS:
        p = protos[pi]
        op = dict(p["ops"][oi], proto=pi, index=oi, path=p["path"],
                  path_key=tuple(p["path"]))
        src = C.entries(instrs[op["path_key"]])
        e = C.entry_at(src, op["pc"], op["k"])
        print("=" * 100)
        print(f"proto {pi} op {oi}  {op['op']} {op['args']}  label L{op['label']} "
              f"pc={op['pc']} k={op['k']} span={op['chunk_span']}")
        print(f"  entry {op['pc'] + op['k']}: {e}")
        print(f"  snippet: {C.snippet(handlers, op).strip()[:160]}")
        if op["label"] not in seen_labels:
            seen_labels.add(op["label"])
            print(f"  ALL snippets of L{op['label']}:")
            for k, s in enumerate(handlers[op["label"]]):
                print(f"    k{k}: {s.strip()[:150]}")
        lo, hi = max(0, oi - 3), min(len(p["ops"]), oi + 4)
        for j in range(lo, hi):
            o = p["ops"][j]
            mark = ">>" if j == oi else "  "
            print(f"  {mark} {j:4d} pc{o['pc']:<5d} L{o['label']:<4d} {o['op']} {o['args']}")


if __name__ == "__main__":
    main()
