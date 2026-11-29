"""Measure `optimize.py` on the real pipeline and emit a preview file.

    python deobfuscator/lift/tests_optimize.py [--write-preview]

Builds the statement tree twice from fresh `driver.Context` instances - once
untouched, once through the optimiser - renders both, and reports:

  * statements before/after (whole program and per example prototype),
  * how many `r<k>` register names survive,
  * line counts, and `luac -p` on the optimised preview,
  * a before/after snippet for prototype 32 (the `math.abs(string.split(...))`
    idiom).

The preview goes to `out/deobfuscated/_opt_preview.lua`.  Nothing else is
written: `deobfuscated.lua` itself is produced by `driver.py`.
"""
from __future__ import annotations

import copy
import os
import re
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
sys.path.insert(0, HERE)

import cfg        # noqa: E402
import driver  # noqa: E402
import emit       # noqa: E402
import optimize   # noqa: E402

LUAC = r"C:\Program Files (x86)\Lua\5.1\luac.exe"
PREVIEW = os.path.join(ROOT, "out", "deobfuscated", "_opt_preview.lua")
REG_TOKEN = re.compile(r"\br\d+(?:_\d+)?\b")


def build():
    snips = emit.Snippets()
    protos = cfg.load(snips=snips)
    ctx = driver.Context(protos, snips, os.path.join(ROOT, "out", "deobfuscated"))
    root = ctx.build_function(0, [])
    return protos, ctx, root


def render(root):
    lines = [driver.HEADER.rstrip("\n"), "",
             "-- The payload's environment table C; globals are read and written",
             "-- through it exactly as the VM does (`l[A] = C[k]` / `C[k] = l[A]`).",
             "local _ENV = _G", ""]
    if root.params:
        lines.extend(root.render(0))
        lines.extend(["", "-- run the main chunk, as the loader does", "f_0()"])
    else:
        lines.append("-- main chunk (prototype 0)")
        lines.extend(emit.render_body(root.body, 0))
    return "\n".join(lines) + "\n"


def count_stmts(body):
    """Statements in a body, recursively (declaration lines included)."""
    n = 0
    for node in optimize.flatten_seq(body or ()):
        if isinstance(node, emit.Stmt):
            n += 1
        elif isinstance(node, emit.FuncDef):
            n += 1 + count_stmts(node.body)
        elif isinstance(node, emit.If):
            n += 1 + count_stmts(node.then_body) + count_stmts(node.else_body)
        elif isinstance(node, emit.While):
            n += 1 + count_stmts(node.body)
        elif isinstance(node, (emit.NumFor, emit.GenFor)):
            n += 1 + count_stmts(node.pre) + count_stmts(node.body)
        elif isinstance(node, emit.DoBlock):
            n += 1 + count_stmts(node.body)
        elif isinstance(node, emit.Dispatch):
            n += 1
            for _label, arm, _kind, _target in node.arms:
                n += count_stmts(arm)
    return n


def per_proto(root):
    """Statements of each named function body (f_<proto>), recursively."""
    out = {}

    def walk(body):
        for node in optimize.flatten_seq(body or ()):
            if isinstance(node, emit.FuncDef):
                out[node.name] = count_stmts(node.body)
                walk(node.body)
            elif isinstance(node, emit.If):
                walk(node.then_body)
                walk(node.else_body)
            elif isinstance(node, emit.While):
                walk(node.body)
            elif isinstance(node, (emit.NumFor, emit.GenFor)):
                walk(list(node.pre) + list(node.body))
            elif isinstance(node, emit.DoBlock):
                walk(node.body)
            elif isinstance(node, emit.Dispatch):
                for _label, arm, _kind, _target in node.arms:
                    walk(arm)

    walk(root.body)
    return out


def body_text(root, name):
    """Rendered lines of one emitted function."""
    for line in render(root).splitlines():
        pass
    lines = render(root).splitlines()
    start = None
    for i, line in enumerate(lines):
        if re.match(r"\s*(local )?function " + name + r"\b", line):
            start = i
            break
    if start is None:
        return []
    pad = len(lines[start]) - len(lines[start].lstrip())
    out = [lines[start]]
    for line in lines[start + 1:]:
        if line.strip() and (len(line) - len(line.lstrip())) <= pad:
            break
        out.append(line)
    return out


