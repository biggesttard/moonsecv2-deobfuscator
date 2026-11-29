"""Build a clean, readable re-implementation of the MoonSec V2 payload interpreter.

Inputs (read only):
  work/sample_lua51.lua     the loader with Luau compound assignments shimmed
  out/dispatch/cases.json   dispatcher cases: label set -> verbatim handler body
  out/dispatch/opcodes.json payload label -> resolved handler body (cross-check)
  out/unpacked/protos.bin   decoded prototype tree

Outputs:
  out/verify/clean_vm.lua   HANDLERS[label] = function() <verbatim body> end + driver
  out/verify/protos.lua     return {root = <prototype tree as a Lua table literal>}

Nothing here executes the sample.  The generated VM keeps the loader's own
prelude expressions and handler bodies verbatim; only the flattened if/else
ladder (nested `while` blocks with constant-arithmetic guards) is replaced by a
dispatch table, and the opaque-predicate bookkeeping (`a = a - a`, the `a/DIV==K`
else-arm guards) disappears with it.

Two conventions are taken from the original and used by the driver
(see out/verify/REPORT.md for how they were established):

* pc advance: the original dispatch loop is
      while true do e=n[d]; r=e[1]; <ladder>; d = d + k end
  so an arm leaves `d` on the *last* entry it consumed and the loop advances by
  k (=1).  Fused handler bodies already advance `d` between their statements
  (`d=d+o;e=n[d]`), which is consistent with that.
* returns: a body containing a `return` at VM level must return from the VM
  function itself.  Those bodies go into RETURNS and the driver tail-calls them.
"""
import json
import re
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
import binread  # noqa: E402
import dispatch  # noqa: E402
import luatok  # noqa: E402
import step3_opcodes  # noqa: E402  (only for its field-resolution rule)

ROOT = os.path.dirname(os.path.dirname(HERE))
SRC = os.path.join(ROOT, "work", "sample_lua51.lua")
CASES = os.path.join(ROOT, "out", "dispatch", "cases.json")
OPCODES = os.path.join(ROOT, "out", "dispatch", "opcodes.json")
DUMP = os.path.join(ROOT, "out", "unpacked", "protos.bin")
OUTDIR = os.path.join(ROOT, "out", "verify")

END_BLOCKS = {"function", "while", "for", "do", "if"}   # `repeat` closes with `until`
STMTS = {"local", "if", "while", "for", "repeat", "return", "do", "function", "end"}


# --- loader text extraction ------------------------------------------------

def sig_tokens(text):
    return luatok.significant(luatok.tokenize(text))


def find_dispatch_loop(toks):
    def tok(i):
        return toks[i].text if i < len(toks) else None
    for i in range(len(toks) - 14):
        if (tok(i) == "while" and tok(i + 1) == "true" and tok(i + 2) == "do"
                and tok(i + 3) == "e" and tok(i + 4) == "=" and tok(i + 5) == "n"
                and tok(i + 6) == "[" and tok(i + 7) == "d" and tok(i + 8) == "]"
                and tok(i + 9) == ";" and tok(i + 10) == "r" and tok(i + 11) == "="):
            return i
    raise SystemExit("dispatch loop not found in the loader")


def prelude_defs(text, toks):
    """Every chunk-level `local NAME = <expression>` before `function L`.

    Definitions inside a nested `function` body (the decoder's own state, e.g.
    `local U=62` inside Q) are *not* chunk level and must not be hoisted: the
    loader's chunk-level `U` is 2.
    """
    stop = None
    for i, t in enumerate(toks):
        if t.text == "function" and i + 1 < len(toks) and toks[i + 1].text == "L":
            stop = i
            break
    if stop is None:
        raise SystemExit("local function L not found")
    head = toks[:stop]
    spans = [(b.open_idx, b.close_idx) for b in dispatch.build_blocks(head)
             if b.kind == "function" and b.close_idx is not None]

    def nested(i):
        return any(a <= i <= b for a, b in spans)

    arith, other = [], []
    i = 0
    while i < len(head) - 2:
        if (head[i].text == "local" and head[i + 1].kind == "name"
                and head[i + 2].text == "=" and not nested(i)):
            name = head[i + 1].text
            j = i + 3
            depth = 0
            expr = []
            while j < len(head):
                t = head[j]
                if depth == 0 and t.text in STMTS:
                    break
                if t.kind == "op" and t.text in "([{":
                    depth += 1
                elif t.kind == "op" and t.text in ")]}":
                    if depth == 0:
                        break
                    depth -= 1
                expr.append(t)
                j += 1
            if expr and all(t.kind == "number" or (t.kind == "op" and t.text in "+-*/%^()")
                            for t in expr):
                arith.append((name, text[expr[0].start:expr[-1].end]))
            else:
                other.append((name, text[expr[0].start:expr[-1].end] if expr else ""))
            i = j if j > i else i + 1
            continue
        i += 1
    return arith, other


