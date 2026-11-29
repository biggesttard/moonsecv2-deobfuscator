"""CFG, dominance and loop analysis for the lifted MoonSec V2 IR.

The IR (`out/ir/index.json`) is a flat op list per prototype; control flow is
carried by `JMP`, by the conditional ops (`BF_*`/`BT_*`, `FORLOOP`, `TFORCALL`)
which store `[..., taken, fallthrough]`, and by `BOOL_SKIP` which always skips the
next op (that op is a dead branch record the fused dispatcher jumps over).

Everything here works in *position* space: the reachable ops of a prototype are
sorted into an order list and addressed by index into that list, so pruning the
unreachable records leaves a dense CFG.  Positions are mapped back to IR op
indices for printing/diagnostics.
"""
from __future__ import annotations

import json
import os

RETURN_OPS = {"RETURN", "RETURN_MULTI", "TAILCALL"}
COND_PREFIX = ("BF_", "BT_")
LOOP_CONDS = {"FORLOOP", "TFORCALL"}

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))


def is_cond(op):
    """Two-target branch: `BF_*`, `BT_*`, `FORLOOP`, `TFORCALL`."""
    return op["op"].startswith(COND_PREFIX) or op["op"] in LOOP_CONDS


def is_return(op):
    return op["op"] in RETURN_OPS


def is_terminator(op):
    return is_cond(op) or is_return(op) or op["op"] == "JMP"


def raw_successors(ops, i):
    """Successor op indices, using the verified pc->IR mapping conventions."""
    if not (0 <= i < len(ops)):
        return []
    op = ops[i]
    name = op["op"]
    if name in RETURN_OPS:
        return []
    if name == "JMP":
        return [op["args"][-1]]
    if is_cond(op):
        return [op["args"][-2], op["args"][-1]]
    step = 1 + (op.get("skip") or 0)
    return [i + step] if i + step < len(ops) else []


def param_counts():
    """path-tuple -> parameter count, from the prototype header (field 3)."""
    import sys

    sys.path.insert(0, os.path.join(ROOT, "deobfuscator"))
    import binread

    dump = binread.load(os.path.join(ROOT, "out", "unpacked", "protos.bin"))
    out = {}

    def walk(proto, path):
        out[tuple(path)] = int(proto.get(3) or 0)
        kids = proto.get(2)
        if isinstance(kids, dict):
            for k in sorted(kids, key=str):
                kid = kids[k]
                if isinstance(kid, dict):
                    walk(kid, path + [k])

    walk(dump["root"], [])
    return out


class Block:
    """A straight-line run of reachable ops: positions [start, end)."""

    __slots__ = ("id", "start", "end", "succ", "pred")

    def __init__(self, bid, start, end):
        self.id = bid
        self.start = start
        self.end = end
        self.succ = []
        self.pred = []

    @property
    def last(self):
        return self.end - 1

    def __repr__(self):
        return f"B{self.id}[{self.start},{self.end})"


