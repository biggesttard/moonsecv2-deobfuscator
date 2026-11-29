"""Parse the flattened MoonSec V2 dispatcher into a table of case ranges.

The interpreter is `while true do e=n[d]; r=e[1]; <if/else ladder over r> end`.
The ladder is written as nested `while COND do ... end` blocks: an r-constrained
`while` is the "then" arm, an immediately following `while(a)/(const)==const do`
block is the "else" arm (its guard is a constant tautology that only stays true
because the then-arm zeroed `a`).

This module rebuilds the block tree from tokens, resolves each block's `r`
constraint, and reports which `r` values each leaf body covers. Nothing here
executes the sample.
"""
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import luatok

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRC = os.path.join(ROOT, "work", "sample_lua51.lua")
OUTDIR = os.path.join(ROOT, "out", "dispatch")

OPENER_KW = {"while", "if", "for", "function", "do", "repeat"}
BLOCK_END_KW = {"end"}


# --- expression evaluation -------------------------------------------------

class Expr:
    """Pratt parser for the arithmetic subset used by the dispatcher guards."""

    def __init__(self, toks):
        self.toks = toks
        self.i = 0

    def peek(self):
        return self.toks[self.i] if self.i < len(self.toks) else None

    def take(self):
        t = self.toks[self.i]
        self.i += 1
        return t

    def parse(self):
        node = self.binary(0)
        return node

    PREC = {"+": 1, "-": 1, "*": 2, "/": 2, "%": 2, "^": 3}

    def binary(self, min_prec):
        left = self.unary()
        while True:
            t = self.peek()
            if t is None or t.kind != "op" or t.text not in self.PREC:
                return left
            prec = self.PREC[t.text]
            if prec < min_prec:
                return left
            self.take()
            right = self.binary(prec + (0 if t.text != "^" else 0) + 1)
            left = ("bin", t.text, left, right)

    def unary(self):
        t = self.peek()
        if t is None:
            raise ValueError("unexpected end of expression")
        if t.kind == "op" and t.text == "-":
            self.take()
            return ("neg", self.unary())
        if t.kind == "op" and t.text == "(":
            self.take()
            node = self.binary(0)
            tk = self.take()
            if tk.text != ")":
                raise ValueError(f"expected ')' got {tk.text!r}")
            return node
        if t.kind == "number":
            self.take()
            return ("num", lua_number(t.text))
        if t.kind == "name":
            self.take()
            return ("var", t.text)
        raise ValueError(f"unsupported token in expression: {t.text!r}")


def lua_number(text):
    text = text.strip()
    if text.lower().startswith("0x") or text.lower().startswith("0X"):
        return int(text, 16)
    if any(ch in text for ch in ".eE"):
        return float(text)
    return int(text)


def lua_div(a, b):
    """Lua 5.1 division is IEEE double division, not integer division."""
    if b == 0:
        return float("inf") if a > 0 else float("-inf") if a < 0 else float("nan")
    return a / b


def lua_pow(a, b):
    return float(a) ** float(b)


def evaluate(node, env=None):
    env = env or {}
    if node[0] == "num":
        return node[1]
    if node[0] == "var":
        return env[node[1]]
    if node[0] == "neg":
        return -evaluate(node[1], env)
    op, a, b = node[1], evaluate(node[2], env), evaluate(node[3], env)
    if op == "+":
        return a + b
    if op == "-":
        return a - b
    if op == "*":
        return a * b
    if op == "/":
        return lua_div(a, b)
    if op == "%":
        return a - lua_div(a, b).__floor__() * b if b else float("nan")
    if op == "^":
        return lua_pow(a, b)
    raise ValueError(op)


# --- block structure ------------------------------------------------------

class Block:
    def __init__(self, kind, cond, parent, open_idx):
        self.kind = kind          # 'while' | 'if' | 'for' | 'function' | 'do'
        self.cond = cond          # list of tokens or None
        self.parent = parent
        self.open_idx = open_idx  # token index just after do/then
        self.close_idx = None     # token index of matching 'end'
        self.children = []

    def __repr__(self):
        return f"<{self.kind} {self.open_idx}..{self.close_idx}>"


