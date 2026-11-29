"""Statement tree, Lua pretty-printer and the register-machine lowering.

The lowering is deliberately register level: a prototype's registers become Lua
locals `r<k>` and one IR op becomes zero or more Lua statements.  Nothing is
invented: identifiers come from the payload's own constants, globals are read
through `_ENV` (the VM's environment table `C`), and an upvalue is literally the
enclosing function's local (which is what the VM's open upvalues alias).

Folding is limited to what is provably safe:
  * `BOOL`/`BOOL_SKIP` become the literal the handler computes;
  * a *pure* definition (constant/table/global/upvalue load, move, arithmetic)
    whose register is read exactly once in the same basic block and is dead on
    block exit is substituted into that read;
  * `SELF` + `CALL` becomes a method call;
  * a `RET=-1` call is forwarded as the argument list of the call that consumes
    it (exactly Lua's multi-value rule).
"""

from __future__ import annotations

import json
import os
import re

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))

# The delivered source is comment-free; set True to keep the notes.
COMMENTS = False

LUA_KEYWORDS = {
    "and", "break", "do", "else", "elseif", "end", "false", "for", "function",
    "if", "in", "local", "nil", "not", "or", "repeat", "return", "then", "true",
    "until", "while",
}


# --- literals -------------------------------------------------------------

def quote(value):
    out = ['"']
    for ch in value:
        o = ord(ch)
        if ch == "\\":
            out.append("\\\\")
        elif ch == '"':
            out.append('\\"')
        elif ch == "\n":
            out.append("\\n")
        elif ch == "\r":
            out.append("\\r")
        elif ch == "\t":
            out.append("\\t")
        elif o < 32:
            out.append("\\%d" % o)
        elif o >= 127:
            # escape every non-ASCII byte so the emitted file is pure ASCII
            out.append("\\%d" % o)
        else:
            out.append(ch)
    out.append('"')
    return "".join(out)


def number(value):
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, int):
        return str(value)
    if value != value:
        return "(0/0)"
    if value in (float("inf"), float("-inf")):
        return "math.huge" if value > 0 else "-math.huge"
    text = repr(float(value))
    if "e" in text or "E" in text:
        mant, exp = re.split("[eE]", text)
        text = f"{mant}e{int(exp):+d}"
    return text


def literal(value):
    if value is None:
        return "nil"
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, str):
        return quote(value)
    if isinstance(value, (int, float)):
        return number(value)
    return quote(str(value))