def reflow(text):
    """Re-emit `text` verbatim with newlines after depth-0 semicolons."""
    toks = sig_tokens(text)
    pieces, depth, start, prev_end = [], 0, None, None
    for t in toks:
        if start is None:
            start = t.start
        if t.kind == "op" and t.text in "([{":
            depth += 1
        elif t.kind == "op" and t.text in ")]}":
            depth -= 1
        elif t.kind == "op" and t.text == ";" and depth == 0:
            pieces.append(text[start:t.end])
            start = None
        prev_end = t.end
    if start is not None and prev_end is not None:
        pieces.append(text[start:prev_end])
    return [p.strip() for p in pieces if p.strip()]


def function_source(text, toks, name):
    """Verbatim source span of `local function <name> ... end`."""
    for i in range(len(toks) - 2):
        if toks[i].text == "local" and toks[i + 1].text == "function" and toks[i + 2].text == name:
            blocks = dispatch.build_blocks(toks[i + 1:])
            close = toks[i + 1 + blocks[0].close_idx]
            return text[toks[i].start:close.end]
    raise SystemExit(f"local function {name} not found")


# --- handler bodies --------------------------------------------------------

def label_map(cases, used):
    by_value = {}
    for c in cases:
        for v in c["values"]:
            by_value.setdefault(v, []).append(c)
    out = {}
    for v in used:
        cand = by_value.get(v, [])
        if len(cand) != 1:
            raise SystemExit(f"label {v}: {len(cand)} dispatcher cases, expected 1")
        out[v] = cand[0]
    return out, sorted(set(by_value) - set(used))


def has_vm_return(body):
    """True when `body` has a `return` that is not inside a nested function."""
    stack = []
    for t in sig_tokens(body):
        if t.kind != "name":
            continue
        if t.text in END_BLOCKS:
            stack.append(t.text)
        elif t.text == "end":
            if stack:
                stack.pop()
        elif t.text == "return" and "function" not in stack:
            return True
    return False


def record_field_names(body):
    """Names used as `e[NAME]` where NAME is not shadowed by a local of the body."""
    toks = sig_tokens(body)
    declared, out = set(), set()
    for i, t in enumerate(toks):
        if t.kind == "name" and t.text in ("local", "for"):
            j = i + 1
            while j < len(toks) and toks[j].kind == "name":
                declared.add(toks[j].text)
                if j + 1 < len(toks) and toks[j + 1].text == ",":
                    j += 2
                elif j + 1 < len(toks) and toks[j + 1].text == "=" and t.text == "for":
                    break
                else:
                    break
        elif (t.kind == "name" and t.text == "e" and i + 3 < len(toks)
              and toks[i + 1].text == "[" and toks[i + 2].kind == "name"
              and toks[i + 3].text == "]"):
            if toks[i + 2].text not in declared:
                out.add(toks[i + 2].text)
    return out


def emit_table_entry(name, value, body):
    return (f"  {name}[{value}] = function()\n"
            f"    local a = 0           -- the ladder's own flag, 0 once an arm body starts\n"
            f"    repeat\n"
            f"      {body}\n"
            f"    until true\n"
            f"  end\n")


# --- prototype tree literal -------------------------------------------------

