"""Readability optimiser over the lifted statement tree.

The lifter in `emit.py` is a faithful *register-machine transcription*: one IR op
becomes one Lua statement, so an idiom such as

    r1 = math.abs ; r2 = string.split(r0, "_") ; r1 = r1(r2[2])

is spelled out as three statements (and older revisions emitted seven).  This
module rewrites such runs into the single statement a reader expects,

    r1 = math.abs(string.split(r0, "_")[2])

without changing what the program does.  It works on the *statement tree*
(`emit.Node` objects, after structuring/lifting and before rendering), one
function body at a time, and returns new node lists (nothing is mutated in
place, so the caller can keep the unoptimised tree for comparison).

Public API
----------
    optimize_body(nodes, ctx=None) -> nodes
        Optimise one function body.  `nodes` is the list the driver puts in a
        `FuncDef.body` (declarations included); a `FuncDef` node itself is also
        accepted, so its parameters count as declared.  `ctx` is optional; a
        `decompile.Context` is understood, and `ctx.opt_facts` (a `Globals`) is
        used when present.  Nested function bodies are optimised recursively.

    optimize_program(funcdef, ctx=None) -> funcdef
        Compute the whole-program facts (which globals the payload writes), then
        optimise `funcdef.body` and every nested body.  Preferred from a driver
        that holds the whole tree.

    Globals                          facts about global writes (see below)
    RULES                            per-transformation switches
    python -m deobfuscator.lift.optimize --selftest   unit checks
    python -m deobfuscator.lift.optimize --rules      show the switches

Every transformation can be switched off with an environment variable
`OPT_NO_<rule>=1` (`ENV`, `PROPAGATE`, `CHAIN`, `DCE`, `FOLD`,
`DROP_SELF_ASSIGN`), which is how the behavioural harness is bisected.

Transformations, in the order the pass applies them
---------------------------------------------------
1. **`_ENV` flattening.**  The emitted header is `local _ENV = _G`, so
   `_ENV.math` and `math` are the same lvalue.  `Index(_ENV, "name")` becomes
   `Name("name")` wherever `name` is an identifier and is not itself a local in
   scope (otherwise the rewrite would capture a local instead of the global).
   `_ENV[<dynamic>]` is left alone: its value need not be a legal field name.

2. **Copy propagation / value numbering.**  In a straight-line region a
   single-definition pure store to a register (`r<k> = <expr>`) is remembered
   and the expression is substituted at the register's reads; the store is then
   dropped once no read of the register survives (see 4).  A store whose value
   is a *call* is treated much more carefully, because substituting it moves the
   call: it is only remembered when the register is read exactly once before it
   is overwritten and is dead outside the region, so the call is neither
   duplicated nor drowned.  Substitution is positional - it is only allowed at a
   read still dominated by the definition, and a call is only moved when no
   effect lies between the definition and the read, either as another statement
   with effects (a counter per region) or as a sibling sub-expression evaluated
   earlier inside the same statement (a left-to-right `passed` flag that follows
   Lua's own evaluation order: callee before arguments, left before right).

   A store is never remembered when its right side reads the target register
   itself (`r5 = r5 + 1` is not a value of `r5`), when it is a table
   constructor (a fresh table has an identity, so two evaluations are not the
   same value and a later field write would hit a different table), or when it
   mentions `...` (multi-value semantics).

3. **Chained field folding.**  This falls out of 2 as long as the chain is
   re-entered by the same register: `x = t.k` then `x = x.j` becomes
   `x = t.k.j`; `x = f` then `x = x(a)` becomes `x = f(a)`; `x = t` then
   `x = x[k]` becomes `x = t[k]`; a receiver temp disappears into the
   `obj:method(...)` spelling.  Assignment *targets* are never substituted:
   `r5 = {}` followed by `r5.x = 1` must keep writing the table `r5` holds.

4. **Dead store elimination.**  A register store that no surviving read can see
   is removed, provided its right side is effect free (no call).  A store whose
   right side *is* a call is removed only when the call was inlined at its
   single read (then removing the store merely moves the call to that read,
   which is where its effect now happens); otherwise the store is kept, because
   dropping it would drop the call.

5. **Local cleanup.**  `x = x` disappears when `x` is a plain local (a global
   assignment could fire a metatable's `__newindex`, so it stays).  `local`
   declarations are never invented, never removed and never merged across
   blocks; an `If` emptied by 4 is kept, and `emit.render_body` spells it
   `-- (no statements)`, because control flow is not restructured here.

6. **Constant folding.**  `"a" .. "b"`, numeric `+ - * / % ^` (Lua 5.1
   arithmetic: every number is a double, `%` is `a - floor(a/b)*b`, `^` is
   `pow`), `#` of a string literal, `not` of a literal, literal comparisons and
   `and`/`or` with a literal left operand.  Division/modulo by zero and a
   negative base with a fractional exponent produce the IEEE results the C
   library produces (`inf`, `nan`) rather than raising.  A folded literal is
   re-printed exactly (Python `repr` round-trips the double), and every
   re-rendered expression is parenthesised by Lua's precedence table, which the
   self test checks by re-parsing its own output.

7. **Declaration hygiene.**  `local` declarations of the lifter are kept
   verbatim; the pass only ever removes whole statements it can prove dead.

Invalidation rules (when remembered values are forgotten)
--------------------------------------------------------
The environment is per straight-line region.  It is dropped, in full, at: a
`FuncDef` (its body is a different scope and may write enclosing registers as
upvalues), a `DoBlock` boundary, a `Dispatch` pc machine, an `If_PC`, a
`RawLines` node that carries real code (the lifter's `-- RAW ...` blocks are
comments, so those are transparent), and any statement that could not be parsed.
Inside a region:

* a write to a name kills every entry for that name *and* every entry whose
  expression reads that name (value numbering, so `r2 = 50 * r1` dies when `r1`
  is rewritten);
* a statement with an *effect* - a call anywhere in it, or an assignment to
  something the body does not declare (a table field, an upvalue, a global) -
  kills every entry whose expression performs a memory read (`t.k`, `t[i]`, an
  upvalue, a global), because re-reading it later could observe the effect, and
  it bumps the effect counter that gates moving a call;
* an *upvalue write* counts as an effect: `r2 = x` inside a nested body writes
  the enclosing function's register, so it is memory-visible there;
* a register that any nested function can write through an upvalue is
  **volatile**: it is never remembered, never dropped, and every entry that
  depends on it is forgotten at any call (a call may enter the closure);
* a `Comment` is transparent.  The one comment with meaning, the lifter's
  `UNRESOLVED multret: ... spill into r<base>..`, also kills every register
  entry with an index >= base, since the call's result window overwrites them;
* `structure._Seq` (a node that renders siblings in place, used for condition
  chains) is spliced into the enclosing body: it is neither a scope nor a
  barrier;
* loop bodies are separate regions.  A `while` condition may only be rewritten
  with entries that read no memory, that the body does not rewrite, and whose
  dependencies the body does not rewrite, because it is evaluated once per
  iteration.

One documented assumption
-------------------------
A *global path* read (`math.abs`, `string.split`, ...) is propagated across a
call when the payload never writes that global - checked program-wide by
`Globals` from the tree, or, for a lone body, from that body's own writes (see
`optimize_body`).  This assumes an opaque call does not rebind a library global
the payload itself never rebinds; the same assumption is already made by the
lifter when it inlines a global load into its only use.  If the program contains
any dynamic global write (`_ENV[<expr>] = ...`) the assumption is switched off
and such reads are treated like any other memory read.

What is deliberately *not* done
-------------------------------
no register renaming, no control-flow restructuring, no reordering of
side-effecting statements, no removal of `-- RAW` comments or of any other
comment the lifter emitted, no removal of `local` declarations, no merging of
scopes, and no re-formatting beyond the statements the pass actually rewrote (an
untouched statement keeps its original text).
"""
from __future__ import annotations

import math
import os
import re
import sys

try:  # the statement classes live next to this file
    import emit
except ImportError:  # pragma: no cover - direct script execution
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    import emit

__all__ = ["optimize_body", "optimize_program", "Globals", "Scope", "Stats",
           "RULES"]

# Every rewrite can be switched off individually (environment variables
# `OPT_NO_<RULE>=1`), which is how the behavioural harness is bisected.  All
# rules are on by default; `python optimize.py --rules` prints the table.
RULES = {
    "ENV": True,          # `_ENV.x` -> `x`
    "PROPAGATE": True,    # copy propagation / value numbering / chain folding
    "DCE": True,          # dead-store elimination of never-read registers
    "FOLD": True,         # constant folding
    "DROP_SELF_ASSIGN": True,
    "SINGLE_USE": True,   # a single-use temp folded into its only consumer
    "PRUNE_LOCALS": True, # prologue names the body never mentions
    "LOOPVAR": True,      # `for A, B in e do rX, rY = A, B` copy folded away
}

# accepted aliases, so an existing bisect script keeps working
_RULE_ALIASES = {"COPY": "PROPAGATE", "SELF": "PROPAGATE", "CHAIN": "PROPAGATE"}


def _read_rule_env():
    for name in list(RULES) + list(_RULE_ALIASES):
        if os.environ.get("OPT_NO_" + name):
            RULES[_RULE_ALIASES.get(name, name)] = False
    return RULES


_read_rule_env()


# --------------------------------------------------------------------------
# names
# --------------------------------------------------------------------------

REG_NAME = re.compile(r"r(\d+)(?:_(\d+))?\Z")
RESERVED_LOCAL = re.compile(r"(?:r\d+(?:_\d+)?|_i\d+|f_\d+|u\d+|_ENV|_pc)\Z")
GLOBAL_WRITE = re.compile(r"_ENV\s*\.\s*([A-Za-z_][A-Za-z0-9_]*)")
KEYWORDS = {
    "and", "break", "do", "else", "elseif", "end", "false", "for", "function",
    "if", "in", "local", "nil", "not", "or", "repeat", "return", "then", "true",
    "until", "while",
}
IDENT = re.compile(r"[A-Za-z_][A-Za-z0-9_]*\Z")


def is_ident(name):
    return bool(IDENT.match(name)) and name not in KEYWORDS


def reg_index(name):
    m = REG_NAME.match(name)
    if not m:
        return None
    return int(m.group(1))


def seq_children(node):
    """Children of `structure._Seq`, a node that renders siblings in place.

    The structurer wraps condition chains in it, so it is not a scope and not a
    barrier: its children are spliced into the enclosing body (duck-typed by
    class name so this module does not have to import `structure`).
    """
    if type(node).__name__ == "_Seq":
        nodes = getattr(node, "nodes", None)
        if isinstance(nodes, list):
            return nodes
    return None


def flatten_seq(nodes):
    """Splice every `_Seq` (recursively) so the body is a flat node list."""
    out = []
    for node in nodes or ():
        kids = seq_children(node)
        if kids is None:
            out.append(node)
        else:
            out.extend(flatten_seq(kids))
    return out


# --------------------------------------------------------------------------
# lexer
# --------------------------------------------------------------------------

class LuaSyntax(Exception):
    pass


_ESCAPES = {"n": "\n", "t": "\t", "r": "\r", "a": "\a", "b": "\b",
            "f": "\f", "v": "\v", "\\": "\\", '"': '"', "'": "'", "\n": "\n"}


class Tok:
    __slots__ = ("kind", "val", "raw")

    def __init__(self, kind, val, raw):
        self.kind = kind      # 'name' | 'kw' | 'num' | 'str' | 'op'
        self.val = val
        self.raw = raw

    def __repr__(self):  # pragma: no cover - debugging aid
        return f"Tok({self.kind},{self.val!r})"


def tokenize(text):
    """Tokens of one statement, plus the trailing `-- ...` comment if any."""
    toks = []
    i, n = 0, len(text)
    while i < n:
        c = text[i]
        if c in " \t\r\n":
            i += 1
        elif text.startswith("--", i):
            return toks, text[i:].strip()
        elif c.isdigit() or (c == "." and i + 1 < n and text[i + 1].isdigit()):
            j = i
            if text.startswith(("0x", "0X"), i):
                j = i + 2
                while j < n and text[j] in "0123456789abcdefABCDEF":
                    j += 1
                raw = text[i:j]
                try:
                    toks.append(Tok("num", float(int(raw, 16)), raw))
                except ValueError:
                    raise LuaSyntax("bad hex literal")
            else:
                while j < n and text[j].isdigit():
                    j += 1
                if j < n and text[j] == ".":
                    j += 1
                    while j < n and text[j].isdigit():
                        j += 1
                if j < n and text[j] in "eE":
                    k = j + 1
                    if k < n and text[k] in "+-":
                        k += 1
                    if k < n and text[k].isdigit():
                        j = k
                        while j < n and text[j].isdigit():
                            j += 1
                raw = text[i:j]
                try:
                    toks.append(Tok("num", float(raw), raw))
                except ValueError:
                    raise LuaSyntax("bad number")
            i = j
        elif c.isalpha() or c == "_":
            j = i
            while j < n and (text[j].isalnum() or text[j] == "_"):
                j += 1
            w = text[i:j]
            toks.append(Tok("kw" if w in KEYWORDS else "name", w, w))
            i = j
        elif c in "\"'":
            q = c
            j = i + 1
            buf = []
            while j < n:
                ch = text[j]
                if ch == q:
                    break
                if ch == "\\":
                    j += 1
                    if j >= n:
                        raise LuaSyntax("eof in string")
                    e = text[j]
                    if e.isdigit():
                        k, num, cnt = j, 0, 0
                        while k < n and cnt < 3 and text[k].isdigit():
                            num = num * 10 + int(text[k])
                            k += 1
                            cnt += 1
                        buf.append(chr(num & 0xFF))
                        j = k
                        continue
                    if e not in _ESCAPES:
                        raise LuaSyntax("unknown escape")
                    buf.append(_ESCAPES[e])
                    j += 1
                    continue
                buf.append(ch)
                j += 1
            if j >= n:
                raise LuaSyntax("unterminated string")
            toks.append(Tok("str", "".join(buf), text[i:j + 1]))
            i = j + 1
        else:
            for cand in ("...", "..", "==", "~=", "<=", ">="):
                if text.startswith(cand, i):
                    toks.append(Tok("op", cand, cand))
                    i += len(cand)
                    break
            else:
                if c in "+-*/%^#()[]{},;.:<>=":
                    toks.append(Tok("op", c, c))
                    i += 1
                else:
                    raise LuaSyntax(f"unexpected character {c!r}")
    return toks, None


