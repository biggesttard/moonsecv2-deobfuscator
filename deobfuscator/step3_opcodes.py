"""Stage 3: join the dispatcher cases with the decoded instruction usage.

Produces the opcode table:
  out/dispatch/opcodes.txt   value -> payload use count -> handler body
  out/dispatch/opcodes.json  same, machine readable

Handler bodies index instruction fields through small integer locals
(`e[x]`, `e[M]`, ...), so those locals are evaluated from their arithmetic
definitions and substituted before anything else looks at the text.
"""
import json
import os
import re
import sys
from collections import Counter

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import binread
import dispatch
import luatok

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRC = os.path.join(ROOT, "work", "sample_lua51.lua")
OUTDIR = os.path.join(ROOT, "out", "dispatch")


def eval_prelude_consts(text):
    """Evaluate every `local name = <pure arithmetic>` in the loader."""
    toks = luatok.significant(luatok.tokenize(text))
    consts = {}
    i = 0
    n = len(toks)
    while i < n - 3:
        if toks[i].text == "local" and toks[i + 1].kind == "name" and toks[i + 2].text == "=":
            # Collect the expression tokens up to a statement boundary.
            j = i + 3
            depth = 0
            expr = []
            while j < n:
                t = toks[j]
                if depth == 0 and (t.text in ("local", "if", "while", "for", "return", "end", "do") or
                                   t.text == ";" or t.start > toks[j - 1].end + 40):
                    break
                if t.kind == "op" and t.text in "([{":
                    depth += 1
                elif t.kind == "op" and t.text in ")]}":
                    if depth == 0:
                        break
                    depth -= 1
                expr.append(t)
                j += 1
            if expr and all(t.kind == "number" or (t.kind == "op" and t.text in "+-*/%^()") for t in expr):
                try:
                    node = dispatch.Expr(expr).parse()
                    val = dispatch.evaluate(node)
                except Exception:
                    val = None
                if isinstance(val, float) and val.is_integer():
                    val = int(val)
                if isinstance(val, (int, float)):
                    consts.setdefault(toks[i + 1].text, val)
            i = j
            continue
        i += 1
    return consts


def resolve_fields(body, consts):
    """Rewrite `e[NAME]` to `e[k]` using the evaluated prelude constants."""
    def repl(m):
        name = m.group(1)
        if name in consts:
            return f"e[{consts[name]}]"
        return m.group(0)
    return re.sub(r"\be\[([A-Za-z_][A-Za-z0-9_]*)\]", repl, body)


def main():
    os.makedirs(OUTDIR, exist_ok=True)
    with open(SRC, encoding="utf-8") as fh:
        text = fh.read()
    consts = eval_prelude_consts(text)
    interesting = {k: v for k, v in consts.items() if isinstance(v, int) and 0 <= v <= 300}
    print("prelude constants (small ints):", dict(sorted(interesting.items())))

    with open(os.path.join(OUTDIR, "cases.json"), encoding="utf-8") as fh:
        cases = json.load(fh)
    by_value = {}
    for c in cases:
        for v in c["values"]:
            by_value.setdefault(v, []).append(c)

    dump = binread.load(os.path.join(ROOT, "out", "unpacked", "protos.bin"))
    use = Counter()
    fields = {}
    stack = [dump["root"]]
    while stack:
        proto = stack.pop()
        instrs = proto.get(1)
        if isinstance(instrs, dict):
            for ins in instrs.values():
                if isinstance(ins, dict):
                    use[ins.get(1)] += 1
                    fields.setdefault(ins.get(1), set()).update(k for k in ins if k != 1)
        kids = proto.get(2)
        if isinstance(kids, dict):
            for kid in kids.values():
                if isinstance(kid, dict):
                    stack.append(kid)

    rows = []
    for v in sorted(use):
        cand = by_value.get(v) or []
        body = resolve_fields(cand[0]["body"], consts) if len(cand) == 1 else "<ambiguous>"
        rows.append({
            "value": v,
            "uses": use[v],
            "fields": sorted(fields[v]),
            "body": body,
            "offset": cand[0]["offset"] if cand else None,
        })

    print(f"payload opcodes: {len(rows)}  unused dispatcher cases: "
          f"{sum(1 for v in by_value if v not in use)}")
    print(f"opcodes whose dispatcher value is ambiguous: "
          f"{sum(1 for v in use if len(by_value.get(v, [])) != 1)}")

    with open(os.path.join(OUTDIR, "opcodes.json"), "w", encoding="utf-8") as fh:
        json.dump(rows, fh, indent=1)

    with open(os.path.join(OUTDIR, "opcodes.txt"), "w", encoding="utf-8") as fh:
        for r in rows:
            fh.write(f"=== op {r['value']}  uses={r['uses']}  fields={r['fields']}  "
                     f"src_offset={r['offset']}\n")
            fh.write(f"{r['body']}\n\n")

    # Shape histogram: how many distinct handler bodies, and their statement counts.
    shapes = Counter()
    for r in rows:
        norm = re.sub(r"\bl\[e\[\d+\]\]", "l[A]", r["body"])
        norm = re.sub(r"\be\[\d+\]", "K", norm)
        norm = re.sub(r"\s+", " ", norm)
        shapes[norm] += 1
    print(f"distinct normalized handler shapes among used opcodes: {len(shapes)}")
    print("top shapes:")
    for s, n in shapes.most_common(10):
        print(f"  x{n} {s[:150]}")


if __name__ == "__main__":
    main()