def build_blocks(toks):
    """Pair block openers with their `end`, tracking nesting.

    `elseif`/`else` do not open a new block: they are clause markers of the
    enclosing `if`, so only the `if` is pushed.
    """
    stack = []
    blocks = []
    i = 0
    n = len(toks)
    while i < n:
        t = toks[i]
        if t.kind == "name" and t.text in OPENER_KW:
            kw = t.text
            if kw == "while":
                j = i + 1
                cond = []
                depth = 0
                while j < n:
                    tt = toks[j]
                    if tt.kind == "name" and tt.text == "do" and depth == 0:
                        break
                    if tt.kind == "op" and tt.text in "([{":
                        depth += 1
                    elif tt.kind == "op" and tt.text in ")]}":
                        depth -= 1
                    cond.append(tt)
                    j += 1
                b = Block("while", cond, stack[-1] if stack else None, j + 1)
                if stack:
                    stack[-1].children.append(b)
                stack.append(b)
                blocks.append(b)
                i = j + 1
                continue
            if kw == "for":
                j = i + 1
                depth = 0
                while j < n:
                    tt = toks[j]
                    if tt.kind == "name" and tt.text == "do" and depth == 0:
                        break
                    if tt.kind == "op" and tt.text in "([{":
                        depth += 1
                    elif tt.kind == "op" and tt.text in ")]}":
                        depth -= 1
                    j += 1
                b = Block("for", None, stack[-1] if stack else None, j + 1)
                if stack:
                    stack[-1].children.append(b)
                stack.append(b)
                blocks.append(b)
                i = j + 1
                continue
            if kw == "if":
                b = Block("if", None, stack[-1] if stack else None, i + 1)
                if stack:
                    stack[-1].children.append(b)
                stack.append(b)
                blocks.append(b)
                i += 1
                continue
            if kw == "function":
                # `function name(...)` or `function(...)`: parameter list then body
                b = Block("function", None, stack[-1] if stack else None, i + 1)
                if stack:
                    stack[-1].children.append(b)
                stack.append(b)
                blocks.append(b)
                i += 1
                continue
            if kw == "do":
                b = Block("do", None, stack[-1] if stack else None, i + 1)
                if stack:
                    stack[-1].children.append(b)
                stack.append(b)
                blocks.append(b)
                i += 1
                continue
            if kw == "repeat":
                b = Block("repeat", None, stack[-1] if stack else None, i + 1)
                if stack:
                    stack[-1].children.append(b)
                stack.append(b)
                blocks.append(b)
                i += 1
                continue
        if t.kind == "name" and t.text == "end":
            if stack:
                b = stack.pop()
                b.close_idx = i
            i += 1
            continue
        i += 1
    return blocks


# --- condition classification ---------------------------------------------

def split_comparison(cond):
    depth = 0
    for idx, t in enumerate(cond):
        if t.kind == "op" and t.text in "([{":
            depth += 1
        elif t.kind == "op" and t.text in ")]}":
            depth -= 1
        elif depth == 0 and t.kind == "op" and t.text in ("<=", ">=", "<", ">", "==", "~="):
            return cond[:idx], t.text, cond[idx + 1:]
    return None


def constraint(cond):
    """Return ('le', c) / ('gt', c) for `r` bounds, or None for opaque guards."""
    if not cond:
        return None
    parts = split_comparison(cond)
    if not parts:
        return None
    left, op, right = parts
    try:
        lnode = Expr(left).parse() if left else None
        rnode = Expr(right).parse() if right else None
    except ValueError:
        return None

    def is_r(node):
        return node is not None and node[0] == "var" and node[1] == "r"

    # `C >= r` bounds r above; `r > C` bounds it below. Keep the two directions
    # apart: reading them backwards silently shifts every case range.
    try:
        if is_r(rnode):
            val = evaluate(lnode)
            if op == ">=":
                return ("le", val)
            if op == ">":
                return ("le", val - 1)
            if op == "<=":
                return ("gt", val - 1)
            if op == "<":
                return ("gt", val)
        if is_r(lnode):
            val = evaluate(rnode)
            if op == ">=":
                return ("gt", val - 1)
            if op == ">":
                return ("gt", val)
            if op == "<=":
                return ("le", val)
            if op == "<":
                return ("le", val - 1)
    except (ValueError, KeyError, ZeroDivisionError):
        return None
    return None