# --------------------------------------------------------------------------
# expression tree
# --------------------------------------------------------------------------

PREC = {
    "or": (1, 1), "and": (2, 2),
    "<": (3, 3), ">": (3, 3), "<=": (3, 3), ">=": (3, 3), "~=": (3, 3), "==": (3, 3),
    "..": (5, 4),
    "+": (6, 6), "-": (6, 6),
    "*": (7, 7), "/": (7, 7), "%": (7, 7),
    "^": (10, 9),
}
RIGHT_ASSOC = {"..", "^"}
UNARY_PRI = 8
PRIMARY_PRI = 99          # literals, names, calls and indexes never need parens
CHAIN_PRI = 12            # limit for the base/func of a call or index chain


class Ex:
    pri = PRIMARY_PRI


class Lit(Ex):
    __slots__ = ("kind", "value", "raw")

    def __init__(self, kind, value, raw=None):
        self.kind = kind      # 'nil' | 'bool' | 'num' | 'str'
        self.value = value
        self.raw = raw


class Name(Ex):
    __slots__ = ("name",)

    def __init__(self, name):
        self.name = name


class Vararg(Ex):
    __slots__ = ()


class Index(Ex):
    __slots__ = ("base", "key")

    def __init__(self, base, key):
        self.base = base
        self.key = key


class Call(Ex):
    __slots__ = ("func", "args")

    def __init__(self, func, args):
        self.func = func
        self.args = args


class Method(Ex):
    __slots__ = ("base", "name", "args")

    def __init__(self, base, name, args):
        self.base = base
        self.name = name
        self.args = args


class Bin(Ex):
    __slots__ = ("op", "left", "right", "pri")

    def __init__(self, op, left, right):
        self.op = op
        self.left = left
        self.right = right
        self.pri = PREC[op][0]


class Un(Ex):
    __slots__ = ("op", "expr")
    pri = UNARY_PRI

    def __init__(self, op, expr):
        self.op = op
        self.expr = expr


class Table(Ex):
    __slots__ = ("items",)

    def __init__(self, items):
        self.items = items    # ('pos', None, value) | ('named', name, value) | ('expr', k, v)


class Paren(Ex):
    __slots__ = ("inner",)

    def __init__(self, inner):
        self.inner = inner


# --------------------------------------------------------------------------
# parser
# --------------------------------------------------------------------------

class Parser:
    def __init__(self, toks):
        self.t = toks
        self.i = 0

    # -- token helpers ----------------------------------------------------
    def peek(self, k=0):
        j = self.i + k
        return self.t[j] if j < len(self.t) else None

    def at_end(self):
        return self.i >= len(self.t)

    def is_op(self, val, k=0):
        tk = self.peek(k)
        return tk is not None and tk.kind == "op" and tk.val == val

    def is_kw(self, val):
        tk = self.peek()
        return tk is not None and tk.kind == "kw" and tk.val == val

    def take(self):
        if self.i >= len(self.t):
            raise LuaSyntax("unexpected end of statement")
        tk = self.t[self.i]
        self.i += 1
        return tk

    def expect_op(self, val):
        if not self.is_op(val):
            raise LuaSyntax(f"expected {val!r}")
        self.i += 1

    def take_name(self):
        tk = self.take()
        if tk.kind != "name":
            raise LuaSyntax("name expected")
        return tk.val

    # -- expressions ------------------------------------------------------
    def expr(self, limit=0):
        tk = self.peek()
        if tk is not None and tk.kind == "kw" and tk.val == "not":
            self.i += 1
            e = Un("not", self.expr(UNARY_PRI))
        elif self.is_op("-"):
            self.i += 1
            e = Un("-", self.expr(UNARY_PRI))
        elif self.is_op("#"):
            self.i += 1
            e = Un("#", self.expr(UNARY_PRI))
        else:
            e = self.simple()
        while True:
            tk = self.peek()
            if tk is None or tk.kind not in ("op", "kw"):
                break
            prec = PREC.get(tk.val)
            if prec is None or prec[0] <= limit:
                break
            self.i += 1
            e = Bin(tk.val, e, self.expr(prec[1]))
        return e

    def exprlist(self):
        items = [self.expr(0)]
        while self.is_op(","):
            self.i += 1
            items.append(self.expr(0))
        return items

    def simple(self):
        tk = self.peek()
        if tk is None:
            raise LuaSyntax("unexpected end of expression")
        if tk.kind == "kw":
            if tk.val == "nil":
                self.i += 1
                return Lit("nil", None, "nil")
            if tk.val == "true":
                self.i += 1
                return Lit("bool", True, "true")
            if tk.val == "false":
                self.i += 1
                return Lit("bool", False, "false")
            raise LuaSyntax(f"keyword {tk.val!r} in expression")
        if tk.kind == "num":
            self.i += 1
            return Lit("num", tk.val, tk.raw)
        if tk.kind == "str":
            self.i += 1
            return Lit("str", tk.val, tk.raw)
        if self.is_op("..."):
            self.i += 1
            return Vararg()
        if self.is_op("{"):
            return self.table()
        if self.is_op("("):
            self.i += 1
            inner = self.expr(0)
            self.expect_op(")")
            return Paren(inner)
        if tk.kind == "name":
            self.i += 1
            return self.suffixes(Name(tk.val))
        raise LuaSyntax(f"unexpected token {tk.raw!r}")

    def suffixes(self, e):
        while True:
            if self.is_op("."):
                self.i += 1
                e = Index(e, Lit("str", self.take_name()))
            elif self.is_op("["):
                self.i += 1
                key = self.expr(0)
                self.expect_op("]")
                e = Index(e, key)
            elif self.is_op(":"):
                self.i += 1
                e = Method(e, self.take_name(), self.args())
            elif self.is_op("(") or self.is_op("{") or (
                    self.peek() is not None and self.peek().kind == "str"):
                e = Call(e, self.args())
            else:
                return e

    def args(self):
        if self.is_op("("):
            self.i += 1
            items = []
            if not self.is_op(")"):
                items = self.exprlist()
            self.expect_op(")")
            return items
        if self.is_op("{"):
            return [self.table()]
        tk = self.peek()
        if tk is not None and tk.kind == "str":
            self.i += 1
            return [Lit("str", tk.val, tk.raw)]
        raise LuaSyntax("bad call arguments")

    def table(self):
        self.expect_op("{")
        items = []
        while not self.is_op("}"):
            if self.is_op("["):
                self.i += 1
                k = self.expr(0)
                self.expect_op("]")
                self.expect_op("=")
                items.append(("expr", k, self.expr(0)))
            elif (self.peek() is not None and self.peek().kind == "name"
                  and self.is_op("=", 1)):
                nm = self.take_name()
                self.i += 1  # '='
                items.append(("named", nm, self.expr(0)))
            else:
                items.append(("pos", None, self.expr(0)))
            if self.is_op(",") or self.is_op(";"):
                self.i += 1
            elif self.is_op("}"):
                break
            else:
                raise LuaSyntax("bad table field separator")
        self.expect_op("}")
        return Table(items)


# --------------------------------------------------------------------------
# printer
# --------------------------------------------------------------------------

def quote(value):
    """Identical escaping to `emit.quote` so the output stays pure ASCII."""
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
        elif o < 32 or o >= 127:
            out.append("\\%d" % o)
        else:
            out.append(ch)
    out.append('"')
    return "".join(out)


def num_text(v):
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, int):
        return str(v)
    if v != v:
        return "(0/0)"
    if v == math.inf:
        return "math.huge"
    if v == -math.inf:
        return "-math.huge"
    if v == int(v) and abs(v) < 1e16:
        return str(int(v))
    return repr(v)


def lua_tostring_num(v):
    """`%.14g`, which is what Lua 5.1 uses when `..` converts a number."""
    if v != v or v in (math.inf, -math.inf):
        raise LuaSyntax("non-finite number in concatenation")
    text = "%.14g" % v
    return text


def render(e, limit=0):
    if e.pri <= limit:
        return "(" + _render(e) + ")"
    return _render(e)


def _render(e):
    if isinstance(e, Bin):
        lp, rp = PREC[e.op]
        left_limit = lp if e.op in RIGHT_ASSOC else lp - 1
        return (render(e.left, left_limit) + " " + e.op + " "
                + render(e.right, rp))
    if isinstance(e, Un):
        if e.op == "not":
            return "not " + render(e.expr, UNARY_PRI)
        return e.op + render(e.expr, UNARY_PRI)
    if isinstance(e, Lit):
        if e.raw is not None:
            return e.raw
        if e.kind == "nil":
            return "nil"
        if e.kind == "bool":
            return "true" if e.value else "false"
        if e.kind == "str":
            return quote(e.value)
        return num_text(e.value)
    if isinstance(e, Name):
        return e.name
    if isinstance(e, Vararg):
        return "..."
    if isinstance(e, Paren):
        return "(" + render(e.inner, 0) + ")"
    if isinstance(e, Index):
        base = e.base
        if isinstance(base, (Lit, Table)):
            head = "(" + _render(base) + ")"
        else:
            head = render(base, CHAIN_PRI)
        if isinstance(e.key, Lit) and e.key.kind == "str" and is_ident(e.key.value):
            return head + "." + e.key.value
        return head + "[" + render(e.key, 0) + "]"
    if isinstance(e, Call):
        if isinstance(e.func, (Lit, Table)):
            head = "(" + _render(e.func) + ")"
        else:
            head = render(e.func, CHAIN_PRI)
        return head + "(" + ", ".join(render(a, 0) for a in e.args) + ")"
    if isinstance(e, Method):
        if isinstance(e.base, (Lit, Table)):
            head = "(" + _render(e.base) + ")"
        else:
            head = render(e.base, CHAIN_PRI)
        return (head + ":" + e.name + "("
                + ", ".join(render(a, 0) for a in e.args) + ")")
    if isinstance(e, Table):
        if not e.items:
            return "{}"
        parts = []
        for kind, key, value in e.items:
            if kind == "pos":
                parts.append(render(value, 0))
            elif kind == "named":
                parts.append(key + " = " + render(value, 0))
            else:
                parts.append("[" + render(key, 0) + "] = " + render(value, 0))
        return "{ " + ", ".join(parts) + " }"
    raise LuaSyntax(f"cannot render {type(e).__name__}")


# --------------------------------------------------------------------------
# statements
# --------------------------------------------------------------------------

class Ins:
    """A parsed statement: `local` declarations, assignments and calls."""
    __slots__ = ("kind", "names", "targets", "exprs", "comment")

    def __init__(self, kind, names=None, targets=None, exprs=None, comment=None):
        self.kind = kind              # 'local' | 'assign' | 'call'
        self.names = names or []
        self.targets = targets or []
        self.exprs = exprs or []
        self.comment = comment


def parse_stmt(text):
    """Parse one emitted statement; None when it is not a form we understand."""
    try:
        toks, comment = tokenize(text)
    except LuaSyntax:
        return None
    if not toks:
        return None
    p = Parser(toks)
    try:
        if p.is_kw("local"):
            p.i += 1
            names = [p.take_name()]
            while p.is_op(","):
                p.i += 1
                names.append(p.take_name())
            exprs = []
            if p.is_op("="):
                p.i += 1
                exprs = p.exprlist()
            if not p.at_end():
                return None
            return Ins("local", names=names, exprs=exprs, comment=comment)
        first = p.expr(0)
        targets = [first]
        while p.is_op(","):
            p.i += 1
            targets.append(p.expr(0))
        if p.is_op("="):
            p.i += 1
            exprs = p.exprlist()
            if not p.at_end():
                return None
            for t in targets:
                if not isinstance(t, (Name, Index)):
                    return None
            return Ins("assign", targets=targets, exprs=exprs, comment=comment)
        if not p.at_end():
            return None
        if not isinstance(first, (Call, Method)):
            return None
        return Ins("call", exprs=[first], comment=comment)
    except LuaSyntax:
        return None


def render_ins(ins):
    if ins.kind == "local":
        head = "local " + ", ".join(ins.names)
        if ins.exprs:
            head += " = " + ", ".join(render(e, 0) for e in ins.exprs)
    elif ins.kind == "call":
        head = render(ins.exprs[0], 0)
    else:
        head = (", ".join(render(t, 0) for t in ins.targets) + " = "
                + ", ".join(render(e, 0) for e in ins.exprs))
    if ins.comment:
        head += "  " + ins.comment
    return head