class Proto:
    def __init__(self, raw, params=0, snips=None):
        self.index = raw["index"]
        self.path = list(raw["path"])
        self.ops = raw["ops"]
        self.pc_map = raw["pc_map"]
        self.n_entries = raw["n_entries"]
        self.nparams = params
        self.snips = snips

        self.raw_succ = [raw_successors(self.ops, i) for i in range(len(self.ops))]
        # reachability from the entry op
        self.reach = set()
        stack = [0] if self.ops else []
        while stack:
            i = stack.pop()
            if i in self.reach or not (0 <= i < len(self.ops)):
                continue
            self.reach.add(i)
            stack.extend(self.raw_succ[i])
        self.dead = [i for i in range(len(self.ops)) if i not in self.reach]
        self.order = sorted(self.reach)
        self.pos = {op_i: p for p, op_i in enumerate(self.order)}
        self.succ = [[self.pos[t] for t in self.raw_succ[op_i]] for op_i in self.order]
        self.pred = [[] for _ in self.order]
        for p, ss in enumerate(self.succ):
            for s in ss:
                self.pred[s].append(p)

        self.blocks = []
        self.block_of = [0] * len(self.order)
        self._build_blocks()
        self.idom = self._dominators()
        self.ipdom = self._postdominators()
        self.loops = self._natural_loops()

    # -- construction ------------------------------------------------------
    def _build_blocks(self):
        if not self.order:
            return
        leaders = {0}
        for p in range(len(self.order)):
            if is_terminator(self.order_op(p)) or (self.order_op(p).get("skip") or 0):
                for s in self.succ[p]:
                    leaders.add(s)
                step = 1 + (self.order_op(p).get("skip") or 0)
                if p + step < len(self.order):
                    leaders.add(p + step)
        starts = sorted(leaders)
        for n, s in enumerate(starts):
            e = starts[n + 1] if n + 1 < len(starts) else len(self.order)
            blk = Block(n, s, e)
            self.blocks.append(blk)
            for p in range(s, e):
                self.block_of[p] = n
        for blk in self.blocks:
            last = blk.last
            for s in self.succ[last]:
                sb = self.block_of[s]
                if sb not in blk.succ:
                    blk.succ.append(sb)
                    self.blocks[sb].pred.append(blk.id)

    def order_op(self, p):
        return self.ops[self.order[p]]

    def block_ops(self, bid):
        blk = self.blocks[bid]
        return [self.order[p] for p in range(blk.start, blk.end)]

    # -- dominance ---------------------------------------------------------
    def _rpo(self):
        seen = set()
        order = []
        stack = [(0, False)]
        while stack:
            b, done = stack.pop()
            if done:
                order.append(b)
                continue
            if b in seen:
                continue
            seen.add(b)
            stack.append((b, True))
            for s in self.blocks[b].succ:
                if s not in seen:
                    stack.append((s, False))
        order.reverse()
        return order

    def _dominators(self):
        n = len(self.blocks)
        if not n:
            return {}
        rpo = self._rpo()
        index = {b: i for i, b in enumerate(rpo)}
        idom = {0: 0}
        changed = True
        while changed:
            changed = False
            for b in rpo:
                if b == 0:
                    continue
                preds = [p for p in self.blocks[b].pred if p in idom]
                if not preds:
                    continue
                new = preds[0]
                for p in preds[1:]:
                    a, c = new, p
                    while a != c:
                        while index[a] > index[c]:
                            a = idom[a]
                        while index[c] > index[a]:
                            c = idom[c]
                    new = a
                if idom.get(b) != new:
                    idom[b] = new
                    changed = True
        self._idom_index = index
        self._rpo = rpo
        self._dom_cache = {}
        return idom

    def dominates(self, a, b):
        """True if block a dominates block b."""
        key = (a, b)
        hit = self._dom_cache.get(key)
        if hit is not None:
            return hit
        res = False
        x = b
        for _ in range(len(self.blocks) + 1):
            if x == a:
                res = True
                break
            if x not in self.idom or self.idom[x] == x:
                break
            x = self.idom[x]
        self._dom_cache[key] = res
        return res

    def _postdominators(self):
        n = len(self.blocks)
        if not n:
            return {}
        exit_id = n  # virtual exit
        succ = [list(b.succ) for b in self.blocks] + [[]]
        pred = [[] for _ in range(n + 1)]
        for b, blk in enumerate(self.blocks):
            last = blk.last
            if not blk.succ or is_return(self.order_op(last)):
                succ[b].append(exit_id)
        if not any(succ[b] for b in range(n)):
            succ[0].append(exit_id)
        for b in range(n + 1):
            for s in succ[b]:
                pred[s].append(b)
                if s not in succ[b]:
                    pass
        # reverse postorder on the reverse graph from the exit
        seen = set()
        order = []
        stack = [(exit_id, False)]
        while stack:
            b, done = stack.pop()
            if done:
                order.append(b)
                continue
            if b in seen:
                continue
            seen.add(b)
            stack.append((b, True))
            for s in pred[b]:
                if s not in seen:
                    stack.append((s, False))
        order.reverse()
        index = {b: i for i, b in enumerate(order)}
        ipdom = {exit_id: exit_id}
        changed = True
        while changed:
            changed = False
            for b in order:
                if b == exit_id:
                    continue
                ss = [s for s in succ[b] if s in ipdom]
                if not ss:
                    continue
                new = ss[0]
                for s in ss[1:]:
                    a, c = new, s
                    while a != c:
                        while index[a] > index[c]:
                            a = ipdom[a]
                        while index[c] > index[a]:
                            c = ipdom[c]
                    new = a
                if ipdom.get(b) != new:
                    ipdom[b] = new
                    changed = True
        self.exit_block = exit_id
        return ipdom

    def postdominates(self, a, b):
        """True if block a is a postdominator of block b (a != exit allowed)."""
        x = b
        for _ in range(len(self.blocks) + 2):
            if x == a:
                return True
            y = self.ipdom.get(x)
            if y is None or y == x:
                return False
            x = y
        return False

    def join_of(self, a, b):
        """Lowest common postdominator of blocks a and b (or None)."""
        if a == b:
            return a
        chain = {}
        x = a
        for _ in range(len(self.blocks) + 2):
            chain[x] = len(chain)
            y = self.ipdom.get(x)
            if y is None or y == x:
                break
            x = y
        x = b
        for _ in range(len(self.blocks) + 2):
            if x in chain:
                return x
            y = self.ipdom.get(x)
            if y is None or y == x:
                return None
            x = y
        return None

    # -- loops -------------------------------------------------------------
    def _natural_loops(self):
        loops = {}
        for b, blk in enumerate(self.blocks):
            for s in blk.succ:
                if s == b or self.dominates(s, b):
                    hdr = s
                    loop = loops.setdefault(hdr, {"header": hdr, "nodes": {hdr},
                                                  "latches": set(), "exits": set()})
                    loop["latches"].add(b)
                    stack = [b]
                    while stack:
                        x = stack.pop()
                        if x in loop["nodes"]:
                            continue
                        loop["nodes"].add(x)
                        for p in self.blocks[x].pred:
                            if p not in loop["nodes"]:
                                stack.append(p)
        for hdr, loop in loops.items():
            for n in loop["nodes"]:
                for s in self.blocks[n].succ:
                    if s not in loop["nodes"]:
                        loop["exits"].add(s)
        self.loops_by_header = loops
        self.loop_of = {}
        # innermost loop for each block (smallest node set wins)
        for hdr, loop in loops.items():
            for n in loop["nodes"]:
                cur = self.loop_of.get(n)
                if cur is None or len(loop["nodes"]) < len(loops[cur]["nodes"]):
                    self.loop_of[n] = hdr
        return loops

    # -- liveness (block level, for the register folder) -------------------
    def block_liveness(self):
        """Returns lists of live-in/live-out register sets per block."""
        n = len(self.blocks)
        use = [set() for _ in range(n)]
        dfn = [set() for _ in range(n)]
        for b, blk in enumerate(self.blocks):
            for p in range(blk.start, blk.end):
                op = self.order_op(p)
                for r in op_reads(op, self.snips):
                    if r not in dfn[b]:
                        use[b].add(r)
                for r in op_writes(op, self.snips):
                    dfn[b].add(r)
        live_in = [set() for _ in range(n)]
        live_out = [set() for _ in range(n)]
        changed = True
        while changed:
            changed = False
            for b in range(n - 1, -1, -1):
                out = set()
                for s in self.blocks[b].succ:
                    out |= live_in[s]
                inn = use[b] | (out - dfn[b])
                if out != live_out[b] or inn != live_in[b]:
                    live_out[b] = out
                    live_in[b] = inn
                    changed = True
        return live_in, live_out


