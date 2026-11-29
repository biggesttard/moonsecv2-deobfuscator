"""Check 1 -- call arity / operand consistency, plus the chunk partition the IR
addresses itself with.

A. chunk partition: chunk start pcs are disjoint, their spans tile entries
   1..n_entries exactly once, and every op's entry (pc + k) lies inside its chunk.
B. operand provenance: the recorded call operands are exactly the entry fields
   the handler uses, under the convention this script verifies per handler form
   (none / one / range / top), not by assumption.
C. arity: RET in {-1,0,1}; a register window never starts before the first
   argument; the method self slot (A+1) is inside the window; result windows of
   CALLFIXED start at the base.
D. pairing: every SELF is consumed by a call on the same base (inline argument
   evaluation may run on other bases in between); every CALLTOP is preceded by
   the RET=-1 call whose dynamic top it consumes.

Exit status 0 means no violation.
"""
import collections
import sys

import ir_common as C

CALL_OPS = ("CALL", "CALLTOP", "CALLFIXED", "TAILCALL")


def chunk_partition(protos):
    bad = []
    for p in protos:
        n = p["n_entries"]
        spans = {}
        for op in p["ops"]:
            spans.setdefault(op["pc"], op["chunk_span"])
        covered = collections.Counter()
        for pc, span in spans.items():
            for e in range(pc, pc + span):
                covered[e] += 1
        missing = [e for e in range(1, n + 1) if covered[e] == 0]
        overlap = [e for e in range(1, n + 1) if covered[e] > 1]
        outside = [e for e in covered if e < 1 or e > n]
        for op in p["ops"]:
            e = op["pc"] + op["k"]
            if not (op["pc"] <= e < op["pc"] + op["chunk_span"]):
                bad.append((p["index"], op, "op entry outside its own chunk"))
            if not (1 <= e <= n):
                bad.append((p["index"], op, f"op entry {e} outside 1..{n}"))
        if missing or overlap or outside:
            bad.append((p["index"], None,
                        f"chunk tiling: missing={missing[:6]} overlap={overlap[:6]} "
                        f"outside={outside[:6]}"))
    return bad


def check_calls(protos, handlers, instrs):
    prov, arity, pair = [], [], []
    forms = collections.Counter()
    rets = collections.Counter()
    for p in protos:
        ops = p["ops"]
        for i, op in enumerate(ops):
            name = op["op"]
            if name not in CALL_OPS + ("SELF",):
                continue
            src = C.entries(instrs[tuple(p["path"])])
            e = C.entry_at(src, op["pc"], op["k"])
            f2, f3, f4 = e.get(2), e.get(3), e.get(4)
            a = op["args"]
            form = C.call_form(C.snippet(handlers, op))
            forms[(name, form)] += 1
            cite = f"proto {p['index']} op {i} (pc {op['pc']}, L{op['label']})"

            # B. provenance
            if name == "SELF":
                if [a[0], a[1], a[2]] != [f2, f3, f4]:
                    prov.append((cite, f"SELF [{a}] != [f2,f3,f4]=[{f2},{f3},{f4}]"))
            else:
                if a[0] != f2:
                    prov.append((cite, f"{name} base {a[0]} != f2 {f2}"))
                if name == "CALL":
                    rets[a[2]] += 1
                    if not isinstance(f4, int) or a[2] != f4 - 1:
                        prov.append((cite, f"CALL RET {a[2]} != f4-1 ({f4})"))
                    ok, why = _window_ok(form, a[1], f2, f3)
                    if not ok:
                        prov.append((cite, f"CALL window {a[1]}: {why}"))
                elif name == "TAILCALL":
                    ok, why = _window_ok(form, a[1], f2, f3)
                    if not ok:
                        prov.append((cite, f"TAILCALL window {a[1]}: {why}"))
                elif name == "CALLFIXED":
                    # snippet: for e=a,e[4] do l[e]=... end  (window bound = f4)
                    if a[1] != f4:
                        prov.append((cite, f"CALLFIXED LAST {a[1]} != f4 {f4}"))
                elif name == "CALLTOP":
                    if not isinstance(f4, int) or a[1] != f4 - 1:
                        prov.append((cite, f"CALLTOP RET {a[1]} != f4-1 ({f4})"))

            # C. arity
            if name == "CALL":
                base, last, ret = a
                if ret not in (-1, 0, 1):
                    arity.append((cite, f"RET {ret} outside {{-1,0,1}}"))
                if form == "range" and last < base + 1:
                    arity.append((cite, f"range window {last} < base+1 {base + 1}"))
            elif name == "TAILCALL":
                if form == "range" and a[1] < a[0] + 1:
                    arity.append((cite, f"tailcall window {a[1]} < base+1 {a[0] + 1}"))
            elif name == "CALLFIXED":
                if a[1] < a[0]:
                    arity.append((cite, f"result window {a[1]} < base {a[0]}"))
            elif name == "SELF":
                if min(a[0], a[1]) < 0:
                    arity.append((cite, f"negative register in SELF {a}"))

            # D. pairing (method: a later call on the same base must exist)
            if name == "SELF":
                base = a[0]
                later = [o for o in ops[i + 1:] if o["op"] in CALL_OPS]
                same = [o for o in later if o["args"][0] == base]
                if not same:
                    pair.append((cite, f"SELF base {base} has no call on that base"))
                elif later.index(same[0]) > 0:
                    # inline argument evaluation on other bases: legal, recorded
                    forms[("SELF-inline-args", str(later.index(same[0])))] += 1
            if name == "CALLTOP":
                prev = next((o for o in reversed(ops[:i]) if o["op"] in CALL_OPS), None)
                if prev is None or prev["op"] != "CALL" or prev["args"][2] != -1:
                    pair.append((cite, "CALLTOP without a preceding RET=-1 call"))
    return prov, arity, pair, forms, rets