# --------------------------------------------------------------------------
# expression queries
# --------------------------------------------------------------------------

def names_in(e, out=None):
    """Every identifier read by the expression, in evaluation order."""
    if out is None:
        out = set()
    if isinstance(e, Name):
        out.add(e.name)
    elif isinstance(e, Bin):
        names_in(e.left, out)
        names_in(e.right, out)
    elif isinstance(e, Un):
        names_in(e.expr, out)
    elif isinstance(e, Index):
        names_in(e.base, out)
        names_in(e.key, out)
    elif isinstance(e, Call):
        names_in(e.func, out)
        for a in e.args:
            names_in(a, out)
    elif isinstance(e, Method):
        names_in(e.base, out)
        for a in e.args:
            names_in(a, out)
    elif isinstance(e, Table):
        for _kind, key, value in e.items:
            if isinstance(key, Ex):
                names_in(key, out)
            names_in(value, out)
    elif isinstance(e, Paren):
        names_in(e.inner, out)
    return out


def has_call(e):
    if isinstance(e, (Call, Method)):
        return True
    if isinstance(e, Bin):
        return has_call(e.left) or has_call(e.right)
    if isinstance(e, Un):
        return has_call(e.expr)
    if isinstance(e, Index):
        return has_call(e.base) or has_call(e.key)
    if isinstance(e, Table):
        for _kind, key, value in e.items:
            if isinstance(key, Ex) and has_call(key):
                return True
            if has_call(value):
                return True
    if isinstance(e, Paren):
        return has_call(e.inner)
    return False


def has_vararg(e):
    if isinstance(e, Vararg):
        return True
    if isinstance(e, Bin):
        return has_vararg(e.left) or has_vararg(e.right)
    if isinstance(e, Un):
        return has_vararg(e.expr)
    if isinstance(e, Index):
        return has_vararg(e.base) or has_vararg(e.key)
    if isinstance(e, (Call, Method)):
        vals = [e.func] if isinstance(e, Call) else [e.base]
        return any(has_vararg(v) for v in vals) or any(has_vararg(a) for a in e.args)
    if isinstance(e, Table):
        for _kind, key, value in e.items:
            if isinstance(key, Ex) and has_vararg(key):
                return True
            if has_vararg(value):
                return True
    if isinstance(e, Paren):
        return has_vararg(e.inner)
    return False


def dotted_path(e):
    """`('math', ['abs'])` for `math.abs`, or None when not a plain path."""
    keys = []
    while isinstance(e, Index):
        if not (isinstance(e.key, Lit) and e.key.kind == "str"):
            return None
        keys.append(e.key.value)
        e = e.base
    if isinstance(e, Name):
        keys.reverse()
        return e.name, keys
    return None


def mem_stability(e, scope):
    """(does the expression read memory, is it re-readable at a later point)."""
    mem = False
    stable = True
    stack = [e]
    while stack:
        x = stack.pop()
        if isinstance(x, Name):
            if scope.is_register(x.name):
                continue
            if scope.is_local(x.name):
                mem = True          # upvalue read
                stable = False
                continue
            path = (x.name, [])
            mem = True
            if not scope.facts_stable_global(x.name, []):
                stable = False
        elif isinstance(x, Index):
            path = dotted_path(x)
            mem = True
            if path is None:
                stable = False
            elif scope.is_local(path[0]):
                stable = False          # a field of a register: callers may mutate it
            elif not scope.facts_stable_global(path[0], path[1]):
                stable = False
            stack.append(x.base)
            stack.append(x.key)
        elif isinstance(x, Bin):
            stack.append(x.left)
            stack.append(x.right)
        elif isinstance(x, Un):
            stack.append(x.expr)
        elif isinstance(x, (Call, Method)):
            mem = True
            stable = False
        elif isinstance(x, Table):
            for _kind, key, value in x.items:
                if isinstance(key, Ex):
                    stack.append(key)
                stack.append(value)
        elif isinstance(x, Paren):
            stack.append(x.inner)
    return mem, stable


# --------------------------------------------------------------------------
# constant folding
# --------------------------------------------------------------------------

def _lit_is(e, kind=None):
    return isinstance(e, Lit) and (kind is None or e.kind == kind)


def _truthy(v):
    return not (v is None or v is False)


def _num(e):
    """Numeric value of a literal, or None (Lua would coerce; we do not)."""
    if isinstance(e, Lit) and e.kind == "num":
        return float(e.value)
    return None


def _lua_div(a, b):
    if b == 0.0:
        if a == 0.0 or a != a:
            return math.nan
        return math.inf if a > 0 else -math.inf
    return a / b


def _lua_mod(a, b):
    if b == 0.0:
        return math.nan
    if b in (math.inf, -math.inf):
        if a in (math.inf, -math.inf) or a != a:
            return math.nan
        return a
    return a - math.floor(a / b) * b


def _lua_pow(a, b):
    try:
        r = math.pow(a, b)
    except (ValueError, OverflowError):
        if a < 0 and b != int(b):
            return math.nan
        return math.inf
    return r


def _fold_bin(e):
    op = e.op
    l, r = e.left, e.right
    if op in ("and", "or"):
        if _lit_is(l):
            # short circuit: the right side is only evaluated for `and` on a
            # truthy left and for `or` on a falsy one, exactly as here.
            if op == "and":
                if not _truthy(l.value):
                    return Lit("bool", False)
            else:
                if _truthy(l.value):
                    return l
            if has_call(r) or has_vararg(r):
                return None
            return r
        return None
    if op == "..":
        lv = l.value if _lit_is(l) and l.kind in ("str", "num") else None
        rv = r.value if _lit_is(r) and r.kind in ("str", "num") else None
        if lv is None or rv is None:
            return None
        try:
            lt = lv if isinstance(lv, str) else lua_tostring_num(lv)
            rt = rv if isinstance(rv, str) else lua_tostring_num(rv)
        except LuaSyntax:
            return None
        return Lit("str", lt + rt)
    if op in ("==", "~="):
        if _lit_is(l) and _lit_is(r):
            same = l.kind == r.kind and l.value == r.value
            if l.kind != r.kind and l.kind in ("num", "str") and r.kind in ("num", "str"):
                return None       # Lua never compares a string with a number
            return Lit("bool", same if op == "==" else not same)
        return None
    if op in ("<", "<=", ">", ">="):
        a = _num(l)
        b = _num(r)
        if a is not None and b is not None:
            res = {"<": a < b, "<=": a <= b, ">": a > b, ">=": a >= b}[op]
            return Lit("bool", res)
        if _lit_is(l, "str") and _lit_is(r, "str"):
            a, b = l.value, r.value
            res = {"<": a < b, "<=": a <= b, ">": a > b, ">=": a >= b}[op]
            return Lit("bool", res)
        return None
    a = _num(l)
    b = _num(r)
    if a is None or b is None:
        return None
    if op == "+":
        return Lit("num", a + b)
    if op == "-":
        return Lit("num", a - b)
    if op == "*":
        return Lit("num", a * b)
    if op == "/":
        return Lit("num", _lua_div(a, b))
    if op == "%":
        return Lit("num", _lua_mod(a, b))
    if op == "^":
        return Lit("num", _lua_pow(a, b))
    return None


def _fold_un(e):
    op = e.op
    if op == "not":
        if _lit_is(e.expr):
            return Lit("bool", not _truthy(e.expr.value))
        return None
    if op == "-":
        v = _num(e.expr)
        if v is not None:
            return Lit("num", -v)
        return None
    if op == "#":
        if _lit_is(e.expr, "str"):
            return Lit("num", float(len(e.expr.value)))
        return None
    return None


def fold(e):
    if isinstance(e, Bin):
        e = Bin(e.op, fold(e.left), fold(e.right))
        folded = _fold_bin(e)
        return folded if folded is not None else e
    if isinstance(e, Un):
        e = Un(e.op, fold(e.expr))
        folded = _fold_un(e)
        return folded if folded is not None else e
    if isinstance(e, Index):
        return Index(fold(e.base), fold(e.key))
    if isinstance(e, Call):
        return Call(fold(e.func), [fold(a) for a in e.args])
    if isinstance(e, Method):
        return Method(fold(e.base), e.name, [fold(a) for a in e.args])
    if isinstance(e, Table):
        items = []
        for kind, key, value in e.items:
            if isinstance(key, Ex):
                key = fold(key)
            items.append((kind, key, fold(value)))
        return Table(items)
    if isinstance(e, Paren):
        inner = fold(e.inner)
        if isinstance(inner, Lit):
            return inner
        return Paren(inner)
    return e


# --------------------------------------------------------------------------
# global facts and scope
# --------------------------------------------------------------------------

class Globals:
    """What the whole program writes, used to decide whether a global read is
    re-readable later (an entry survives an opaque call only for a global the
    payload itself never rebinds)."""

    __slots__ = ("written", "dynamic")

    def __init__(self, written=None, dynamic=False):
        self.written = dict(written or {})   # name -> set of dotted paths / '*'
        self.dynamic = dynamic

    def stable(self, root, keys):
        if self.dynamic:
            return False
        paths = self.written.get(root)
        if not paths:
            return True
        if "*" in paths:
            return False
        dotted = root + "".join("." + k for k in keys)
        for p in paths:
            if dotted == p or dotted.startswith(p + "."):
                return False
        return True

    def note_write(self, name, keys=()):
        paths = self.written.setdefault(name, set())
        paths.add(name + "".join("." + k for k in keys))


class Scope:
    """Names visible in one function body, plus the program-wide facts."""

    __slots__ = ("own", "outer", "facts", "params")

    def __init__(self, own, outer=None, facts=None, params=None):
        self.own = set(own or ())
        self.outer = set(outer or ())
        self.facts = facts or Globals()
        self.params = list(params or ())

    def owns(self, name):
        """Declared by this body (a register, a guard, a loop variable)."""
        return name in self.own

    def is_local(self, name):
        # registers are `r<k>` names of the lifted machine, always locals of the
        # function that uses them (unless the payload really writes such a global)
        return (name in self.own or name in self.outer
                or (bool(REG_NAME.match(name)) and name not in self.facts.written))

    def is_register(self, name):
        # A register is a `r<k>` name *declared* in this body (parameters and
        # parents' registers captured as upvalues are declared outside it), and
        # not one of the globals the payload writes (`_ENV.r7 = ...` anywhere).
        return (bool(REG_NAME.match(name)) and name in self.own
                and name not in self.facts.written)

    def facts_stable_global(self, root, keys):
        return self.facts.stable(root, keys)


class Stats:
    """Counters for the report; also the default `ctx` sink."""

    def __init__(self):
        self.counts = {}

    def bump(self, key, n=1):
        self.counts[key] = self.counts.get(key, 0) + n

    def __repr__(self):  # pragma: no cover - debugging aid
        return "Stats(%r)" % (self.counts,)


# --------------------------------------------------------------------------
# a remembered definition
# --------------------------------------------------------------------------

class _Entry:
    __slots__ = ("name", "expr", "is_call", "uses", "blocked", "seq", "mem",
                 "stable", "deps")

    def __init__(self, name, expr, is_call, seq, mem, stable, deps):
        self.name = name
        self.expr = expr
        self.is_call = is_call
        self.uses = 0
        self.blocked = False
        self.seq = seq
        self.mem = mem
        self.stable = stable
        self.deps = deps


_ALL = object()   # "the statement may read/write anything"


def _first_statement(loop):
    """The statement a loop body executes first (`pre` is inside the body)."""
    for holder in (list(loop.pre or ()), list(loop.body or ())):
        if holder:
            return holder[0], holder
    return None, None


def _squash(text):
    """A header expression with all whitespace removed, for name comparison."""
    return re.sub(r"\s+", "", text or "")


def _copy_stmt(pairs):
    """`a, b = x, y` for the (target, value) pairs that survived a fold."""
    return emit.Stmt(render_ins(Ins("assign",
                                    targets=[Name(t) for t, _v in pairs],
                                    exprs=[Name(v) for _t, v in pairs])))


def _is_table_ctor(e):
    """A fresh table has an identity: two evaluations are not the same value."""
    if isinstance(e, Paren):
        return _is_table_ctor(e.inner)
    return isinstance(e, Table)


def _raw_is_comment(node):
    """True when a `RawLines` node only contributes `--` comment lines."""
    lines = getattr(node, "lines", None) or ()
    return all(str(line).lstrip().startswith("--") for line in lines)


def _ins_io(ins, scope=None):
    """(reads, writes, calls, memory write) of a parsed statement.

    `scope` decides whether a plain-name target is one of this body's own locals
    (no memory effect) or an upvalue/global (a memory write, because a nested
    closure or the enclosing function observes it); without a scope only index
    targets count as memory writes.
    """
    reads = set()
    writes = set()
    mem_write = False
    calls = False
    for e in ins.exprs:
        names_in(e, reads)
        calls = calls or has_call(e)
    for t in ins.targets:
        if isinstance(t, Name):
            writes.add(t.name)
            if scope is not None and not scope.owns(t.name):
                mem_write = True
        else:
            names_in(t.base, reads)
            names_in(t.key, reads)
            mem_write = True
    if ins.kind == "local":
        writes |= set(ins.names)
    return reads, writes, calls, mem_write