def lua_string(v):
    bs = v.encode("utf-8") if isinstance(v, str) else v
    out = ['"']
    for b in bs:
        if b == 0x22:
            out.append('\\"')
        elif b == 0x5C:
            out.append("\\\\")
        elif b == 0x0A:
            out.append("\\n")
        elif b == 0x09:
            out.append("\\t")
        elif b == 0x0D:
            out.append("\\r")
        elif 32 <= b < 127:
            out.append(chr(b))
        else:
            out.append("\\%03d" % b)   # always 3 digits: cannot merge with a following digit
    out.append('"')
    return "".join(out)


def lua_value(v):
    if v is None:
        return "nil"
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, int):
        return str(v)
    if isinstance(v, float):
        if v != v or v in (float("inf"), float("-inf")):
            raise SystemExit("non-finite number in the prototype tree")
        text = "%.17g" % v
        if float(text) != v:
            raise SystemExit(f"float {v!r} does not round-trip")
        return text
    if isinstance(v, (bytes, str)):
        return lua_string(v)
    if isinstance(v, dict):
        return lua_table(v)
    raise SystemExit(f"unsupported value in the prototype tree: {v!r}")


def lua_table(t):
    if not t:
        return "{}"
    keys = list(t.keys())
    ints = [k for k in keys if isinstance(k, int) and not isinstance(k, bool)]
    if len(ints) == len(keys) and sorted(ints) == list(range(1, len(keys) + 1)):
        return "{" + ",".join(lua_value(t[k]) for k in range(1, len(keys) + 1)) + "}"
    parts = []
    for k in keys:
        if not isinstance(k, (int, str, bytes)) or isinstance(k, bool):
            raise SystemExit(f"unsupported key {k!r}")
        parts.append(f"[{lua_value(k)}]={lua_value(t[k])}")
    return "{" + ",".join(parts) + "}"


def count_tree(v, stats):
    if isinstance(v, dict):
        stats["tables"] += 1
        for k, val in v.items():
            count_tree(k, stats)
            count_tree(val, stats)
    elif isinstance(v, bool):
        stats["bools"] += 1
    elif isinstance(v, (str, bytes)):
        stats["strings"] += 1
        stats["string_bytes"] += len(v.encode("utf-8") if isinstance(v, str) else v)
    elif isinstance(v, float):
        stats["floats"] += 1
    elif isinstance(v, int):
        stats["ints"] += 1


# --- main ------------------------------------------------------------------