# --- register read/write sets ---------------------------------------------
#
# The operand *role* of a field is not always implied by the op name (the
# constant-comparison branches exist in both operand orders, and `MULK` takes its
# constant on the left).  Where an op is ambiguous the handler snippet decides -
# `snips` is the same verbatim table the lowering uses.

_MAXREG = 63          # the payload's highest register is 35; constants never are

_ARITH_BOTH = {"ADD", "SUB", "MUL", "DIV", "MOD", "POW"}
_ARITH_K_RIGHT = {"ADDK", "SUBK", "DIVK", "MODK", "POWK"}
_ARITH_K_LEFT = {"MULK"}


def _isreg(v):
    return isinstance(v, int) and not isinstance(v, bool) and 0 <= v <= _MAXREG


def op_reads(op, snips=None):
    n = op["op"]
    a = op["args"]
    if n == "MOVE":
        return {a[1]}
    if n == "GETFIELD":
        return {a[1]}
    if n in ("GETIDX", "SETIDX"):
        return {a[1], a[2]}
    if n == "SETFIELD":
        return {a[0], a[2]}
    if n == "SETFIELDK":
        return {a[0]}
    if n == "SETIDXK":
        return {a[0], a[1]}
    if n == "SETGLOBAL":
        return {a[1]}
    if n == "SETUPVAL":
        return {a[1]}
    if n == "SELF":
        return {a[1]}
    if n == "CALL":
        lo = a[0]
        hi = a[1] if isinstance(a[1], int) and a[1] >= lo else lo
        return set(range(lo, min(hi, _MAXREG) + 1))
    if n == "CALLTOP":
        return set(range(a[0], min(a[0] + 4, _MAXREG) + 1))
    if n == "CALLFIXED":
        return {a[0], a[0] + 1}
    if n == "TAILCALL":
        lo = a[0]
        hi = a[1] if isinstance(a[1], int) and a[1] >= lo else lo
        return set(range(lo, min(hi, _MAXREG) + 1))
    if n == "RETURN":
        return {a[0]} if len(a) == 2 else set()
    if n == "RETURN_MULTI":
        return set(range(a[0], min(a[0] + 4, _MAXREG) + 1))
    if n == "CONCAT":
        return set(range(a[1], min(a[2], _MAXREG) + 1))
    if n in ("NOT", "LEN"):
        return {a[1]}
    if n in _ARITH_BOTH:
        regs = {a[1]} if _isreg(a[1]) else set()
        if _isreg(a[2]) and (snips is None or snips.field_is_reg(op, 4)):
            regs.add(a[2])
        return regs
    if n in _ARITH_K_RIGHT:
        return {a[1]}
    if n in _ARITH_K_LEFT:
        return {a[2]}
    if n in ("BF_TRUTHY", "BF_FALSY", "FORLOOP", "TFORCALL"):
        if n == "FORLOOP":
            return {a[0], a[0] + 1, a[0] + 2}
        if n == "TFORCALL":
            return {a[0], a[0] + 1, a[0] + 2}
        return {a[0]}
    if n.startswith(("BF_", "BT_")):
        kind = n[3:]
        first, second = a[0], a[1]
        if kind.endswith("_R"):
            return {first, second}
        const_first = bool(snips.k_const_first(op)) if snips is not None else False
        return {second} if const_first else {first}
    return set()