def _node_io(node):
    """(reads, writes) summary of a node, for liveness.  `_ALL` = unknown."""
    if isinstance(node, emit.Stmt):
        ins = parse_stmt(node.text)
        if ins is None:
            return _ALL, _ALL
        reads, writes, _calls, _mem = _ins_io(ins)
        return reads, writes
    if isinstance(node, emit.Comment):
        return set(), set()
    if isinstance(node, emit.RawLines):
        # the RAW handler text is emitted as comments only; if some producer
        # ever puts real code here, treat it as opaque instead
        return (set(), set()) if _raw_is_comment(node) else (_ALL, _ALL)
    if isinstance(node, emit.Break):
        return set(), set()
    if isinstance(node, emit.Return):
        reads = set()
        for expr in node.exprs:
            reads |= _names_of_expr_text(expr)
        return reads, set()
    if isinstance(node, emit.FuncDef):
        return _all_names_in_body(node.body) | set(node.params), {node.name}
    if isinstance(node, emit.If):
        reads = _names_of_expr_text(node.cond)
        writes = set()
        for body in (node.then_body, node.else_body):
            if body:
                r, w = _body_io(body)
                if r is _ALL or w is _ALL:
                    return _ALL, _ALL
                reads |= r
                writes |= w
        return reads, writes
    if isinstance(node, emit.While):
        reads = _names_of_expr_text(node.cond)
        r, w = _body_io(node.body)
        if r is _ALL or w is _ALL:
            return _ALL, _ALL
        return reads | r, w
    if isinstance(node, emit.NumFor):
        reads = set()
        for text in (node.start, node.limit, node.step):
            reads |= _names_of_expr_text(text)
        r, w = _body_io(list(node.pre) + list(node.body))
        if r is _ALL or w is _ALL:
            return _ALL, _ALL
        return reads | r, w | {node.var}
    if isinstance(node, emit.GenFor):
        reads = set()
        for text in node.exprs:
            reads |= _names_of_expr_text(text)
        r, w = _body_io(list(node.pre) + list(node.body))
        if r is _ALL or w is _ALL:
            return _ALL, _ALL
        return reads | r, w | set(node.vars)
    if isinstance(node, emit.DoBlock):
        return _body_io(node.body)
    kids = seq_children(node)
    if kids is not None:
        return _body_io(kids)
    if isinstance(node, emit.If_PC):
        return _ALL, _ALL
    if isinstance(node, emit.Dispatch):
        return _ALL, _ALL
    return _ALL, _ALL


def _body_io(body):
    reads, writes = set(), set()
    for node in body:
        r, w = _node_io(node)
        if r is _ALL:
            reads = _ALL
        elif reads is not _ALL:
            reads |= r
        if w is _ALL:
            writes = _ALL
        elif writes is not _ALL:
            writes |= w
    return reads, writes


def _names_of_expr_text(text):
    """Names read by a bare expression given as text (conditions, bounds).

    Falls back to an identifier sweep when the text is not a form we parse, so
    the result is always a safe over-approximation (used for liveness).
    """
    ins = parse_stmt("local _ = " + text)
    if ins is None or not ins.exprs:
        return set(re.findall(r"[A-Za-z_][A-Za-z0-9_]*", text))
    return names_in(ins.exprs[0])


def _mentioned_names(body, out=None):
    """Every name a body's *own* code mentions (reads and writes).

    Conservative on purpose: a statement the parser rejects contributes every
    identifier it contains, so "not mentioned" is a fact rather than a guess.
    A nested function literal is not entered - its body is a different scope, and
    a name it declares there is not the enclosing body's name (`_nested_mentions`
    is the one that looks inside).
    """
    if out is None:
        out = set()
    for node in flatten_seq(body or ()):
        if isinstance(node, emit.Stmt):
            ins = parse_stmt(node.text)
            if ins is None:
                out |= set(re.findall(r"[A-Za-z_][A-Za-z0-9_]*", node.text))
            else:
                _reads, writes, _calls, _mem = _ins_io(ins)
                out |= _reads | writes
        elif isinstance(node, emit.Return):
            for text in node.exprs:
                out |= _names_of_expr_text(text)
        elif isinstance(node, emit.If):
            out |= _names_of_expr_text(node.cond)
            _mentioned_names(node.then_body, out)
            _mentioned_names(node.else_body, out)
        elif isinstance(node, emit.While):
            out |= _names_of_expr_text(node.cond)
            _mentioned_names(node.body, out)
        elif isinstance(node, emit.NumFor):
            for text in (node.start, node.limit, node.step):
                out |= _names_of_expr_text(text)
            out.add(node.var)
            _mentioned_names(list(node.pre) + list(node.body), out)
        elif isinstance(node, emit.GenFor):
            for text in node.exprs:
                out |= _names_of_expr_text(text)
            out.update(node.vars)
            _mentioned_names(list(node.pre) + list(node.body), out)
        elif isinstance(node, emit.DoBlock):
            _mentioned_names(node.body, out)
        elif isinstance(node, emit.Dispatch):
            for _label, arm, _kind, _target in node.arms:
                _mentioned_names(arm, out)
        elif isinstance(node, emit.FuncDef):
            out.add(node.name)
        elif isinstance(node, emit.RawLines) and not _raw_is_comment(node):
            out |= set(re.findall(r"[A-Za-z_][A-Za-z0-9_]*", "\n".join(node.lines)))
    return out


def _nested_mentions(body, out=None):
    """Names any nested function literal in `body` mentions.

    A closure's reads are reads of the enclosing body's name (the VM's open
    upvalues alias those registers) and a closure's writes are `SETUPVAL`-style
    stores into it, so neither may be overlooked by a rewrite that removes or
    renames such a name.
    """
    if out is None:
        out = set()
    for node in flatten_seq(body or ()):
        if isinstance(node, emit.FuncDef):
            out |= _all_names_in_body(node.body)
            out.update(node.params)
            out.add(node.name)
        else:
            for attr in ("then_body", "else_body", "body", "pre"):
                sub = getattr(node, attr, None)
                if isinstance(sub, list):
                    _nested_mentions(sub, out)
            for _label, arm, _kind, _target in getattr(node, "arms", None) or ():
                _nested_mentions(arm, out)
    return out


def _assigned_names(body, out=None):
    """Names the body's own code assigns (nested function bodies excluded)."""
    if out is None:
        out = set()
    for node in flatten_seq(body or ()):
        if isinstance(node, emit.Stmt):
            ins = parse_stmt(node.text)
            if ins is not None:
                out |= _ins_io(ins)[1]
        elif isinstance(node, emit.If):
            _assigned_names(node.then_body, out)
            _assigned_names(node.else_body, out)
        elif isinstance(node, emit.While):
            _assigned_names(node.body, out)
        elif isinstance(node, emit.NumFor):
            out.add(node.var)
            _assigned_names(list(node.pre) + list(node.body), out)
        elif isinstance(node, emit.GenFor):
            out.update(node.vars)
            _assigned_names(list(node.pre) + list(node.body), out)
        elif isinstance(node, emit.DoBlock):
            _assigned_names(node.body, out)
        elif isinstance(node, emit.Dispatch):
            for _label, arm, _kind, _target in node.arms:
                _assigned_names(arm, out)
    return out


# --------------------------------------------------------------------------
# rewriting one subtree (substitution of a name by another name)
# --------------------------------------------------------------------------

_NO_SUBST = object()      # "this node mentions the name and cannot be rewritten"


def _subst_expr(e, mapping):
    """Copy of `e` with every read of a mapped name replaced by its value."""
    if isinstance(e, Name):
        new = mapping.get(e.name)
        return e if new is None else Name(new)
    if isinstance(e, Bin):
        return Bin(e.op, _subst_expr(e.left, mapping), _subst_expr(e.right, mapping))
    if isinstance(e, Un):
        return Un(e.op, _subst_expr(e.expr, mapping))
    if isinstance(e, Index):
        return Index(_subst_expr(e.base, mapping), _subst_expr(e.key, mapping))
    if isinstance(e, Call):
        return Call(_subst_expr(e.func, mapping),
                    [_subst_expr(a, mapping) for a in e.args])
    if isinstance(e, Method):
        return Method(_subst_expr(e.base, mapping), e.name,
                      [_subst_expr(a, mapping) for a in e.args])
    if isinstance(e, Table):
        items = []
        for kind, key, value in e.items:
            if isinstance(key, Ex):
                key = _subst_expr(key, mapping)
            items.append((kind, key, _subst_expr(value, mapping)))
        return Table(items)
    if isinstance(e, Paren):
        return Paren(_subst_expr(e.inner, mapping))
    return e


def _subst_text(text, mapping):
    """Substitute into a bare expression given as text; None when unparseable."""
    ins = parse_stmt("local _ = " + text)
    if ins is None or len(ins.exprs) != 1:
        return None
    return render(fold(_subst_expr(ins.exprs[0], mapping)), 0)


def _subst_ins(ins, mapping):
    targets = []
    for t in ins.targets:
        if isinstance(t, Name):
            targets.append(t)          # an assignment target is a write, not a read
        else:
            targets.append(Index(_subst_expr(t.base, mapping),
                                 _subst_expr(t.key, mapping)))
    return Ins(ins.kind, names=list(ins.names), targets=targets,
               exprs=[_subst_expr(e, mapping) for e in ins.exprs],
               comment=ins.comment)


def _subst_node(node, mapping):
    if isinstance(node, emit.Stmt):
        ins = parse_stmt(node.text)
        if ins is None:
            if re.search(r"\b(?:%s)\b" % "|".join(map(re.escape, mapping)),
                         node.text):
                return _NO_SUBST
            return node
        new = _subst_ins(ins, mapping)
        text = render_ins(new)
        return node if text == node.text else emit.Stmt(text)
    if isinstance(node, emit.Return):
        exprs = []
        for text in node.exprs:
            new = _subst_text(text, mapping)
            if new is None:
                return _NO_SUBST
            exprs.append(new)
        return emit.Return(exprs)
    if isinstance(node, emit.If):
        cond = _subst_text(node.cond, mapping)
        then_body = _subst_reads(node.then_body, mapping)
        else_body = _subst_reads(node.else_body, mapping)
        if cond is None or then_body is None or else_body is None:
            return _NO_SUBST
        return emit.If(cond, then_body, else_body if node.else_body else None)
    if isinstance(node, emit.While):
        cond = _subst_text(node.cond, mapping)
        body = _subst_reads(node.body, mapping)
        if cond is None or body is None:
            return _NO_SUBST
        return emit.While(cond, body)
    if isinstance(node, emit.NumFor):
        texts = [_subst_text(t, mapping) for t in (node.start, node.limit, node.step)]
        body = _subst_reads(node.body, mapping)
        pre = _subst_reads(node.pre, mapping)
        if any(t is None for t in texts) or body is None or pre is None:
            return _NO_SUBST
        return emit.NumFor(node.var, texts[0], texts[1], texts[2], body, pre)
    if isinstance(node, emit.GenFor):
        texts = [_subst_text(t, mapping) for t in node.exprs]
        body = _subst_reads(node.body, mapping)
        pre = _subst_reads(node.pre, mapping)
        if any(t is None for t in texts) or body is None or pre is None:
            return _NO_SUBST
        return emit.GenFor(list(node.vars), texts, body, pre)
    if isinstance(node, emit.DoBlock):
        body = _subst_reads(node.body, mapping)
        return _NO_SUBST if body is None else emit.DoBlock(body)
    if isinstance(node, emit.Dispatch):
        arms = []
        for label, arm, kind, target in node.arms:
            new = _subst_reads(arm, mapping)
            if new is None:
                return _NO_SUBST
            arms.append((label, new, kind, target))
        return emit.Dispatch(node.note, node.entry, arms)
    if isinstance(node, emit.If_PC):
        cond = _subst_text(node.cond, mapping)
        return _NO_SUBST if cond is None else emit.If_PC(cond, node.a, node.b)
    if isinstance(node, emit.FuncDef):
        # the caller proved the name is not mentioned inside any closure
        return node
    return node


def _subst_reads(body, mapping):
    """Substitute into a statement list; None when any node cannot be rewritten.

    All-or-nothing is what keeps the rewrite honest: a target register whose
    definition is removed must not survive in a statement we could not touch.
    """
    if not mapping:
        return list(body or ())
    out = []
    for node in flatten_seq(body or ()):
        new = _subst_node(node, mapping)
        if new is _NO_SUBST:
            return None
        out.append(new)
    return out