def is_ident(name):
    return (isinstance(name, str) and bool(re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", name))
            and name not in LUA_KEYWORDS)


def global_expr(name):
    """A global reference: bare when it is a plain identifier, indexed otherwise."""
    if is_ident(name):
        return name
    return "_ENV[" + literal(name) + "]"


OPS = (" - ", " + ", " * ", " / ", " % ", " ^ ", " .. ", " and ", " or ",
       " == ", " ~= ", " <= ", " >= ", " < ", " > ")


def atom(base):
    """`base` as something that may be indexed directly."""
    text = base.strip()
    if not text:
        return text
    if text.startswith("-") or text.startswith("#") or text.startswith("not "):
        return "(" + text + ")"
    depth = 0
    quote = None
    i = 0
    while i < len(text):
        ch = text[i]
        if quote is not None:
            if ch == chr(92):
                i += 2
                continue
            if ch == quote:
                quote = None
        elif ch == chr(39) or ch == chr(34):
            quote = ch
        elif ch in "([{":
            depth += 1
        elif ch in ")]}":
            depth -= 1
        elif depth == 0 and any(text.startswith(op, i) for op in OPS):
            return "(" + text + ")"
        i += 1
    return text


def index_expr(base, key):
    base = atom(base)
    if is_ident(key):
        return base + "." + key
    return base + "[" + literal(key) + "]"


# --- statement tree -------------------------------------------------------

class Node:
    pass


class Stmt(Node):
    def __init__(self, text):
        self.text = text

    def render(self, level):
        return ["  " * level + self.text]


class Comment(Node):
    """A note attached to the lifted code.

    The delivered source is comment-free; these notes are kept in the tree (they
    carry the RAW/CLOSEUPVAL bookkeeping that REPORT.md accounts for) but render
    to nothing unless COMMENTS is enabled.
    """

    def __init__(self, text):
        self.text = text

    def render(self, level):
        if not COMMENTS:
            return []
        return ["  " * level + "-- " + self.text]


class RawLines(Node):
    def __init__(self, lines):
        self.lines = lines

    def render(self, level):
        if not COMMENTS:
            return ["  " * level + ln for ln in self.lines
                    if not ln.lstrip().startswith("--")]
        return ["  " * level + ln for ln in self.lines]


class FuncDef(Node):
    def __init__(self, name, params, body, local=True, note=None):
        self.name = name
        self.params = params
        self.body = body
        self.local = local
        self.note = note

    def render(self, level):
        pad = "  " * level
        lines = []
        if self.note and COMMENTS:
            lines.append(pad + "-- " + self.note)
        head = f"{'local ' if self.local else ''}function {self.name}({', '.join(self.params)})"
        lines.append(pad + head)
        lines += render_body(self.body, level + 1)
        lines.append(pad + "end")
        return lines


class If(Node):
    def __init__(self, cond, then_body, else_body=None):
        self.cond = cond
        self.then_body = then_body
        self.else_body = else_body

    def render(self, level):
        pad = "  " * level
        lines = [f"{pad}if {self.cond} then"]
        lines += render_body(self.then_body, level + 1)
        body = self.else_body
        while body:
            if len(body) == 1 and isinstance(body[0], If):
                inner = body[0]
                lines.append(f"{pad}elseif {inner.cond} then")
                lines += render_body(inner.then_body, level + 1)
                body = inner.else_body
            else:
                lines.append(f"{pad}else")
                lines += render_body(body, level + 1)
                body = None
        lines.append(f"{pad}end")
        return lines


class While(Node):
    def __init__(self, cond, body):
        self.cond = cond
        self.body = body

    def render(self, level):
        pad = "  " * level
        lines = [f"{pad}while {self.cond} do"]
        lines += render_body(self.body, level + 1)
        lines.append(f"{pad}end")
        return lines


class NumFor(Node):
    def __init__(self, var, start, limit, step, body, pre):
        self.var = var
        self.start = start
        self.limit = limit
        self.step = step
        self.body = body
        self.pre = pre

    def render(self, level):
        pad = "  " * level
        lines = [f"{pad}for {self.var} = {self.start}, {self.limit}, {self.step} do"]
        lines += render_body(list(self.pre) + list(self.body), level + 1)
        lines.append(f"{pad}end")
        return lines


class GenFor(Node):
    def __init__(self, vars_, exprs, body, pre):
        self.vars = vars_
        self.exprs = exprs
        self.body = body
        self.pre = pre

    def render(self, level):
        pad = "  " * level
        lines = [f"{pad}for {', '.join(self.vars)} in {', '.join(self.exprs)} do"]
        lines += render_body(list(self.pre) + list(self.body), level + 1)
        lines.append(f"{pad}end")
        return lines


class Break(Node):
    def render(self, level):
        return ["  " * level + "break"]


class Return(Node):
    def __init__(self, exprs=None):
        self.exprs = exprs or []

    def render(self, level):
        pad = "  " * level
        if not self.exprs:
            return [pad + "return"]
        return [pad + "return " + ", ".join(self.exprs)]


class DoBlock(Node):
    def __init__(self, body):
        self.body = body

    def render(self, level):
        pad = "  " * level
        lines = [pad + "do"]
        lines += render_body(self.body, level + 1)
        lines.append(pad + "end")
        return lines


class If_PC(Node):
    """`if cond then _pc = a else _pc = b end` used by the pc machine."""

    def __init__(self, cond, a, b):
        self.cond = cond
        self.a = a
        self.b = b

    def render(self, level):
        pad = "  " * level
        return [f"{pad}if {self.cond} then",
                f"{pad}  _pc = {self.a}",
                f"{pad}else",
                f"{pad}  _pc = {self.b}",
                f"{pad}end"]


class Dispatch(Node):
    """Unstructured fallback: an explicit program-counter machine for a region."""

    def __init__(self, note, entry, arms):
        self.note = note
        self.entry = entry
        self.arms = arms  # (block id, body list, kind, target)

    def render(self, level):
        pad = "  " * level
        lines = [pad + "-- " + self.note,
                 pad + "local _pc = " + str(self.entry),
                 pad + "while true do"]
        first = True
        for label_id, body, kind, target in self.arms:
            kw = "if" if first else "elseif"
            lines.append(f"{pad}  {kw} _pc == {label_id} then")
            lines += render_body(body, level + 2)
            if kind == "goto":
                lines.append(f"{pad}    _pc = {target}")
            elif kind == "end":
                lines.append(f"{pad}    break")
            # kind == "plain": the body transfers control itself (return / _pc set)
            first = False
        lines.append(f"{pad}  else")
        lines.append(f"{pad}    break")
        lines.append(f"{pad}  end")
        lines.append(f"{pad}end")
        return lines


def render_body(body, level):
    lines = []
    for node in body:
        if node is None:
            continue
        if isinstance(node, FuncDef) and lines and lines[-1].strip():
            lines.append("")
        lines.extend(node.render(level))
        if isinstance(node, FuncDef):
            lines.append("")
    while lines and not lines[-1].strip():
        lines.pop()
    return lines


# --- handler snippet access ------------------------------------------------

def _split_args(text):
    parts, depth, cur = [], 0, []
    for ch in text:
        if ch in "([{":
            depth += 1
        elif ch in ")]}":
            depth -= 1
        if ch == "," and depth == 0:
            parts.append("".join(cur))
            cur = []
        else:
            cur.append(ch)
    parts.append("".join(cur))
    return parts


class Snippets:
    """The verbatim dispatcher snippet of each op, for operand-form decisions.

    The IR keeps the chunk label and the snippet index `k`, so the exact handler
    text of every op is recoverable from `out/dispatch/opcodes.json`; that is
    what decides, e.g., whether a `CALL` passes `l[A+1]`, `l[A+1..field3]` or
    `l[A+1..top]`, which the op name alone does not say.
    """

    SPLIT = re.compile(r"d=d\+o;e=n\[d\];")

    def __init__(self, path=None):
        path = path or os.path.join(ROOT, "out", "dispatch", "opcodes.json")
        rows = json.load(open(path, encoding="utf-8"))
        self.parts = {r["value"]: self.SPLIT.split(r["body"]) for r in rows}

    def text(self, op):
        parts = self.parts.get(op["label"])
        if parts is None or op["k"] >= len(parts):
            return ""
        return parts[op["k"]]

    def call_argform(self, op):
        """'none' | 'one' | 'range' | 'top' | 'unknown'."""
        inner = self._call_args(self.text(op))
        if inner is None:
            return "unknown"
        inner = inner.strip()
        if not inner:
            return "none"
        if inner.startswith("N("):
            depth = 0
            for idx, ch in enumerate(inner):
                if ch == "(":
                    depth += 1
                elif ch == ")":
                    depth -= 1
                    if depth == 0:
                        inner = inner[: idx + 1]
                        break
            parts = _split_args(inner[2:-1])
            last = parts[-1].strip() if parts else ""
            return "top" if last == "j" else "range"
        return "one"

    @staticmethod
    def _call_args(text):
        for m in re.finditer(r"\]\(", text):
            start = m.end() - 1
            depth = 0
            for idx in range(start, len(text)):
                ch = text[idx]
                if ch == "(":
                    depth += 1
                elif ch == ")":
                    depth -= 1
                    if depth == 0:
                        return text[start + 1: idx]
        return None

    def results_multi(self, op):
        return "y(l[" in self.text(op)

    def field_is_reg(self, op, field):
        """True when the handler snippet loads that field as a register.

        Some op names cover two snippets (`l[e[3]]*e[4]` and `l[e[3]]*l[e[4]]`
        are both `MUL`), so the role of an operand is read off the snippet.
        """
        return f"l[e[{field}]]" in self.text(op)

    def k_const_first(self, op):
        """True when the handler compares a constant against a register."""
        return bool(re.search(r"if\s*\(?\s*e\[2\]\s*<", self.text(op)))


# --- the lowering ---------------------------------------------------------

STABLE_GLOBAL = re.compile(r"^_ENV(?:\.\w+|\[\d+\])+$")
WRITTEN_GLOBALS = {"__secureeq", "FRLjmfMcurfb", "pCESKFYP"}


def stable_global(expr):
    """A pure global path that no statement in the payload ever overwrites."""
    if not STABLE_GLOBAL.match(expr):
        return False
    root = re.split(r"[.\[]", expr[5:])[0]
    return root not in WRITTEN_GLOBALS

class Lifter:
    """Lowers the ops of one basic block into Lua statements."""

    def __init__(self, proto, ctx, upvals=None):
        self.p = proto
        self.ctx = ctx
        self.snips = ctx.snips
        self.upvals = list(upvals or [])
        # An upvalue is the enclosing function's local (the VM's open upvalue
        # aliases that register slot), so this function's own registers must not
        # reuse those names: Lua would resolve the reference to the local and
        # silently drop the capture.
        self.shadow = {name for name in self.upvals if name}
        self.live_in, self.live_out = proto.block_liveness()

    def reg(self, r):
        name = f"r{r}"
        return name if name not in self.shadow else f"r{r}_{self.p.index}"

    def upval(self, n):
        if n >= len(self.upvals) or self.upvals[n] is None:
            return f"u{n}"
        return self.upvals[n]

    # -- block walk --------------------------------------------------------
    def lift_block(self, bid, include_terminator=False):
        self.out = []
        self.pend = {}
        self.hint = {}
        self.multi = None
        self.remaining = {}
        self.liveout = self.live_out[bid]
        blk = self.p.blocks[bid]
        positions = list(range(blk.start, blk.end))
        if not include_terminator and positions:
            last = self.p.order_op(positions[-1])
            if _is_terminator(last):
                positions = positions[:-1]
        for p in positions:
            for r in _reads(self.p.order_op(p), self.p.snips):
                self.remaining[r] = self.remaining.get(r, 0) + 1
        # Per-position read/write sets: a pending pure value is only worth
        # inlining when the register is read exactly once before being
        # overwritten again. Block-wide read counts do not capture that (a
        # scratch register is reused by unrelated code later in the block), which
        # is why chained `r = ...; r = r.field` sequences survived.
        self.positions = positions
        self.pos_index = {p: i for i, p in enumerate(positions)}
        self.reads_at = {}
        self.writes_at = {}
        for p in positions:
            op = self.p.order_op(p)
            self.reads_at[p] = _reads(op, self.p.snips)
            self.writes_at[p] = set(_writes(op, self.p.snips))
        self.uses_left = {}
        self.uses_left_over = {}
        for p in positions:
            self.lift_op(p)
        # A pending multret window survives into the block's terminator when that
        # terminator can consume it (`return <window>` / tail call).
        term = None
        if blk.end > blk.start:
            term = self.p.order_op(blk.last)["op"]
        if term not in ("RETURN_MULTI", "TAILCALL", "RETURN"):
            self.flush_multi()
        return [n for n in self.out if n is not None]

    def uses_until_write(self, pos, r):
        """(reads of `r` until something overwrites it, overwritten-in-block?).

        The second element matters for inlining: a register that is live out of
        the block can still be inlined when the block overwrites it before it
        ends, because the pending value cannot be observed afterwards.
        """
        start = self.pos_index.get(pos)
        if start is None:
            return 0, False
        n = 0
        for q in self.positions[start + 1:]:
            n += sum(1 for x in self.reads_at[q] if x == r)
            if r in self.writes_at[q]:
                return n, True
        return n, False

    def lift_terminator(self, pos):
        keep = self.multi
        self.out = []
        self.pend = {}
        self.hint = {}
        self.multi = keep
        self.remaining = {}
        self.liveout = set()
        op = self.p.order_op(pos)
        if _is_return(op):
            self.lift_op(pos)
        self.flush_multi()
        return [n for n in self.out if n is not None]

    # -- value plumbing ----------------------------------------------------
    def val(self, r):
        entry = self.pend.get(r)
        if entry is not None:
            expr, idx = entry
            left = self.uses_left.get(r)
            if left is None:
                left = self.remaining.get(r, 0) - 1
            else:
                left -= 1
                self.uses_left[r] = max(0, left)
            overwritten = self.uses_left_over.get(r, False)
            if left <= 0 and (r not in self.liveout or overwritten) and self.out[idx] is not None:
                self.out[idx] = None
                del self.pend[r]
                self.ctx.count_fold(self.p.index, "register value inlined into its only use")
                return expr
            self.pend.pop(r, None)
            return self.reg(r)
        if r in self.remaining:
            self.remaining[r] = max(0, self.remaining[r] - 1)
        return self.reg(r)

    def setreg(self, r, expr, pure=True):
        self.pend.pop(r, None)
        self.hint.pop(r, None)
        self.out.append(Stmt(f"{self.reg(r)} = {expr}"))
        idx = len(self.out) - 1
        if pure:
            self.pend[r] = (expr, idx)
            self.uses_left[r], self.uses_left_over[r] = self.uses_until_write(self.cur_pos, r)
        else:
            self.invalidate()
        return idx

    def invalidate(self):
        """Drop pending values that a side effect could have changed.

        Values that are pure global paths survive: the payload only ever assigns
        three globals, so `_ENV.math.abs` cannot be invalidated by a call or a
        table store. Everything register-derived dies.
        """
        for r in list(self.pend):
            expr = self.pend[r][0]
            if stable_global(expr):
                continue
            self.pend.pop(r, None)
            self.uses_left.pop(r, None)
            self.uses_left_over.pop(r, None)
        # A hint pairs two statements; any effect in between can invalidate the
        # method lookup, so hints do not survive side-effecting statements.
        self.hint.clear()

    def emit(self, text):
        """Emit a side-effecting statement and drop the values it may change."""
        self.out.append(Stmt(text))
        self.invalidate()
        return len(self.out) - 1

    def comment(self, text):
        self.out.append(Comment(text))

    def mark_fold(self, pos):
        self.ctx.mark(self.p.index, pos, "fold")

    def flush_multi(self):
        if self.multi is None:
            return
        base, text, pos = self.multi
        self.multi = None
        self.comment("UNRESOLVED multret: the results of this call spill into "
                     f"r{base}.. and are not consumed by an adjacent call")
        self.out.append(Stmt(text))
        if pos is not None:
            self.ctx.note_unresolved(self.p.index, pos, "multret window")
            self.ctx.mark(self.p.index, pos, "stmt")

    # -- dispatch ----------------------------------------------------------
    def lift_op(self, pos):
        op = self.p.order_op(pos)
        name = op["op"]
        a = op["args"]
        self.cur_pos = pos
        if self.multi is not None and name not in ("CALL", "CALLTOP", "CALLFIXED",
                                                  "TAILCALL", "RETURN_MULTI"):
            self.flush_multi()
        handler = getattr(self, "op_" + name, None)
        if handler is None:
            self.ctx.note_unresolved(self.p.index, pos, f"op {name}")
            self.out.append(Comment(f"NOT LOWERED: {name} {a!r}"))
        else:
            handler(op, a, pos)
        # Anything this op wrote is no longer represented by a pending value.
        for r in self.writes_at.get(pos, ()):
            if r not in self.pend:
                self.uses_left.pop(r, None)
        self.ctx.mark(self.p.index, pos, "stmt")

    # data movement -------------------------------------------------------
    def op_MOVE(self, op, a, pos):
        if a[0] == a[1]:
            # `l[A] = l[A]` - a no-op the VM still executes; nothing to emit
            self.ctx.mark(self.p.index, pos, "fold")
            self.ctx.count_fold(self.p.index, "self-move")
            return
        self.setreg(a[0], self.val(a[1]))

    def op_LOADK(self, op, a, pos):
        self.setreg(a[0], literal(a[1]))

    def op_BOOL(self, op, a, pos):
        self.setreg(a[0], "true" if a[1] not in (0, False, None) else "false")

    def op_BOOL_SKIP(self, op, a, pos):
        self.setreg(a[0], "true" if a[1] not in (0, False, None) else "false")

    def op_NEWTABLE(self, op, a, pos):
        self.setreg(a[0], "{}")

    def op_GETFIELD(self, op, a, pos):
        self.setreg(a[0], index_expr(self.val(a[1]), a[2]))

    def op_GETIDX(self, op, a, pos):
        self.setreg(a[0], f"{self.val(a[1])}[{self.val(a[2])}]")

    def op_SETFIELD(self, op, a, pos):
        target = self.val(a[0])
        value = self.val(a[2])
        self.emit(f"{index_expr(target, a[1])} = {value}")

    def op_SETFIELDK(self, op, a, pos):
        self.emit(f"{index_expr(self.val(a[0]), a[1])} = {literal(a[2])}")

    def op_SETIDX(self, op, a, pos):
        target = self.val(a[0])
        key = self.val(a[1])
        value = self.val(a[2])
        self.emit(f"{target}[{key}] = {value}")

    def op_SETIDXK(self, op, a, pos):
        target = self.val(a[0])
        key = self.val(a[1])
        self.emit(f"{target}[{key}] = {literal(a[2])}")

    # globals / upvalues --------------------------------------------------
    def op_GETGLOBAL(self, op, a, pos):
        self.setreg(a[0], global_expr(a[1]))

    def op_SETGLOBAL(self, op, a, pos):
        self.emit(f"{global_expr(a[0])} = {self.val(a[1])}")

    def op_GETUPVAL(self, op, a, pos):
        self.setreg(a[0], self.upval(a[1]))

    def op_SETUPVAL(self, op, a, pos):
        self.emit(f"{self.upval(a[0])} = {self.val(a[1])}")

    # arithmetic ----------------------------------------------------------
    def _bin(self, a, sym, left, right):
        self.setreg(a[0], f"{left} {sym} {right}")

    def _right(self, op, a):
        """Second arithmetic operand: register or inline constant."""
        if self.snips.field_is_reg(op, 4):
            return self.val(a[2])
        return literal(a[2])

    def op_ADD(self, op, a, pos):
        self._bin(a, "+", self.val(a[1]), self._right(op, a))

    def op_SUB(self, op, a, pos):
        self._bin(a, "-", self.val(a[1]), self._right(op, a))

    def op_MUL(self, op, a, pos):
        self._bin(a, "*", self.val(a[1]), self._right(op, a))

    def op_DIV(self, op, a, pos):
        self._bin(a, "/", self.val(a[1]), self._right(op, a))

    def op_MOD(self, op, a, pos):
        self._bin(a, "%", self.val(a[1]), self._right(op, a))

    def op_POW(self, op, a, pos):
        self._bin(a, "^", self.val(a[1]), self._right(op, a))

    def op_ADDK(self, op, a, pos):
        self._bin(a, "+", self.val(a[1]), literal(a[2]))

    def op_SUBK(self, op, a, pos):
        self._bin(a, "-", self.val(a[1]), literal(a[2]))

    def op_MULK(self, op, a, pos):
        self._bin(a, "*", literal(a[1]), self.val(a[2]))

    def op_DIVK(self, op, a, pos):
        self._bin(a, "/", self.val(a[1]), literal(a[2]))

    def op_MODK(self, op, a, pos):
        self._bin(a, "%", self.val(a[1]), literal(a[2]))

    def op_POWK(self, op, a, pos):
        self._bin(a, "^", self.val(a[1]), literal(a[2]))

    def op_NOT(self, op, a, pos):
        self.setreg(a[0], f"not {self.val(a[1])}")

    def op_LEN(self, op, a, pos):
        self.setreg(a[0], f"#{self.val(a[1])}")

    def op_CONCAT(self, op, a, pos):
        parts = [self.val(r) for r in range(a[1], a[2] + 1)]
        self.setreg(a[0], " .. ".join(parts))

    # closures -------------------------------------------------------------
    def op_CLOSURE(self, op, a, pos):
        cells = []
        for kind, idx in op.get("upvalues") or []:
            cells.append(self.reg(idx) if kind == "REG" else self.upval(idx))
        name, node = self.ctx.make_closure(self.p.index, a[1], cells, pos)
        self.out.append(node)
        # Creating a closure has no side effects: keep other pending values and
        # hints alive so the surrounding method call can still be folded.
        self.setreg(a[0], name, pure=True)

    def op_CLOSEUPVAL(self, op, a, pos):
        self.ctx.mark(self.p.index, pos, "fold")
        self.ctx.count_fold(self.p.index, "upvalue close (no Lua spelling needed)")
        self.out.append(Comment(
            f"close open upvalues at register >= {a[0]}: each capture is materialised "
            f"at its CLOSURE site, so there is nothing to close here"))

    def op_CLOSE(self, op, a, pos):
        self.emit(", ".join(self.reg(r) for r in range(a[0], a[1] + 1)) + " = nil")

    # calls ----------------------------------------------------------------
    def op_SELF(self, op, a, pos):
        base = a[0]
        obj = self.val(a[1])
        self.pend.pop(base, None)
        self.pend.pop(base + 1, None)
        self.out.append(Stmt(f"{self.reg(base + 1)} = {obj}"))
        i1 = len(self.out) - 1
        self.out.append(Stmt(f"{self.reg(base)} = {index_expr(obj, a[2])}"))
        i2 = len(self.out) - 1
        self.hint[base] = (obj, a[2], i1, i2, pos, a[1])

    def _take_hint(self, base):
        hint = self.hint.pop(base, None)
        if hint is None:
            return None
        obj, key, i1, i2, hpos, objreg = hint
        if self.out[i1] is None or self.out[i2] is None:
            return None
        # The hint is only valid while nothing rewrote the receiver object or the
        # two registers the SELF filled in.
        watched = {base, base + 1, objreg}
        for q in self._positions_between(hpos, self.cur_pos):
            if self.writes_at.get(q, set()) & watched:
                return None
        self.out[i1] = None
        self.out[i2] = None
        self.ctx.count_fold(self.p.index, "SELF+method call")
        if is_ident(key):
            return f"{obj}:{key}"
        return f"{obj}[{literal(key)}]"

    def _positions_between(self, start_pos, end_pos):
        a = self.pos_index.get(start_pos)
        b = self.pos_index.get(end_pos)
        if a is None or b is None or b <= a:
            return []
        return self.positions[a + 1:b]

    def _func(self, base):
        method = self._take_hint(base)
        if method is not None:
            return method, True
        return self.val(base), False

    def _args(self, base, form, last, method, pos=None):
        start = base + 2 if method else base + 1
        args = []
        tail = None
        if form == "none":
            pass
        elif form == "one":
            # The single operand of the `one` call form is `l[A+1]`.  For a method
            # call that operand *is* the receiver, which the `:` form supplies
            # implicitly, so the call has no explicit arguments.
            if not method:
                args.append(self.val(start))
        elif form == "range":
            stop = last if isinstance(last, int) else start - 1
            args.extend(self.val(r) for r in range(start, stop + 1))
        elif form == "top":
            if self.multi is not None:
                if self.multi[0] > start:
                    args.extend(self.val(r) for r in range(start, self.multi[0]))
                tail = self.multi[1]
                self.ctx.mark(self.p.index, self.multi[2], "fold")
                self.ctx.count_fold(self.p.index, "multret results forwarded as arguments")
                self.multi = None
            else:
                args.extend(self.val(r) for r in range(start, start + 2))
                if pos is not None:
                    self.ctx.note_unresolved(self.p.index, pos, "argument window")
        else:
            raise AssertionError(f"unhandled argument form {form!r}")
        if tail is not None:
            args.append(tail)
        return args

    def op_CALL(self, op, a, pos):
        base, last, ret = a[0], a[1], a[2]
        form = self.snips.call_argform(op)
        if form == "unknown":
            self.ctx.note_unresolved(self.p.index, pos, "call operand form")
            form = "range"
        if form != "top" and self.multi is not None:
            self.flush_multi()
        func, method = self._func(base)
        args = self._args(base, form, last, method, pos)
        call = f"{func}({', '.join(args)})"
        self.pend.clear()
        self.pend.pop(base, None)
        if ret == -1:
            self.multi = (base, call, pos)
            self.ctx.mark(self.p.index, pos, "fold")
            return
        if ret == 0:
            self.emit(call)
        else:
            self.setreg(base, call, pure=False)

    def op_CALLTOP(self, op, a, pos):
        base = a[0]
        func, method = self._func(base)
        args = self._args(base, "top", None, method, pos)
        call = f"{func}({', '.join(args)})"
        self.pend.clear()
        if self.multi is not None:
            call = f"{call}  -- multret chain"
            self.flush_multi()
        if a[1] == 0:
            self.emit(call)
        else:
            self.setreg(base, call, pure=False)

    def op_CALLFIXED(self, op, a, pos):
        base, last = a[0], a[1]
        func, method = self._func(base)
        args = self._args(base, "one", None, method, pos)
        targets = ", ".join(self.reg(r) for r in range(base, last + 1))
        self.pend.clear()
        self.out.append(Stmt(f"{targets} = {func}({', '.join(args)})"))
        self.ctx.count_fold(self.p.index, "fixed result window")
        self.pend.clear()
        self.hint.clear()

    def op_TAILCALL(self, op, a, pos):
        base, last = a[0], a[1]
        form = self.snips.call_argform(op)
        if form == "unknown":
            form = "range"
        func, method = self._func(base)
        args = self._args(base, form, last, method, pos)
        self.out.append(Return([f"{func}({', '.join(args)})"]))
        self.pend.clear()

    def op_RETURN(self, op, a, pos):
        if len(a) == 1 and a[0] == 0:
            self.out.append(Return())
        elif len(a) == 1:
            self.ctx.note_unresolved(self.p.index, pos, "return value window")
            self.out.append(Return([self.reg(a[0])]))
        else:
            self.out.append(Return([self.val(a[0])]))

    def op_RETURN_MULTI(self, op, a, pos):
        if self.multi is not None:
            base, text, pend_pos = self.multi
            self.multi = None
            # `do return unpack(l, A, j) end`: the window is the registers from A
            # up to the multret call's base, then every result of that call - which
            # is exactly `return rA, ..., <call>`, since Lua expands a trailing call.
            exprs = [self.reg(r) for r in range(a[0], base)]
            exprs.append(text)
            self.ctx.mark(self.p.index, pend_pos, "fold")
            self.ctx.count_fold(self.p.index, "multret return window")
            self.out.append(Return(exprs))
            return
        self.ctx.note_unresolved(self.p.index, pos, "return value window")
        self.out.append(Return([self.reg(a[0])]))

    # raw -------------------------------------------------------------------
    def op_RAW(self, op, a, pos):
        text = op.get("raw", "")
        self.out.append(RawLines([
            "-- RAW dispatcher snippet, kept verbatim (MoonSec's inert write into its own",
            "-- instruction record; it touches VM internals that have no lifted form):",
            f"--   {text}",
        ]))
        self.ctx.count_fold(self.p.index, "raw handler kept verbatim")


def _is_terminator(op):
    import cfg

    return cfg.is_terminator(op)


def _is_return(op):
    import cfg

    return cfg.is_return(op)


def _reads(op, snips=None):
    import cfg

    return cfg.op_reads(op, snips)


def _writes(op, snips=None):
    import cfg

    return cfg.op_writes(op, snips)