def main():
    os.makedirs(OUTDIR, exist_ok=True)
    if not os.path.exists(SRC):
        raise SystemExit(f"missing {SRC}; regenerate with: python deobfuscator/luau_shim.py")
    with open(SRC, encoding="utf-8") as fh:
        text = fh.read()
    toks = sig_tokens(text)

    # 1. interpreter boundaries in the loader text
    L_tok = next(i for i, t in enumerate(toks)
                 if t.text == "function" and i + 1 < len(toks) and toks[i + 1].text == "L")
    loop_tok = find_dispatch_loop(toks)
    prologue = text[toks[L_tok - 1].start:toks[loop_tok].start]       # `local function L..` .. `while `
    blocks = dispatch.build_blocks(toks[loop_tok:])
    loop_end_char = toks[loop_tok + blocks[0].close_idx].start        # the `end` of `while true`
    tail = text[loop_end_char:]
    if not tail.startswith("end;end);end;return L(Q(),{},R())()"):
        raise SystemExit(f"unexpected interpreter tail: {tail[:60]!r}")
    if not prologue.endswith("local e;local r;"):
        raise SystemExit(f"unexpected interpreter prologue end: {prologue[-60:]!r}")

    # 2. prelude constants: keep the loader's own expressions, let Lua evaluate them
    arith, other = prelude_defs(text, toks)
    values, uniq = {}, []
    for name, expr in arith:
        val = dispatch.evaluate(dispatch.Expr(sig_tokens(expr)).parse())
        if isinstance(val, float) and val.is_integer() and abs(val) < 2 ** 53:
            val = int(val)
        if name in values:
            if values[name] != val:
                raise SystemExit(f"chunk-level prelude redefines {name}: "
                                 f"{values[name]} then {val}")
            continue
        values[name] = val
        uniq.append((name, expr))
    arith = uniq
    W_src = function_source(text, toks, "W")

    # 3. handler table, cross-checked against the stage-3 opcode table
    with open(OPCODES, encoding="utf-8") as fh:
        opcodes = {r["value"]: r for r in json.load(fh)}
    with open(CASES, encoding="utf-8") as fh:
        cases = json.load(fh)
    consts = {k: v for k, v in step3_opcodes.eval_prelude_consts(text).items()}
    by_label, unused_cases = label_map(cases, sorted(opcodes))
    for v, case in by_label.items():
        resolved = " ".join(step3_opcodes.resolve_fields(case["body"], consts).split())
        if resolved != opcodes[v]["body"]:
            raise SystemExit(f"label {v}: cases.json and opcodes.json disagree\n"
                             f"  cases : {resolved[:120]}\n  opcodes: {opcodes[v]['body'][:120]}")

    plain, returning = [], []
    for v in sorted(opcodes):
        body = " ".join(by_label[v]["body"].split())
        (returning if has_vm_return(body) else plain).append((v, body))

    # Sanity check on the names the bodies use to index an instruction record:
    # every `e[NAME]` must resolve to a prelude constant in 1..4, which is what
    # catches a hoisted name that belongs to a nested function's scope.
    field_names = set()
    for _, case in by_label.items():
        field_names |= record_field_names(case["body"])
    field_map = {}
    for name in sorted(field_names):
        if name not in values or not (isinstance(values[name], int) and 1 <= values[name] <= 4):
            raise SystemExit(f"e[{name}] does not resolve to an instruction field: "
                             f"{values.get(name)!r}")
        field_map[name] = values[name]
    print("instruction field names used by handler bodies: "
          + ", ".join(f"{k}={v}" for k, v in field_map.items()))

    # 4. write clean_vm.lua
    out = []
    out.append("-- Clean MoonSec V2 payload interpreter (generated by")
    out.append("-- deobfuscator/verify/build_clean_vm.py -- do not hand-edit).")
    out.append("--")
    out.append("-- The payload prototypes (out/verify/protos.lua) are executed by a plain")
    out.append("-- dispatch table built from the loader's own handler bodies.  The flattened")
    out.append("-- if/else ladder and its constant-arithmetic guards are gone; everything")
    out.append("-- else -- prelude arithmetic, handler statements, pc sequencing, closure")
    out.append("-- creation, multi-return propagation -- is verbatim from")
    out.append("-- work/sample_lua51.lua (the loader text).")
    out.append("--")
    out.append("-- Prelude constants are the loader's own expressions, evaluated by Lua at")
    out.append("-- load time, so their values are the loader's by construction.")
    out.append("")
    for name, expr in arith:
        val = values[name]
        shown = "%d" % val if isinstance(val, (int, float)) and float(val).is_integer() else repr(val)
        out.append(f"local {name} = {expr}   --> {shown}")
    out.append("")
    out.append("-- Library bindings.  The loader resolves these through its decoded config")
    out.append("-- table (out/recon/payload_overview.md sec 3.1, out/recon/decoder_notes.md")
    out.append("-- sec 2).  Only the three the interpreter itself touches are bound here.")
    out.append('local V = setmetatable            -- loader: d["setmetatable"]')
    out.append('local N = unpack or table.unpack  -- loader: d["unpack"] or d["table"]["unpack"]')
    out.append('local G = select                  -- loader: d["select"]')
    out.append("")
    out.append("-- Verbatim from the loader: the multi-value helper the VM keeps in `y`")
    out.append("-- (`local y=W` in the prologue below).  It shadows a prelude number of the")
    out.append("-- same name, exactly as in the loader.")
    out.append(W_src)
    out.append("")
    out.append("local TRACE = nil      -- function(label, pc) -> true stops the VM")
    out.append("local DISPATCHES = 0")
    out.append("")
    pieces = reflow(prologue.rstrip())
    if not pieces[0].startswith("local function L(e,S,C)"):
        raise SystemExit(f"unexpected prologue start: {pieces[0][:60]!r}")
    out.append("local function L(e,S,C)")
    out.append("  " + pieces[0][len("local function L(e,S,C)"):].strip())
    for piece in pieces[1:]:
        out.append("  " + piece)
    out.append("")
    out.append("    -- ---- handler table (replaces the flattened ladder) -------------------")
    out.append("    -- Bodies are verbatim; `repeat ... until true` only absorbs the `break`")
    out.append("    -- that ended the original arm, so the body stays untouched text.")
    out.append("    local HANDLERS, RETURNS = {}, {}")
    for v, body in plain:
        out.append(emit_table_entry("HANDLERS", v, body).rstrip("\n"))
    for v, body in returning:
        out.append("    -- returns out of the interpreter itself, not just out of the body")
        out.append(emit_table_entry("RETURNS", v, body).rstrip("\n"))
    out.append("")
    out.append("    while true do")
    out.append("      e = n[d]")
    out.append("      r = e[1]")
    out.append("      DISPATCHES = DISPATCHES + 1")
    out.append("      if TRACE then if TRACE(r, d, n) then return end end")
    out.append("      local h = HANDLERS[r]")
    out.append("      if h then")
    out.append("        h()")
    out.append("      else")
    out.append("        local ret = RETURNS[r]")
    out.append("        if not ret then")
    out.append('          error("clean_vm: no handler for label "..tostring(r)'
               '.." at pc "..tostring(d))')
    out.append("        end")
    out.append("        return ret()      -- a VM `return` leaves the interpreter")
    out.append("      end")
    out.append("      d = d + k           -- the original loop advances here after each arm")
    out.append("    end")
    out.append("  end)                    -- close the loader's inner (...)-function")
    out.append("end                       -- close L")
    out.append("")
    out.append("return {")
    out.append("  L = L,                  -- L(proto, upvalues, env) -> runnable closure")
    out.append("  set_trace = function(f) TRACE = f end,")
    out.append("  dispatches = function() return DISPATCHES end,")
    out.append("}")
    vm = "\n".join(out) + "\n"
    vm_path = os.path.join(OUTDIR, "clean_vm.lua")
    with open(vm_path, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(vm)

    # 5. write protos.lua
    dump = binread.load(DUMP)
    stats = {"tables": 0, "strings": 0, "string_bytes": 0, "floats": 0, "ints": 0, "bools": 0}
    count_tree(dump["root"], stats)
    proto_path = os.path.join(OUTDIR, "protos.lua")
    with open(proto_path, "w", encoding="utf-8", newline="\n") as fh:
        fh.write("-- Decoded MoonSec V2 prototype tree, from out/unpacked/protos.bin.\n")
        fh.write("-- proto = {[1]=entries, [2]=children, [3]=version, [4]=constants};\n")
        fh.write("-- entry = {[1]=dispatcher label, [2..4]=operands}; children are keyed 0..n-1.\n")
        fh.write("-- `extra` in the dump is the stage-1 analysis env/cfg, not payload data.\n")
        fh.write(f"-- tables={stats['tables']} strings={stats['strings']} "
                 f"string_bytes={stats['string_bytes']} ints={stats['ints']} "
                 f"floats={stats['floats']} bools={stats['bools']}\n")
        fh.write("return {root = " + lua_value(dump["root"]) + "}\n")

    print(f"prelude: {len(arith)} arithmetic constants, {len(other)} other bindings")
    for name, expr in other:
        print(f"  other  {name} = {ascii(expr[:64])}")
    print(f"handlers: {len(plain)} plain, {len(returning)} with a VM return "
          f"(labels {[v for v, _ in returning]})")
    print(f"payload labels: {len(opcodes)}   unused dispatcher cases: {len(unused_cases)}")
    print(f"wrote {os.path.relpath(vm_path, ROOT)} ({len(vm)} bytes)")
    print(f"wrote {os.path.relpath(proto_path, ROOT)} ({os.path.getsize(proto_path)} bytes) {stats}")


if __name__ == "__main__":
    main()