def live_after_map(body, exit_live=None):
    """id(node) -> the names live *after* that node, for one function body.

    Used to answer one question soundly: may a definition be removed without a
    later statement observing the difference?  Reads are over-approximated - an
    unparseable statement reads every identifier it holds, a branch contributes
    the union of its arms, a loop contributes everything its body can read - so
    "not live after this node" is a fact rather than a guess.  Nothing here
    feeds the per-statement environment; it only gates the two whole-statement
    rewrites (`LOOPVAR`, `SINGLE_USE`) that remove a definition outright.
    """
    live = {}
    exit_live = set(exit_live or ())

    def before(node, after):
        if isinstance(node, emit.Stmt):
            ins = parse_stmt(node.text)
            if ins is None:
                return set(after) | set(re.findall(r"[A-Za-z_][A-Za-z0-9_]*",
                                                   node.text))
            reads, writes, _calls, _mem = _ins_io(ins)
            return (set(after) - set(writes)) | set(reads)
        if isinstance(node, emit.Return):
            reads = set()
            for text in node.exprs:
                reads |= _names_of_expr_text(text)
            return reads
        if isinstance(node, emit.Break):
            return set(after) | exit_live
        if isinstance(node, emit.If):
            then_in = walk(node.then_body, after)
            else_in = walk(node.else_body, after)
            return then_in | else_in | _names_of_expr_text(node.cond)
        if isinstance(node, emit.While):
            cond = _names_of_expr_text(node.cond)
            inner = set(after) | cond | _mentioned_names(node.body)
            walk(node.body, inner)
            return inner
        if isinstance(node, emit.NumFor):
            header = set()
            for text in (node.start, node.limit, node.step):
                header |= _names_of_expr_text(text)
            inner = set(after) | header | _mentioned_names(list(node.pre) +
                                                           list(node.body))
            walk(list(node.pre) + list(node.body), inner)
            return (inner | set(after)) - {node.var}
        if isinstance(node, emit.GenFor):
            header = set()
            for text in node.exprs:
                header |= _names_of_expr_text(text)
            inner = set(after) | header | _mentioned_names(list(node.pre) +
                                                           list(node.body))
            walk(list(node.pre) + list(node.body), inner)
            return (inner | set(after)) - set(node.vars)
        if isinstance(node, emit.DoBlock):
            return walk(node.body, after)
        if isinstance(node, emit.FuncDef):
            # the body runs later, so whatever it touches stays live
            nested = _all_names_in_body(node.body) | set(node.params)
            return (set(after) - {node.name}) | nested
        if isinstance(node, emit.Comment) or isinstance(node, emit.RawLines):
            return set(after)
        return set(after) | _all_names_in_body([node])

    def walk(nodes, after):
        cur = set(after)
        for node in reversed(list(flatten_seq(nodes or ()))):
            live[id(node)] = set(cur)
            cur = before(node, cur)
        return cur

    walk(body, exit_live)
    return live


def prune_dead_locals(body):
    """Remove prologue names this body never mentions.

    The prologue is the lifter's register declaration list.  A register can end
    up read nowhere - either never mentioned at all, or written by stores that
    are dead because nothing reads the register (the VM's registers are not
    observable, so such a store cannot be seen).  Only a name the body mentions
    *nowhere* is dropped: dropping one that a remaining statement assigns would
    turn that store into a global write, and dropping one a closure reads or
    writes would silently detach the capture.  `_mentioned_names` plus
    `_nested_mentions` is exactly that test, and it over-approximates.
    """
    body = list(body or ())
    if not body:
        return body
    n_decl = 0
    for node in body:
        ins = parse_stmt(node.text) if isinstance(node, emit.Stmt) else None
        if ins is None or ins.kind != "local" or ins.exprs:
            break
        n_decl += 1
    if not n_decl:
        return body
    rest = body[n_decl:]
    used = _mentioned_names(rest) | _nested_mentions(rest)
    out = list(body)
    for i in range(n_decl):
        ins = parse_stmt(out[i].text)
        keep = [name for name in ins.names
                if not REG_NAME.match(name) or name in used]
        if len(keep) == len(ins.names):
            continue
        out[i] = emit.Stmt("local " + ", ".join(keep)) if keep else None
    return [n for n in out if n is not None]


def _all_names_in_body(body, out=None):
    if out is None:
        out = set()
    for node in body:
        if isinstance(node, emit.Stmt):
            ins = parse_stmt(node.text)
            if ins is None:
                out |= set(re.findall(r"[A-Za-z_][A-Za-z0-9_]*", node.text))
                continue
            reads, writes, _c, _m = _ins_io(ins)
            out |= reads | writes
        elif isinstance(node, emit.FuncDef):
            _all_names_in_body(node.body, out)
            out.update(node.params)
            out.add(node.name)
        elif isinstance(node, emit.If):
            out |= _names_of_expr_text(node.cond)
            for sub in (node.then_body, node.else_body):
                if sub:
                    _all_names_in_body(sub, out)
        elif isinstance(node, emit.While):
            out |= _names_of_expr_text(node.cond)
            _all_names_in_body(node.body, out)
        elif isinstance(node, emit.NumFor):
            for text in (node.start, node.limit, node.step):
                out |= _names_of_expr_text(text)
            out.add(node.var)
            _all_names_in_body(list(node.pre) + list(node.body), out)
        elif isinstance(node, emit.GenFor):
            for text in node.exprs:
                out |= _names_of_expr_text(text)
            out.update(node.vars)
            _all_names_in_body(list(node.pre) + list(node.body), out)
        elif isinstance(node, emit.DoBlock):
            _all_names_in_body(node.body, out)
        elif isinstance(node, emit.Return):
            for text in node.exprs:
                out |= _names_of_expr_text(text)
        elif isinstance(node, emit.Dispatch):
            for _label, arm, _kind, _target in node.arms:
                _all_names_in_body(arm, out)
        else:
            kids = seq_children(node)
            if kids is not None:
                _all_names_in_body(kids, out)
    return out


# --------------------------------------------------------------------------
# the pass
# --------------------------------------------------------------------------