def _window_ok(form, last, base, f3):
    """Is the recorded window bound compatible with what the handler passes?"""
    if form == "range":
        if last != f3:
            return False, f"!= f3 ({f3})"
        if last < base + 1:
            return False, f"< base+1 ({base + 1})"
        return True, ""
    if form == "one":
        # the handler passes exactly l[A+1]; a bound is either absent (0) or
        # redundantly equal to A+1
        if last not in (0, base + 1):
            return False, f"for a one-argument handler is neither 0 nor {base + 1}"
        return True, ""
    if form == "none":
        if last != 0:
            return False, "for a no-argument handler is not 0"
        return True, ""
    if form == "top":
        if last != 0:
            return False, "for a dynamic-top handler is not the 0 placeholder"
        return True, ""
    return False, f"unknown argument form {form!r}"


def target_validity(protos):
    """Every branch target must be an op index that is the head of a chunk."""
    counts = collections.Counter()
    bad = []
    total = 0
    for p in protos:
        ops = p["ops"]
        heads = {}
        for i, op in enumerate(ops):
            heads.setdefault(op["pc"], i)     # first op of a chunk == its head
        for i, op in enumerate(ops):
            name = op["op"]
            if name == "JMP":
                targets = [op["args"][-1]]
            elif name.startswith(("BF_", "BT_")) or name in ("FORLOOP", "TFORCALL"):
                targets = [op["args"][-2], op["args"][-1]]
            else:
                continue
            counts[name] += 1
            for t in targets:
                total += 1
                if not isinstance(t, int) or not (0 <= t < len(ops)):
                    bad.append((p["index"], i, op, t, "not an op index"))
                elif heads.get(ops[t]["pc"]) != t:
                    bad.append((p["index"], i, op, t,
                                f"target is not a chunk head (pc {ops[t]['pc']})"))
    return counts, total, bad


def closure_chunks(protos, handlers, instrs):
    """CLOSURE chunks: span = snippet count + upvalue count, descriptors match entries."""
    bad = []
    n = 0
    for p in protos:
        src = C.entries(instrs[tuple(p["path"])])
        for i, op in enumerate(p["ops"]):
            if op["op"] != "CLOSURE":
                continue
            n += 1
            raws = len(handlers.get(op["label"], []))
            ups = op.get("upvalues") or []
            cite = f"proto {p['index']} op {i} (pc {op['pc']}, L{op['label']})"
            if op["chunk_span"] != raws + len(ups):
                bad.append((cite, f"span {op['chunk_span']} != {raws} snippets + {len(ups)} upvalues"))
            if op["args"][2] != len(ups):
                bad.append((cite, f"arg[2]={op['args'][2]} != {len(ups)} upvalue descriptors"))
            for k, (kind, idx) in enumerate(ups):
                e = src.get(op["pc"] + 1 + k)
                if e is None:
                    bad.append((cite, f"descriptor entry {op['pc'] + 1 + k} missing"))
                    continue
                want = "REG" if e.get(1) == 228 else "UPVAL"
                if kind != want or idx != e.get(3):
                    bad.append((cite, f"descriptor {k}: IR ({kind},{idx}) vs entry "
                                      f"L{e.get(1)} f3={e.get(3)}"))
    return n, bad


def main():
    protos = C.load_index()
    handlers = C.load_handlers()
    instrs = C.load_protos()

    part = chunk_partition(protos)
    prov, arity, pair, forms, rets = check_calls(protos, handlers, instrs)
    counts, n_targets, bad_targets = target_validity(protos)
    n_closures, bad_closures = closure_chunks(protos, handlers, instrs)

    print(f"prototypes {len(protos)}, ops {sum(len(p['ops']) for p in protos)}, "
          f"entries {sum(p['n_entries'] for p in protos)}")
    print(f"argument forms: {dict(forms)}")
    print(f"CALL RET distribution: {dict(rets)}")
    print(f"\nA chunk partition violations: {len(part)}")
    for pi, op, msg in part[:20]:
        print(f"  proto {pi}" + (f" op {op['pc']} L{op['label']}" if op else "") + f": {msg}")
    print(f"B provenance mismatches: {len(prov)}")
    for cite, msg in prov[:30]:
        print(f"  {cite}: {msg}")
    print(f"C arity violations: {len(arity)}")
    for cite, msg in arity[:30]:
        print(f"  {cite}: {msg}")
    print(f"D pairing violations: {len(pair)}")
    for cite, msg in pair[:30]:
        print(f"  {cite}: {msg}")
    print(f"E branch targets checked: {n_targets} over {dict(counts)}")
    print(f"E invalid branch targets: {len(bad_targets)}")
    for pi, i, op, t, msg in bad_targets[:20]:
        print(f"  proto {pi} op {i} (pc {op['pc']}, L{op['label']}) {op['op']} -> {t}: {msg}")
    print(f"F CLOSURE chunks checked: {n_closures}; descriptor mismatches: {len(bad_closures)}")
    for cite, msg in bad_closures[:20]:
        print(f"  {cite}: {msg}")
    bad = (len(part) + len(prov) + len(arity) + len(pair) + len(bad_targets)
           + len(bad_closures))
    print(f"\nVERDICT: {'consistent' if bad == 0 else 'suspicious'} ({bad} violations)")
    return 0 if bad == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