def op_writes(op, snips=None):
    n = op["op"]
    a = op["args"]
    if n in ("MOVE", "LOADK", "BOOL", "BOOL_SKIP", "NEWTABLE", "GETFIELD", "GETIDX",
             "GETGLOBAL", "GETUPVAL", "CLOSURE", "NOT", "LEN", "CONCAT", "ADD", "SUB",
             "MUL", "DIV", "MOD", "POW", "MODK", "DIVK", "MULK", "ADDK", "SUBK", "POWK"):
        return {a[0]}
    if n == "SELF":
        return {a[0], a[0] + 1}
    if n == "CALL":
        if a[2] == -1:
            return set(range(a[0], min(a[0] + 4, _MAXREG) + 1))
        return {a[0]} if a[2] != 0 else set()
    if n == "CALLTOP":
        return {a[0]} if a[1] != 0 else set()
    if n == "CALLFIXED":
        return set(range(a[0], min(a[1], _MAXREG) + 1))
    if n == "CLOSE":
        return set(range(a[0], min(a[1], _MAXREG) + 1))
    if n == "FORLOOP":
        return {a[0], a[0] + 3}
    if n == "TFORCALL":
        span = a[1] if isinstance(a[1], int) and 1 <= a[1] <= 4 else 2
        return set(range(a[0] + 2, a[0] + 3 + span))
    return set()


def load(path=None, snips=None):
    path = path or os.path.join(ROOT, "out", "ir", "index.json")
    data = json.load(open(path, encoding="utf-8"))
    params = param_counts()
    return [Proto(p, params.get(tuple(p["path"]), 0), snips)
            for p in data["prototypes"]]


def by_index(protos):
    return {p.index: p for p in protos}