class _Optimizer:
    def __init__(self, scope, ctx=None, stats=None, func_reads=None,
                 live_map=None, captured=None):
        self.scope = scope
        self.ctx = ctx
        self.stats = stats
        self.func_reads = func_reads
        self.live_map = live_map
        self.captured = captured
        self.live_out = set()
        self.env = {}
        self.seq = 0
        self.out = []
        self.defmap = {}
        self.single_use = set()
        self.idx = 0
        self.region_nodes = []
        self.emitted = []

    def bump(self, key):
        if self.stats is not None:
            self.stats.bump(key)
        fn = getattr(self.ctx, "count_opt", None)
        if fn is not None:
            fn(key)
            return
        d = getattr(self.ctx, "opt_stats", None)
        if isinstance(d, dict):
            d[key] = d.get(key, 0) + 1

    # -- entry point -------------------------------------------------------
    def run(self, nodes):
        nodes = flatten_seq(nodes)
        if self.func_reads is None:
            self.func_reads = _all_reads_in_body(nodes, into_funcdefs=True)
        self.live_map = live_after_map(nodes)
        self.captured = _nested_mentions(nodes)
        out = self.region(nodes, self.func_reads)
        if RULES["PRUNE_LOCALS"]:
            out = prune_dead_locals(out)
        return out

    # -- one straight-line region -----------------------------------------
    def region(self, nodes, func_reads):
        nodes = flatten_seq(nodes)
        # `region_reads` counts reads only: subtracting the names this region
        # *assigns* would drop them from live_out, and a store whose result is
        # read after the region (an `if` arm, a join) would look dead.
        region_reads = _all_reads_in_body(nodes)
        self.live_out = (func_reads - region_reads) if func_reads is not None else set()
        self.single_use = self._single_use_defs(nodes)
        self.volatile = volatile_names(nodes)
        self.region_nodes = nodes
        self.emitted = [None] * len(nodes)
        for i, node in enumerate(nodes):
            self.idx = i
            before = len(self.out)
            try:
                self.step(node)
            except LuaSyntax:  # pragma: no cover - defensive
                self.clear_env()
                self.out.append(node)
            if len(self.out) == before + 1:
                self.emitted[i] = (i, before)
        return self.finish()

    @staticmethod
    def _single_use_defs(nodes):
        """Positions of register stores read at most once before being rewritten.

        Only such a store may be remembered when its right side is a call: the
        call is then moved to its single read, which neither duplicates nor
        drops it.  The scan ignores what the forward pass will substitute; it
        only has to agree with it about what a store is.
        """
        open_defs = {}
        single = set()
        for i, node in enumerate(nodes):
            counts = _node_read_counts(node)
            reads, writes = _node_io(node)
            if counts is None or writes is _ALL:
                open_defs.clear()
                continue
            for name, rec in open_defs.items():
                rec[1] += counts.get(name, 0)
            for name in writes:
                rec = open_defs.pop(name, None)
                if rec is not None and rec[1] == 1:
                    single.add(rec[0])
            if isinstance(node, emit.Stmt):
                ins = parse_stmt(node.text)
                if ins is not None:
                    if ins.kind == "local":
                        for name in ins.names:
                            open_defs.pop(name, None)
                    elif (ins.kind == "assign" and len(ins.targets) == 1
                          and len(ins.exprs) == 1
                          and isinstance(ins.targets[0], Name)):
                        open_defs[ins.targets[0].name] = [i, 0]
        for rec in open_defs.values():      # a def still open at the region end
            if rec[1] == 1:
                single.add(rec[0])
        return single

    def step(self, node):
        if isinstance(node, emit.Stmt):
            self.stmt(node)
        elif isinstance(node, emit.Comment):
            self.comment(node)
        elif isinstance(node, emit.RawLines):
            if not _raw_is_comment(node):
                self.clear_env()
            self.out.append(node)
        elif isinstance(node, emit.FuncDef):
            self.funcdef(node)
        elif isinstance(node, emit.If):
            self.if_node(node)
        elif isinstance(node, emit.While):
            self.while_node(node)
        elif isinstance(node, (emit.NumFor, emit.GenFor)):
            self.for_node(node)
        elif isinstance(node, emit.DoBlock):
            self.clear_env()
            body = self.child(node.body)
            self.out.append(emit.DoBlock(body))
        elif isinstance(node, emit.Return):
            self.return_node(node)
        elif isinstance(node, emit.Break):
            self.clear_env()
            self.out.append(node)
        else:                       # If_PC, Dispatch, anything unknown
            self.clear_env()
            self.out.append(self.container(node))

    # -- environment helpers ----------------------------------------------
    def clear_env(self):
        self.env.clear()

    def kill(self, written):
        if not written:
            return
        for name in written:
            self.env.pop(name, None)
        for name in list(self.env):
            if self.env[name].deps & written:
                del self.env[name]

    def mem_clobber(self):
        for name in list(self.env):
            entry = self.env[name]
            if entry.mem and not entry.stable:
                del self.env[name]

    def volatile_clobber(self):
        """Forget values that depend on a register a closure can write."""
        if not self.volatile:
            return
        for name in list(self.env):
            entry = self.env[name]
            if entry.deps & self.volatile or name in self.volatile:
                del self.env[name]

    # -- rewriting ---------------------------------------------------------
    def rw(self, e, passed=False):
        """Substitute remembered values into an expression, left to right."""
        return self._rw(e, passed)

    def _rw(self, e, passed):
        if isinstance(e, Name):
            entry = self.env.get(e.name)
            if entry is None:
                return e, passed
            if entry.is_call:
                if entry.uses == 0 and not passed and entry.seq == self.seq:
                    entry.uses += 1
                    self.bump("copy propagation (call result)")
                    return entry.expr, True
                entry.blocked = True
                return e, passed
            entry.uses += 1
            self.bump("copy propagation")
            return entry.expr, passed or has_call(entry.expr)
        if isinstance(e, Bin):
            left, passed = self._rw(e.left, passed)
            right, passed = self._rw(e.right, passed)
            return Bin(e.op, left, right), passed
        if isinstance(e, Un):
            inner, passed = self._rw(e.expr, passed)
            return Un(e.op, inner), passed
        if isinstance(e, Index):
            base, passed = self._rw(e.base, passed)
            key, passed = self._rw(e.key, passed)
            node = Index(base, key)
            # transformation 1: `_ENV.x` -> `x`
            if (RULES["ENV"] and isinstance(base, Name) and base.name == "_ENV"
                    and isinstance(key, Lit) and key.kind == "str"
                    and is_ident(key.value) and not self.scope.is_local(key.value)):
                self.bump("_ENV flattened")
                return Name(key.value), passed
            return node, passed
        if isinstance(e, Call):
            func, passed = self._rw(e.func, passed)
            args = []
            for a in e.args:
                a2, passed = self._rw(a, passed)
                args.append(a2)
            return Call(func, args), passed
        if isinstance(e, Method):
            base, passed = self._rw(e.base, passed)
            args = []
            for a in e.args:
                a2, passed = self._rw(a, passed)
                args.append(a2)
            return Method(base, e.name, args), passed
        if isinstance(e, Table):
            items = []
            for kind, key, value in e.items:
                if isinstance(key, Ex):
                    key, passed = self._rw(key, passed)
                value, passed = self._rw(value, passed)
                items.append((kind, key, value))
            return Table(items), passed
        if isinstance(e, Paren):
            inner, passed = self._rw(e.inner, passed)
            return Paren(inner), passed
        return e, passed

    def rewrite_ins(self, ins):
        # Assignment *targets* are never substituted: `r5 = {}` followed by
        # `r5.x = 1` must keep writing the table `r5` holds, not a fresh one.
        passed = False
        for i, e in enumerate(ins.exprs):
            e2, passed = self._rw(e, passed)
            ins.exprs[i] = fold(e2) if RULES["FOLD"] else e2

    # -- statements --------------------------------------------------------
    def stmt(self, node):
        ins = parse_stmt(node.text)
        if ins is None:
            self.clear_env()
            self.out.append(node)
            return
        self.rewrite_ins(ins)
        # `x = x` says nothing - but only for a plain local: a global assignment
        # (`_G.x = _G.x`) can still fire a metatable's __newindex.
        if (RULES["DROP_SELF_ASSIGN"] and ins.kind == "assign"
                and len(ins.targets) == 1 and len(ins.exprs) == 1
                and isinstance(ins.targets[0], Name)
                and isinstance(ins.exprs[0], Name)
                and ins.targets[0].name == ins.exprs[0].name
                and self.scope.is_local(ins.targets[0].name)
                and self.scope.owns(ins.targets[0].name)):
            self.bump("dropped `x = x`")
            return
        reads, writes, calls, mem_write = _ins_io(ins, self.scope)
        self.kill(writes)
        if calls or mem_write:
            self.mem_clobber()
            self.volatile_clobber()
        if calls or mem_write:
            self.seq += 1
        entry = None
        target = None
        if (RULES["PROPAGATE"] and ins.kind == "assign"
                and len(ins.targets) == 1 and len(ins.exprs) == 1
                and isinstance(ins.targets[0], Name)
                and self.scope.is_register(ins.targets[0].name)
                and ins.targets[0].name not in self.volatile):
            target = ins.targets[0].name
            rhs = ins.exprs[0]
            deps = names_in(rhs)
            if (target not in deps and not has_vararg(rhs)
                    and not _is_table_ctor(rhs)):
                mem, stable = mem_stability(rhs, self.scope)
                is_call = has_call(rhs)
                # a call may only be remembered when it has exactly one read to
                # move to: duplicating or drowning a call changes the effects
                if not is_call or self._single_read(target):
                    entry = _Entry(target, rhs, is_call, self.seq, mem, stable, deps)
                    self.env[target] = entry
        text = render_ins(ins)
        if text == node.text:
            self.out.append(node)
        else:
            self.bump("statement rewritten")
            self.out.append(emit.Stmt(text))
        idx = len(self.out) - 1
        if target is not None:
            self.defmap[idx] = (target, entry, entry.is_call if entry else has_call(ins.exprs[0]))
        return

    def _single_read(self, name):
        """True when the store at the current position has exactly one read.

        Necessary to move a *call* from a store to its read: with more than one
        read the call would run twice, and a read left after the store would
        keep the store (which amounts to the same thing).
        """
        return self.idx in self.single_use and name not in self.live_out

    def comment(self, node):
        m = re.search(r"spill into r(\d+)\.\.", node.text)
        if m:
            base = int(m.group(1))
            for key in list(self.env):
                idx = reg_index(key)
                if idx is not None and idx >= base:
                    del self.env[key]
        self.out.append(node)

    # -- nested functions --------------------------------------------------
    def funcdef(self, node):
        self.clear_env()
        body_scope = Scope(
            own=_scan_locals(node.body) | set(node.params),
            outer=self.scope.own | self.scope.outer,
            facts=self.scope.facts,
            params=node.params,
        )
        sub = _Optimizer(body_scope, self.ctx, self.stats)
        node.body = sub.run(node.body)
        self.out.append(node)

    # -- control flow ------------------------------------------------------
    def child(self, body):
        body = flatten_seq(body)
        return _Optimizer(self.scope, self.ctx, self.stats,
                          self.func_reads, self.live_map,
                          self.captured).region(body, self.func_reads)

    def if_node(self, node):
        cond, _passed = self._rw_text(node.cond)
        # the registers this node assigns must be taken from the *source* body:
        # dead-store elimination inside an arm can empty it, and the join still
        # has to forget the value it had before the `if`
        writes = self.control_writes(node)
        node = emit.If(cond, self.child(node.then_body),
                       self.child(node.else_body) if node.else_body else None)
        self.after_control(writes)
        self.out.append(node)

    def while_node(self, node):
        saved = dict(self.env)
        self.env = self.cond_env(node.body)
        writes = self.control_writes(node)
        cond, _p = self._rw_text(node.cond)
        self.env = saved
        node = emit.While(cond, self.child(node.body))
        self.after_control(writes)
        self.out.append(node)

    def cond_env(self, body):
        """Entries that may be re-read in a loop header, once per iteration."""
        writes = self._body_writes(body)
        return {k: v for k, v in self.env.items()
                if not v.mem and k not in writes and not (v.deps & writes)}

    def for_node(self, node):
        is_num = isinstance(node, emit.NumFor)
        writes = self.control_writes(node)
        if RULES["LOOPVAR"]:
            node = self.fold_loopvar_copy(node)
            # the copy wrote these registers; even though it is gone now, the
            # loop still destroys whatever value they held before it
            _r, copy_writes = _node_io(node)
            if copy_writes is not _ALL:
                writes |= copy_writes
        if RULES["SINGLE_USE"] and not is_num:
            node = self.fold_header_multret(node)
        saved = dict(self.env)
        # A loop header runs once, right here - unlike a `while` condition, which
        # is re-evaluated per iteration - so every value the environment still
        # holds is substitutable into it, memory reads included.
        if is_num:
            start, _ = self._rw_text(node.start)
            limit, _ = self._rw_text(node.limit)
            step, _ = self._rw_text(node.step)
            node = emit.NumFor(node.var, start, limit, step,
                               self.child(node.body), self.child(node.pre))
        else:
            exprs = []
            last = len(node.exprs) - 1
            for i, text in enumerate(node.exprs):
                exprs.append(self._rw_header_expr(text, last=(i == last)))
            node = emit.GenFor(list(node.vars), exprs,
                               self.child(node.body), self.child(node.pre))
        self.env = saved
        self.after_control(writes)
        self.out.append(node)

    def _rw_header_expr(self, text, last=False):
        """Rewrite one generic-`for` explist entry.

        The last entry expands to *all* of a call's results, so a call may not be
        moved there: `local x = f(); for a in x` hands the loop one value, while
        `for a in f()` hands it however many the call returns.
        """
        ins = parse_stmt("local _ = " + text)
        if ins is None or len(ins.exprs) != 1:
            self.clear_env()
            return text
        saved = self.env
        if last:
            self.env = {k: v for k, v in saved.items() if not v.is_call}
        try:
            e, _passed = self._rw(ins.exprs[0], False)
        finally:
            self.env = saved
        if RULES["FOLD"]:
            e = fold(e)
        return render(e, 0)

    def fold_loopvar_copy(self, node):
        """Drop `for A, B in e do rX, rY = A, B` and read the loop variables.

        The copy is the first statement of every iteration, so it is a pure
        rename as long as nothing rewrites `rX` later in the body (a later store
        makes the register the current value while `A` keeps the iteration's) and
        nothing outside the body reads `rX` (the loop variable does not exist
        there).  Both are checked here; if either fails the copy stays.
        """
        first, _holder = _first_statement(node)
        if not isinstance(first, emit.Stmt):
            return node
        ins = parse_stmt(first.text)
        if ins is None or ins.kind != "assign":
            return node
        if len(ins.targets) != len(ins.exprs) or not ins.targets:
            return node
        if not all(isinstance(t, Name) for t in ins.targets):
            return node
        if not all(isinstance(e, Name) for e in ins.exprs):
            return node
        lvars = list(node.vars) if isinstance(node, emit.GenFor) else [node.var]
        names = [t.name for t in ins.targets]
        if len(set(names)) != len(names):
            return node
        if any(n in lvars for n in names):
            return node
        if any(e.name not in lvars for e in ins.exprs):
            return node
        exprs = [e.name for e in ins.exprs]
        rest_pre = list(node.pre)
        rest_body = list(node.body)
        if node.pre:
            rest_pre = rest_pre[1:]
        elif rest_body:                         # pragma: no cover - rare shape
            rest_body = rest_body[1:]
        else:                                   # pragma: no cover - defensive
            return node
        loop_body = rest_pre + rest_body
        # `rX = A` may only become a read of `A` if nothing else writes either
        # side: a later store to `rX` makes the register the current value while
        # `A` keeps the iteration's, and a store to `A` moves the loop variable
        # away from the value `rX` was given.  A closure that mentions either one
        # captures the register/variable itself, so it blocks the rewrite too.
        rewritten = _assigned_names(loop_body) | _nested_mentions(loop_body)
        after = None if self.live_map is None else self.live_map.get(id(node))
        if after is None:                       # pragma: no cover - defensive
            return node
        captured = self.captured or set()
        mapping = {}
        for target, expr in zip(names, exprs):
            if target in rewritten or expr in rewritten:
                continue
            if target in after or target in captured:
                # the last iteration's value is still observed after the loop
                continue
            mapping[target] = expr
        if not mapping:
            return node
        # A register whose copy must stay (the body rewrites it, a closure reads
        # it, or its value is live after the loop) keeps its own `rX = A`
        # statement: that copy is the loop variable's *initial* value, so it
        # cannot be dropped together with the pairs that were folded.
        kept = [(t, e) for t, e in zip(names, exprs) if t not in mapping]
        if node.pre:
            if kept:
                rest_pre.insert(0, _copy_stmt(kept))
        elif kept:                              # pragma: no cover - rare shape
            rest_body.insert(0, _copy_stmt(kept))
        pre2 = _subst_reads(rest_pre, mapping)
        body2 = _subst_reads(rest_body, mapping)
        if pre2 is None or body2 is None:
            return node
        self.bump("loop-variable copy folded")
        if isinstance(node, emit.GenFor):
            return emit.GenFor(list(node.vars), node.exprs, body2, pre2)
        return emit.NumFor(node.var, node.start, node.limit, node.step,
                           body2, pre2)

    def fold_header_multret(self, node):
        """`r1, r2 = f(...)` immediately followed by a generic-`for` header.

        A fixed result window of one call is exactly what Lua itself does with a
        call in the last position of the explist, so `for a, b in t, r1, r2 do`
        can say `for a, b in t, f(...) do` and the window assignment disappears.
        Only the first three values drive the loop, so the window has to end
        inside them, and the window registers must be read nowhere else.
        """
        prev = self.prev_statement()
        if prev is None:
            return node
        prev_index, prev_node = prev
        ins = parse_stmt(prev_node.text)
        if ins is None or ins.kind != "assign" or len(ins.exprs) != 1:
            return node
        if not all(isinstance(t, Name) for t in ins.targets):
            return node
        k = len(ins.targets)
        if k < 1 or k > 3:
            return node
        expr = ins.exprs[0]
        if not has_call(expr) or has_vararg(expr):
            return node
        names = [t.name for t in ins.targets]
        if len(set(names)) != len(names):
            return node
        exprs = list(node.exprs)
        start = len(exprs) - k
        if start < 0 or start + k > 3:
            return node
        tail = [_squash(text) for text in exprs[start:]]
        if tail != names:
            return node
        loop_body = list(node.pre) + list(node.body)
        if set(names) & (_mentioned_names(loop_body) | _nested_mentions(loop_body)):
            return node
        if set(names) & set(self.live_out or ()):
            return node
        if set(names) & _mentioned_names(self.region_nodes[self.idx + 1:]):
            return node
        out_index = self.emitted_index(prev_index)
        if out_index is None:                   # pragma: no cover - defensive
            return node
        self.out[out_index] = None
        self.defmap.pop(out_index, None)
        self.bump("call result window folded into a for header")
        return emit.GenFor(list(node.vars), exprs[:start] + [render(expr, 0)],
                           node.body, node.pre)

    def prev_statement(self):
        """(region index, node) of the statement emitted just before this node."""
        if self.idx == 0 or self.idx - 1 >= len(self.region_nodes):
            return None
        node = self.region_nodes[self.idx - 1]
        if not isinstance(node, emit.Stmt):
            return None
        return self.idx - 1, node

    def emitted_index(self, region_index):
        """Position in `out` of the statement emitted for a region index."""
        if region_index < 0 or region_index >= len(self.emitted):
            return None
        rec = self.emitted[region_index]
        if rec is None:
            return None
        idx, out_index = rec
        return out_index if idx == region_index else None

    def return_node(self, node):
        exprs = []
        for text in node.exprs:
            e, _passed = self._rw_text(text)
            exprs.append(e)
        self.clear_env()
        self.out.append(emit.Return(exprs))

    @staticmethod
    def control_writes(node):
        """Registers a control-flow node may assign, from its source bodies."""
        _reads, writes = _node_io(node)
        return writes

    def after_control(self, writes):
        if writes is _ALL:
            self.clear_env()
            return
        self.kill(writes)
        self.mem_clobber()
        self.volatile_clobber()

    @staticmethod
    def _body_writes(body):
        _r, w = _body_io(list(body or ()))
        return set() if w is _ALL else w

    def _rw_text(self, text):
        """Rewrite a bare expression given as text (conditions, bounds)."""
        ins = parse_stmt("local _ = " + text)
        if ins is None or len(ins.exprs) != 1:
            self.clear_env()
            return text, False
        e, passed = self._rw(ins.exprs[0], False)
        if RULES["FOLD"]:
            e = fold(e)
        return render(e, 0), passed

    def container(self, node):
        """Optimise the bodies of a node we do not otherwise understand."""
        if isinstance(node, emit.Dispatch):
            arms = []
            for label, body, kind, target in node.arms:
                arms.append((label, self.child(body), kind, target))
            return emit.Dispatch(node.note, node.entry, arms)
        if isinstance(node, emit.If_PC):
            return node
        return node

    # -- liveness and deletion --------------------------------------------
    def finish(self):
        live = set(self.live_out or ())
        live_all = False
        for i in range(len(self.out) - 1, -1, -1):
            node = self.out[i]
            reads, writes = _node_io(node)
            cand = self.defmap.get(i)
            if cand is not None and not live_all and RULES["DCE"]:
                name, entry, is_call = cand
                if (name not in live and name not in self.volatile
                        and (reads is not _ALL) and name not in reads):
                    if not is_call:
                        self.out[i] = None
                        self.bump("dead store removed")
                        continue
                if (is_call and entry is not None and entry.uses > 0
                        and not entry.blocked):
                    # the call moved to its only read: keeping the store would
                    # run it twice, and the read that made it observable is gone
                    self.out[i] = None
                    self.bump("inlined call, store removed")
                    continue
            if reads is _ALL or writes is _ALL:
                live_all = True
                continue
            live -= writes
            live |= reads
        return [n for n in self.out if n is not None]