def unit_checks():
    """Regression checks that do not need the payload (each is a tree shape).

    (a) `if c then r = true else r = false end` followed by `return r` must keep
        both stores: they are the value the join reads, not dead stores.
    (b) a register defined before an `if` and redefined inside it must not hand
        its *old* value to a read after the join.
    (c) a store inside an arm whose result is read after the join is never
        dropped, even when the arm is otherwise only one statement.
    """
    failures = []

    def texts(nodes):
        return [n.text for n in nodes if isinstance(n, emit.Stmt)]

    def store(body, name):
        return any(isinstance(n, emit.Stmt) and n.text.startswith(name + " = ")
                   for n in body or ())

    # (a) both arms of the join keep their constant store
    node = optimize.optimize_body([
        emit.Stmt("local r4"),
        emit.Stmt("r4 = pcall"),
        emit.If("cond", [emit.Stmt("r4 = true")], [emit.Stmt("r4 = false")]),
        emit.Return(["r4"]),
    ], None)
    arms = [n for n in node if isinstance(n, emit.If)]
    if not arms:
        failures.append("(a) the if node disappeared")
    else:
        if not store(arms[0].then_body, "r4"):
            failures.append("(a) the then-arm lost its store to r4")
        if not store(arms[0].else_body, "r4"):
            failures.append("(a) the else-arm lost its store to r4")
    ret = [n for n in node if isinstance(n, emit.Return)]
    if not ret or ret[0].exprs != ["r4"]:
        failures.append(f"(a) return r4 was rewritten to {ret[0].exprs if ret else None!r}")

    # (b) the value from before the if must not reach the read after the join
    node = optimize.optimize_body([
        emit.Stmt("local r4"),
        emit.Stmt("r4 = pcall"),
        emit.If("cond", [emit.Stmt("r4 = 1")], None),
        emit.Return(["r4"]),
    ], None)
    ret = [n for n in node if isinstance(n, emit.Return)]
    if not ret or "pcall" in " ".join(ret[0].exprs):
        failures.append(f"(b) return got the stale pre-if value: "
                        f"{ret[0].exprs if ret else None!r}")

    # (c) an arm whose store feeds a later read survives even if it is alone
    node = optimize.optimize_body([
        emit.Stmt("local r1, r4"),
        emit.Stmt("r4 = pcall"),
        emit.If("cond", [emit.Stmt("r4 = 7")], [emit.Stmt("r1 = 1")]),
        emit.Stmt("out = r4"),
    ], None)
    arms = [n for n in node if isinstance(n, emit.If)]
    if not arms or not store(arms[0].then_body, "r4"):
        failures.append("(c) the arm's store to the joined register was dropped")
    if not any(t.startswith("out = r4") for t in texts(node)):
        failures.append(f"(c) the read after the join lost its register: {texts(node)}")
    return failures


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    print("building the statement tree (before) ...")
    _protos_b, ctx_b, root_b = build()
    before = render(root_b)
    stmts_b = count_stmts(root_b.body)
    per_b = per_proto(root_b)

    print("building the statement tree (after) ...")
    _protos_a, ctx_a, root_a = build()
    ctx_a.opt_failures = []
    driver.run_optimizer(root_a, ctx_a)
    after = render(root_a)
    stmts_a = count_stmts(root_a.body)
    per_a = per_proto(root_a)

    os.makedirs(os.path.dirname(PREVIEW), exist_ok=True)
    with open(PREVIEW, "w", encoding="ascii", newline="\n") as fh:
        fh.write(after)

    regs_b = REG_TOKEN.findall(before)
    regs_a = REG_TOKEN.findall(after)
    print()
    print(f"statements   before {stmts_b:6d}   after {stmts_a:6d}   "
          f"delta {stmts_a - stmts_b:+d} ({(stmts_a - stmts_b) / stmts_b * 100:+.1f}%)")
    print(f"lines        before {len(before.splitlines()):6d}   "
          f"after {len(after.splitlines()):6d}")
    print(f"r<k> tokens  before {len(regs_b):6d}   after {len(regs_a):6d}")
    print(f"  distinct   before {len(set(regs_b)):6d}   after {len(set(regs_a)):6d}")

    examples = [n for n in ("f_32", "f_17", "f_12", "f_49") if n in per_b or n in per_a]
    print()
    print("per-function statements (before -> after):")
    for name in examples:
        b, a = per_b.get(name, 0), per_a.get(name, 0)
        print(f"  {name:8s} {b:5d} -> {a:5d}  ({a - b:+d})")

    proc = subprocess.run([LUAC, "-p", os.path.relpath(PREVIEW, ROOT)],
                          cwd=ROOT, capture_output=True, text=True)
    ok = proc.returncode == 0
    print()
    print(f"luac -p {os.path.relpath(PREVIEW, ROOT)}: "
          f"{'PASS' if ok else 'FAIL ' + (proc.stdout + proc.stderr).strip()}")

    if ctx_a.opt_failures:
        print(f"optimizer failures: {ctx_a.opt_failures}")
    else:
        print("optimizer failures: none")

    print()
    print("--- prototype 32 before ---------------------------------------")
    for line in body_text(root_b, "f_32"):
        print(line)
    print("--- prototype 32 after ----------------------------------------")
    for line in body_text(root_a, "f_32"):
        print(line)

    stats = optimize.Stats()
    optimize.optimize_body(list(root_a.body), None, stats)
    print()
    print("optimizer counters (second application, idempotence check):",
          dict(sorted(stats.counts.items())))

    # --- regressions for the join/arm fold (proto 30) --------------------
    print()
    unit = unit_checks()
    tail = body_text(root_a, "f_30")
    tail_text = "\n".join(tail)
    returned = re.findall(r"^\s*return (\S+)\s*$", tail_text, re.M)
    arms_r4 = tail_text.count("r4 = ")
    if returned and returned[-1] == "pcall_2":
        unit.append("(c) proto 30 returns the pre-if value pcall_2")
    if arms_r4 < 2:
        unit.append(f"(c) proto 30 lost an arm's store (arms write r4 {arms_r4}x)")
    print("--- prototype 30 tail (join regression) -----------------------")
    for line in tail[-10:]:
        print(line)
    if unit:
        print("REGRESSION CHECKS FAILED")
        for item in unit:
            print(" - " + item)
        return 1
    print("regression checks: passed (if/else join keeps both stores; "
          "proto 30 returns the joined register)")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