def main():
    os.makedirs(OUTDIR, exist_ok=True)
    with open(SRC, encoding="utf-8") as fh:
        text = fh.read()
    toks = luatok.significant(luatok.tokenize(text))

    # Locate the dispatch loop head: `while true do e=n[d];r=e[...]`.
    def tok(i):
        return toks[i].text if i < len(toks) else None

    start = None
    for i in range(len(toks) - 14):
        if (tok(i) == "while" and tok(i + 1) == "true" and tok(i + 2) == "do"
                and tok(i + 3) == "e" and tok(i + 4) == "=" and tok(i + 5) == "n"
                and tok(i + 6) == "[" and tok(i + 7) == "d" and tok(i + 8) == "]"
                and tok(i + 9) == ";" and tok(i + 10) == "r" and tok(i + 11) == "="):
            start = i
            break
    if start is None:
        sys.exit("dispatch loop not found")
    print(f"dispatch loop at token {start} (char {toks[start].start})")

    sub = toks[start:]
    blocks = build_blocks(sub)
    root = blocks[0]
    print(f"blocks={len(blocks)} root span={root.open_idx}..{root.close_idx} children={len(root.children)}")

    def text_range(a, b):
        """Raw source slice of tokens [a, b), whitespace collapsed."""
        src = text[sub[a].start:sub[b].start]
        return " ".join(src.split())

    def classify(b, body_start):
        """'level' when the body descends into a nested arm, else 'case'.

        A level body is `a = a - a; a = (const); while ...`, a case body is
        `a = a - a; <handler statements>`.
        """
        i = body_start
        if i + 3 < len(sub) and sub[i].text == "a" and sub[i + 1].text == "=" \
                and sub[i + 2].text == "(" and sub[i + 3].kind == "number":
            return "level"
        return "case"

    def body_start_of(b):
        """Index just past the `a = a - a` marker that opens every arm body."""
        i = b.open_idx
        if i + 4 < len(sub) and [t.text for t in sub[i:i + 5]] == ["a", "=", "a", "-", "a"]:
            return i + 5
        return i

    def satisfies(rng, r):
        kind, val = rng
        return r <= val if kind == "le" else r > val

    # Enumerate cases with if/elseif semantics over the `r` value. Opaque guards
    # (`(a)/(const)==const`) are the else arms and keep the remaining value set,
    # so a terminal opaque arm is itself a case.
    cases = []

    def walk(b, allowed):
        for child in b.children:
            crng = constraint(child.cond)
            if crng is None:
                sel = set(allowed)
            else:
                sel = set(r for r in allowed if satisfies(crng, r))
            bstart = body_start_of(child)
            body = text_range(bstart, child.close_idx)
            kind = classify(child, bstart)
            if kind == "case":
                cases.append({
                    "values": sorted(sel),
                    "cond": crng,
                    "body": body,
                    "offset": sub[child.open_idx].start,
                })
            else:
                walk(child, sel)
            if crng is not None:
                allowed = allowed - sel
        return allowed

    walk(root, set(range(0, 256)))

    cases.sort(key=lambda c: c["values"])

    print(f"cases found: {len(cases)}")
    covered = set()
    for c in cases:
        covered |= set(c["values"])
    print(f"r values covered: {len(covered)}  min={min(covered)} max={max(covered)}")
    print(f"uncovered r values: {sorted(set(range(0, 256)) - covered)}")
    multi = [c for c in cases if len(c["values"]) > 1]
    print(f"cases with multiple r values: {len(multi)}")
    for c in multi[:10]:
        print(f"  values={c['values']} body={c['body'][:90]!r}")

    with open(os.path.join(OUTDIR, "cases.json"), "w", encoding="utf-8") as fh:
        json.dump(cases, fh, indent=1)
    print(f"wrote {os.path.join(OUTDIR, 'cases.json')}")


if __name__ == "__main__":
    main()