# --------------------------------------------------------------------------
# local scanning
# --------------------------------------------------------------------------

def _ins_read_counts(ins):
    """How many times each name occurs in a statement's expressions."""
    counts = {}
    for e in ins.exprs:
        _count_names(e, counts)
    for t in ins.targets:
        if not isinstance(t, Name):
            _count_names(t.base, counts)
            _count_names(t.key, counts)
    return counts


def _count_names(e, counts):
    if isinstance(e, Name):
        counts[e.name] = counts.get(e.name, 0) + 1
    elif isinstance(e, Bin):
        _count_names(e.left, counts)
        _count_names(e.right, counts)
    elif isinstance(e, Un):
        _count_names(e.expr, counts)
    elif isinstance(e, Index):
        _count_names(e.base, counts)
        _count_names(e.key, counts)
    elif isinstance(e, (Call, Method)):
        if isinstance(e, Call):
            _count_names(e.func, counts)
        else:
            _count_names(e.base, counts)
        for a in e.args:
            _count_names(a, counts)
    elif isinstance(e, Table):
        for _kind, key, value in e.items:
            if isinstance(key, Ex):
                _count_names(key, counts)
            _count_names(value, counts)
    elif isinstance(e, Paren):
        _count_names(e.inner, counts)
    return counts


READ_CAP = 2      # "read more than once"; any value at or above it blocks a fold


def _cap(counts, name, n=1):
    counts[name] = min(READ_CAP, counts.get(name, 0) + n)
    return counts


def _reads_until_write(node):
    """(reads per name before this node writes it, names it may write), or None.

    Only the first element is a count, and a single-use fold needs it to be
    exactly 1: a name read twice cannot be the one read a def may be moved to.
    The count over-approximates, so a fold is never allowed on a guess; `None`
    means "cannot tell", which blocks the fold the same way a count of 2 does.

    "Before this node writes it" matters: `r = f(); if c then r = 1 end; g(r)`
    must not let the call move to `g(r)`, because on the taken arm the value
    `g` sees is not the call's.  Reads are counted up to the first write, and a
    write kills everything counted so far for that name.
    """
    if isinstance(node, emit.Stmt):
        ins = parse_stmt(node.text)
        if ins is None:
            return None
        return _ins_read_counts(ins), set(_ins_io(ins)[1])
    if isinstance(node, emit.Comment):
        return {}, set()
    if isinstance(node, emit.RawLines):
        return ({}, set()) if _raw_is_comment(node) else None
    if isinstance(node, emit.Break):
        return {}, set()
    if isinstance(node, emit.Return):
        counts = {}
        for text in node.exprs:
            for name in _names_of_expr_text(text):
                _cap(counts, name)
        return counts, set()
    if isinstance(node, emit.If):
        counts = {}
        # the condition is evaluated once, before either arm
        for name in _names_of_expr_text(node.cond):
            _cap(counts, name)
        writes = set()
        arms = []
        for body in (node.then_body, node.else_body):
            if not body:
                continue
            sub = _body_reads_until_write(body)
            if sub is None:
                return None
            arms.append(sub[0])
            writes |= sub[1]
        for arm in arms:                 # branches are alternatives: worst case
            for name in arm:
                counts[name] = max(counts.get(name, 0), arm[name])
        return counts, writes
    if isinstance(node, (emit.While, emit.NumFor, emit.GenFor)):
        # a loop header is evaluated once per *entry*, a body once per iteration:
        # anything read there can be read many times, which is what the cap says
        reads, writes = _node_io(node)
        if reads is _ALL or writes is _ALL:
            return None
        counts = {}
        for name in reads:
            _cap(counts, name, READ_CAP)
        return counts, set(writes)
    if isinstance(node, emit.DoBlock):
        return _body_reads_until_write(node.body)
    if isinstance(node, emit.FuncDef):
        # the body runs at an unspecified later time, possibly many times
        reads, writes = _node_io(node)
        if reads is _ALL or writes is _ALL:
            return None
        counts = {}
        for name in reads:
            _cap(counts, name, READ_CAP)
        return counts, set(writes)
    if isinstance(node, emit.If_PC) or isinstance(node, emit.Dispatch):
        return None
    kids = seq_children(node)
    if kids is not None:
        return _body_reads_until_write(kids)
    return None


def _body_reads_until_write(body):
    """Sequential combination of `_reads_until_write` over a statement list."""
    counts = {}
    writes = set()
    for node in flatten_seq(body or ()):
        sub = _reads_until_write(node)
        if sub is None:
            return None
        sub_counts, sub_writes = sub
        for name, n in sub_counts.items():
            if name in writes:
                continue              # already rewritten by an earlier node
            _cap(counts, name, n)
        writes |= sub_writes
    return counts, writes


def _node_read_counts(node):
    """Reads a node performs before it rewrites the name; None when unknown."""
    sub = _reads_until_write(node)
    return None if sub is None else sub[0]


def _all_reads_in_body(body, out=None, into_funcdefs=False):
    """Names a body *reads* (assigned names excluded).

    The live-out of a region is `reads of the function - reads of the region`,
    so the two calls need opposite precision:

    * for the region itself this set must be an *under*-approximation, so it
      never looks inside a nested function body (a capture has to look like a
      read outside the region, which keeps the captured store alive);
    * for the whole function (`into_funcdefs=True`) it must be an
      *over*-approximation, so closure reads are counted.
    """
    if out is None:
        out = set()
    for node in flatten_seq(body or ()):
        if isinstance(node, emit.Stmt):
            ins = parse_stmt(node.text)
            if ins is None:
                continue            # unknown: claim no reads (such a region is
                                    # treated as opaque by `finish` anyway)
            out |= _ins_io(ins)[0]
        elif isinstance(node, emit.If):
            out |= _names_of_expr_text(node.cond)
            _all_reads_in_body(node.then_body, out, into_funcdefs)
            _all_reads_in_body(node.else_body, out, into_funcdefs)
        elif isinstance(node, emit.While):
            out |= _names_of_expr_text(node.cond)
            _all_reads_in_body(node.body, out, into_funcdefs)
        elif isinstance(node, emit.NumFor):
            for text in (node.start, node.limit, node.step):
                out |= _names_of_expr_text(text)
            _all_reads_in_body(list(node.pre) + list(node.body), out, into_funcdefs)
        elif isinstance(node, emit.GenFor):
            for text in node.exprs:
                out |= _names_of_expr_text(text)
            _all_reads_in_body(list(node.pre) + list(node.body), out, into_funcdefs)
        elif isinstance(node, emit.DoBlock):
            _all_reads_in_body(node.body, out, into_funcdefs)
        elif isinstance(node, emit.Return):
            for text in node.exprs:
                out |= _names_of_expr_text(text)
        elif isinstance(node, emit.Dispatch):
            for _label, arm, _kind, _target in node.arms:
                _all_reads_in_body(arm, out, into_funcdefs)
        elif isinstance(node, emit.FuncDef) and into_funcdefs:
            _all_reads_in_body(node.body, out, into_funcdefs)
    return out


def _written_names(body, out=None):
    """Names assigned anywhere in a body, nested function bodies included."""
    if out is None:
        out = set()
    for node in flatten_seq(body or ()):
        if isinstance(node, emit.Stmt):
            ins = parse_stmt(node.text)
            if ins is not None:
                for t in ins.targets:
                    if isinstance(t, Name):
                        out.add(t.name)
        elif isinstance(node, emit.FuncDef):
            _written_names(node.body, out)
        elif isinstance(node, emit.If):
            _written_names(node.then_body, out)
            _written_names(node.else_body, out)
        elif isinstance(node, emit.While):
            _written_names(node.body, out)
        elif isinstance(node, emit.NumFor):
            out.add(node.var)
            _written_names(list(node.pre) + list(node.body), out)
        elif isinstance(node, emit.GenFor):
            out.update(node.vars)
            _written_names(list(node.pre) + list(node.body), out)
        elif isinstance(node, emit.DoBlock):
            _written_names(node.body, out)
        elif isinstance(node, emit.Dispatch):
            for _label, arm, _kind, _target in node.arms:
                _written_names(arm, out)
    return out


def volatile_names(body):
    """Enclosing names a nested function can write (through an upvalue).

    Such a register's value is not a local invariant: any call in this body may
    enter a closure that assigns it, so it is never propagated and never dropped.
    """
    out = set()

    def walk(nodes):
        for node in flatten_seq(nodes or ()):
            if isinstance(node, emit.FuncDef):
                own = _scan_locals(node.body) | set(node.params)
                out.update(_written_names(node.body) - own)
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

    walk(body)
    return out


def _scan_locals(nodes, out=None):
    """Names a function declares: `local`, loop variables, its own functions."""
    if out is None:
        out = set()
    for node in nodes:
        if isinstance(node, emit.Stmt):
            ins = parse_stmt(node.text)
            if ins is not None and ins.kind == "local":
                out.update(ins.names)
        elif isinstance(node, emit.FuncDef):
            if node.local:
                out.add(node.name)
            out.update(node.params)
        elif isinstance(node, emit.If):
            _scan_locals(node.then_body, out)
            if node.else_body:
                _scan_locals(node.else_body, out)
            for name in _names_of_expr_text(node.cond):
                if RESERVED_LOCAL.match(name):
                    out.add(name)
        elif isinstance(node, emit.While):
            _scan_locals(node.body, out)
            for name in _names_of_expr_text(node.cond):
                if RESERVED_LOCAL.match(name):
                    out.add(name)
        elif isinstance(node, emit.NumFor):
            out.add(node.var)
            _scan_locals(list(node.pre) + list(node.body), out)
        elif isinstance(node, emit.GenFor):
            out.update(node.vars)
            _scan_locals(list(node.pre) + list(node.body), out)
        elif isinstance(node, emit.DoBlock):
            _scan_locals(node.body, out)
        elif isinstance(node, emit.Dispatch):
            out.add("_pc")
            for _label, body, _kind, _target in node.arms:
                _scan_locals(body, out)
        elif isinstance(node, emit.If_PC):
            out.add("_pc")
        else:
            kids = seq_children(node)
            if kids is not None:
                _scan_locals(kids, out)
    return out


# --------------------------------------------------------------------------
# public API
# --------------------------------------------------------------------------

def optimize_body(nodes, ctx=None, stats=None):
    """Optimise one function body (a list of `emit` nodes) and return the new
    list.  Nested function bodies are optimised recursively.

    `nodes` may also be a `FuncDef` node, in which case its parameters count as
    declared names of the body.  When `ctx` carries no `Globals` the write set is
    taken from the body itself, which is all one body can know;
    `optimize_program` supplies the program-wide set (see the assumption in the
    module docstring).
    """
    params = ()
    body = getattr(nodes, "body", None)
    if body is not None and not isinstance(nodes, list):
        params = tuple(getattr(nodes, "params", ()) or ())
        nodes = body
    nodes = list(nodes)
    own = _scan_locals(nodes) | set(params)
    facts = getattr(ctx, "opt_facts", None)
    if not isinstance(facts, Globals):
        facts = Globals()
        _scan_global_writes(_wrap(nodes), facts, own)
    scope = Scope(own=own, outer=set(), facts=facts, params=params)
    return _Optimizer(scope, ctx, stats).run(nodes)


class _Pseudo:
    """Just enough of a node for the global-write scan."""

    __slots__ = ("body",)

    def __init__(self, body):
        self.body = list(body)


def _wrap(nodes):
    return _Pseudo(nodes)


def _child_nodes(node):
    kids = seq_children(node)
    if kids is not None:
        return list(kids)
    out = []
    body = getattr(node, "body", None)
    if body:
        out.extend(body)
    for attr in ("then_body", "else_body"):
        sub = getattr(node, attr, None)
        if sub:
            out.extend(sub)
    arms = getattr(node, "arms", None)
    if arms:
        for item in arms:
            out.extend(item[1])
    return out


def _scan_global_writes(node, facts, own=None):
    """Record every global the tree writes.

    A global is written either as `_ENV.x = ...` / `_ENV["x"] = ...` (what the
    lifter emits) or, after flattening, as a bare name that the enclosing
    function does not declare.  A write to a path we cannot attribute to a
    global (`_ENV[<expr>] = ...`, a field of a call result) sets `dynamic`,
    which switches the "library globals are re-readable" assumption off.
    """
    stack = [node]
    seen = set()
    while stack:
        cur = stack.pop()
        if cur is None or id(cur) in seen:
            continue
        seen.add(id(cur))
        if isinstance(cur, emit.Stmt):
            _scan_stmt_writes(cur.text, facts, own)
        for sub in _child_nodes(cur):
            stack.append(sub)
    return facts


def _scan_stmt_writes(text, facts, own):
    ins = parse_stmt(text)
    if ins is None:
        _scan_writes_textually(text, facts)
        return
    if ins.kind == "local":
        return
    for target in ins.targets:
        if isinstance(target, Name):
            if own is not None and target.name in own:
                continue                      # a declared local
            if REG_NAME.match(target.name):
                # `r<k>` is the lifted machine's own register.  Assigned inside a
                # nested body it is that closure's *upvalue*, i.e. a local of an
                # enclosing function, not a global the payload writes; recording
                # it as one would make `Scope.is_register` false for the very
                # body that declares it and silently switch propagation off.
                # (A global that really has such a name is written as
                # `_ENV.r<k>`, which the branches below still record.)
                continue
            facts.note_write(target.name)
            continue
        root = find_root(target)
        if root == "_ENV":
            keys = path_keys(target)
            if keys is not None and len(keys) == 1:
                facts.note_write(keys[0])
            else:
                facts.dynamic = True          # `_ENV[<expr>] = ...`
            continue
        if root is None:
            facts.dynamic = True              # cannot tell which table is meant
            continue
        if own is not None and root in own:
            continue                          # a field of one of our own locals
        keys = path_keys(target)
        # unknown keys write every field of that table
        facts.note_write(root, keys if keys is not None else ())


def find_root(node):
    """The `Name` a prefix chain is rooted at (`t.a[1].b` -> `t`), or None."""
    seen = 0
    while True:
        if isinstance(node, Paren):
            node = node.inner
        elif isinstance(node, Index):
            node = node.base
        else:
            break
        seen += 1
        if seen > 64:               # pragma: no cover - pathological input
            return None
    return node.name if isinstance(node, Name) else None


def path_keys(target):
    """The constant key path of a `root.a[1].b` lvalue, or None if dynamic."""
    keys = []
    node = target
    while isinstance(node, Index):
        if isinstance(node.key, Lit) and node.key.kind == "str":
            keys.append(node.key.value)
        elif isinstance(node.key, Lit) and node.key.kind == "num":
            keys.append(num_text(node.key.value))
        else:
            return None
        node = node.base
    if isinstance(node, Name):
        keys.reverse()
        return keys
    return None


def _scan_writes_textually(text, facts):
    for stmt in text.split(";"):
        m = re.match(r"\s*_ENV\s*\.\s*([A-Za-z_][A-Za-z0-9_]*)\s*=(?!=)", stmt)
        if m:
            facts.note_write(m.group(1))
        elif re.match(r"\s*_ENV\s*\[", stmt):
            facts.dynamic = True


def optimize_program(funcdef, ctx=None, stats=None):
    """Scan the tree for global writes, then optimise every function body.

    This is the entry point a driver should use when it has the whole tree: the
    write set it computes is what lets a library global (`math.abs`) be re-read
    after a call.  `optimize_body` is then not needed, since this recurses.
    """
    body = getattr(funcdef, "body", None)
    if body is None:                     # a bare node list
        return optimize_body(funcdef, ctx, stats)
    own = _scan_locals(body) | set(funcdef.params)
    facts = Globals()
    _scan_global_writes(funcdef, facts, own)
    if ctx is not None:
        try:
            ctx.opt_facts = facts
        except AttributeError:  # pragma: no cover - exotic ctx
            pass
    scope = Scope(own=own, outer=set(), facts=facts, params=funcdef.params)
    funcdef.body = _Optimizer(scope, ctx, stats).run(body)
    return funcdef


# --------------------------------------------------------------------------
# self test
# --------------------------------------------------------------------------

def _stmt(text):
    return emit.Stmt(text)


def _texts(nodes):
    return [n.text for n in nodes if isinstance(n, emit.Stmt)]


def _selftest():
    failures = []

    def check(name, got, want):
        if got != want:
            failures.append(f"{name}:\n  got  {got!r}\n  want {want!r}")

    def decl_line(*lines):
        """The `local r...` line the lifter puts at the top of every body."""
        regs = []
        for line in lines:
            for name in re.findall(r"\br\d+(?:_\d+)?\b", line):
                if name not in regs:
                    regs.append(name)
        return "local " + ", ".join(regs) if regs else None

    def body(*lines):
        decl = decl_line(*lines)
        return ([_stmt(decl)] if decl else []) + [_stmt(line) for line in lines]

    def opt(lines, facts=None):
        ctx = None
        if facts is not None:
            ctx = type("C", (), {"opt_facts": facts})()
        got = _texts(optimize_body(body(*lines), ctx))
        decl = decl_line(*lines)
        return [line for line in got if line != decl]

    # 1. _ENV flattening
    check("env flatten", opt(["r1 = _ENV.math", "r2 = r1.abs", "out = r2"]),
          ["out = math.abs"])
    got = opt(['r1 = _ENV["if"]', "out = r1"])
    if not any('_ENV["if"]' in text for text in got):
        failures.append(f"dynamic _ENV index must be kept: {got}")
    got = opt(["local r1, math", "out = _ENV.math"])
    if got != ["local r1, math", "out = _ENV.math"]:
        failures.append(f"flattened a key that is a local: {got}")

    # --- 2/3. copy propagation and chained field folding (proto 32) -----
    chain = [
        "r1 = _ENV.math", "r1 = r1.abs",
        "r2 = _ENV.string", "r2 = r2.split",
        "r3 = r0", "r4 = \"_\"",
        "r2 = r2(r3, r4)", "r2 = r2[2]",
        "r1 = r1(r2)",
        "out = r1",
    ]
    facts = Globals()
    ctx32 = type("C", (), {"opt_facts": facts})()
    check("proto32 chain", opt(chain, facts),
          ['out = math.abs(string.split(r0, "_")[2])'])

    # a global the payload writes is not re-read after a call
    hostile = Globals()
    hostile.note_write("math")
    got = opt(chain, hostile)
    if "out = r1" not in got:
        failures.append(f"a written global was propagated across a call: {got}")

    # method call on a single-use receiver temp
    check("method receiver",
          opt(["r1 = _ENV.game", "r2 = r1", "r2 = r2:GetChildren()", "out = r2"], Globals()),
          ["out = game:GetChildren()"])

    # --- 4. dead stores, calls never dropped ----------------------------
    check("dead store", opt(["r5 = 42", "out = 1"]), ["out = 1"])
    check("live store inlined", opt(["r5 = 42", "out = r5"]), ["out = 42"])
    check("dead call kept", opt(["r5 = f(1)"]), ["r5 = f(1)"])
    check("unused call statement kept", opt(["f(1)"]), ["f(1)"])

    # --- 5. `x = x` ------------------------------------------------------
    check("self assign", opt(["r5 = r5", "out = 1"]), ["out = 1"])

    # --- 6. constant folding --------------------------------------------
    for name, expr, want in [
        ("concat", '"a" .. "b"', '"ab"'),
        ("number concat", '1 .. "x"', '"1x"'),
        ("arith", "1 + 2 * 3", "7"),
        ("float division", "1 / 2", "0.5"),
        ("modulo", "7 % 3", "1"),
        ("modulo negative", "-7 % 3", "2"),
        ("power", "2 ^ 10", "1024"),
        ("length", '#"abcd"', "4"),
        ("not", "not true", "false"),
        ("comparison", "1 < 2", "true"),
        ("and literal", "true and 5", "5"),
        ("or literal", "false or 5", "5"),
        ("div by zero", "1 / 0", "math.huge"),
        ("nan", "0 / 0", "(0/0)"),
    ]:
        check(f"fold {name}", opt([f"r1 = {expr}", "out = r1"]), [f"out = {want}"])

    # --- precedence survives re-rendering (round trip) ------------------
    for text in ["r1 = (1 + 2) * 3", "r1 = 1 + 2 * 3", "r1 = 2 ^ 3 ^ 2",
                 "r1 = (2 ^ 3) ^ 2", "r1 = 1 - (2 - 3)", "r1 = -(-r2)",
                 "r1 = not (r2 and r3)", "r1 = r2 .. (r3 .. r4)",
                 "r1 = (r2 .. r3) .. r4", "r1 = (r2 or r3) and r4",
                 "r1 = r2 and (r3 or r4)", "r1 = #r2 + 1", "r1 = -r2 ^ 2",
                 "r1 = (a or b) and (c or d)", "r1 = f(g(), h) [i].j:k(1)"]:
        ins = parse_stmt(text)
        if ins is None:
            failures.append(f"could not parse: {text!r}")
            continue
        again = render_ins(ins)
        ins2 = parse_stmt(again)
        if ins2 is None or render_ins(ins2) != again:
            failures.append(f"re-render mismatch: {text!r} -> {again!r}")

    # a register copy survives a loop, a memory read does not
    got = _texts(optimize_body([
        _stmt("local r0, r1"),
        _stmt("r1 = r0"),
        emit.While("r2", [_stmt("r3 = 1")]),
        _stmt("out = r1"),
    ], None))
    if "out = r0" not in got:
        failures.append(f"a register copy did not survive the loop: {got}")
    got = _texts(optimize_body([
        _stmt("local t, r1"),
        _stmt("r1 = t.k"),
        emit.While("r2", [_stmt("r3 = r1")]),
        _stmt("out = r1"),
    ], None))
    if "out = t.k" in got or "r3 = t.k" in got:
        failures.append(f"a memory read crossed a loop: {got}")

    # a loop condition written by the body keeps reading its register
    got = _texts(optimize_body([
        _stmt("local r0, r1"),
        _stmt("r1 = r0"),
        emit.While("r1", [_stmt("r1 = r1 - 1")]),
        _stmt("out = r1"),
    ], None))
    if "while r0 do" in got:
        failures.append(f"propagated a value the loop rewrites: {got}")

    # an if body whose arm writes the table kills the remembered read
    got = _texts(optimize_body([
        _stmt("local t, r1"),
        _stmt("r1 = t.k"),
        emit.If("c", [_stmt("t.k = 1")], None),
        _stmt("out = r1"),
    ], None))
    if "out = t.k" in got:
        failures.append(f"a memory read crossed a table write: {got}")

    # a register written by a closure is not propagated across the FuncDef
    sub = emit.FuncDef("f_9", [], [_stmt("r2 = 1")])
    got = _texts(optimize_body([_stmt("local r1, r2"), _stmt("r1 = 5"),
                                _stmt("r2 = r1"), sub, _stmt("out = r1")], None))
    if "out = r1" not in got:
        failures.append(f"propagated across a closure boundary: {got}")

    # a closure can write an enclosing register when it is *called*: a call must
    # forget values that depend on it (here `r1 = r0` with `r1` captured)
    sub2 = emit.FuncDef("f_8", [], [_stmt("r1 = 99")])
    got = _texts(optimize_body([
        _stmt("local r0, r1"), sub2, _stmt("r1 = r0"), _stmt("f_8()"),
        _stmt("out = r1")], None))
    if "out = r0" in got:
        failures.append(f"propagated a register a called closure writes: {got}")

    # comments and RAW snippets are preserved
    raw = emit.RawLines(["-- RAW dispatcher snippet, kept verbatim"])
    nodes = optimize_body([raw, _stmt("local r1"), _stmt("r1 = 1"),
                           emit.Comment("note"), _stmt("out = r1")], None)
    if nodes.count(raw) != 1:
        failures.append("RawLines node was dropped")
    if not any(isinstance(n, emit.Comment) and n.text == "note" for n in nodes):
        failures.append("Comment node was dropped")

    # the multret spill comment must invalidate the window it names
    spill = emit.Comment("UNRESOLVED multret: the results of this call spill "
                         "into r2.. and are not consumed by an adjacent call")
    got = _texts(optimize_body([_stmt("local r0, r2"), _stmt("r2 = r0"), spill,
                                _stmt("f()"), _stmt("out = r2")], None))
    if "out = r2" not in got:
        failures.append(f"spill window was not honoured: {got}")

    # an upvalue write inside a nested body is not a register of that body
    sub3 = emit.FuncDef("f_7", [], [_stmt("r0 = 1")])
    nodes = optimize_body([_stmt("local r1"), sub3], None)
    inner = [n for n in nodes if isinstance(n, emit.FuncDef)][0]
    if not any(isinstance(n, emit.Stmt) and n.text == "r0 = 1" for n in inner.body):
        failures.append("deleted an upvalue write inside a closure")

    # a local declared register is not deleted and no declaration is invented
    got = _texts(optimize_body([_stmt("local r1, r2, r3"), _stmt("r2 = 1"),
                                _stmt("out = r2")], None))
    if got[0] != "local r1, r2, r3":
        failures.append(f"local declaration changed: {got}")

    # the pass is idempotent
    once = optimize_body(body(*chain), ctx32)
    twice = optimize_body(once, ctx32)
    if _texts(once) != _texts(twice):
        failures.append(f"pass is not idempotent:\n  {_texts(once)}\n  {_texts(twice)}")

    if failures:
        print("SELFTEST FAILED")
        for f in failures:
            print(" - " + f)
        return 1
    print("selftest: all checks passed")
    return 0


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if "--selftest" in argv:
        return _selftest()
    if "--rules" in argv:
        _read_rule_env()
        for name, on in sorted(RULES.items()):
            print(f"{name:18s} {'on' if on else 'OFF'}   (disable with OPT_NO_{name}=1)")
        return 0
    print(__doc__.split("Public API")[0].strip()[:200])
    print("\nusage: python deobfuscator/lift/optimize.py --selftest | --rules")
    return 0


if __name__ == "__main__":
    sys.exit(main())
