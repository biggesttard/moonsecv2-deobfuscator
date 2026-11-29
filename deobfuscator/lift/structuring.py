"""Control-flow structuring: recover if/elseif/else, while, numeric for and
generic for from the block graph.

Region recovery, in the order it is tried for a conditional:

1. **short-circuit chains.**  A compiled `a or b` / `a and b` is a run of
   conditionals that all jump to the same block.  The chain is emitted as one
   boolean expression - `a or b or c` when the chain is used from its positive
   side, `a and b and c` (the complements of the same links) when it is used
   from its negated side.  Both spellings evaluate exactly the links the VM
   evaluated: link *i* is evaluated only when the accumulated value does not
   decide yet, in the same order, so the short-circuit behaviour is preserved.
   A link whose own block lifts to *statements* keeps the older flag form
   (`local _c = ...; if not _c then <statements> _c = <link> end`): moving those
   statements into the expression would delete a decision point the CFG still
   has, and there is no expression that can hold them.
2. **join region.**  Otherwise the arms' lowest common postdominator, *restricted
   to the region being emitted*, is the join; the arms become
   `if`/`elseif`/`else`.
3. **one-sided region.**  When the arms never reconverge (one of them returns),
   the smaller arm becomes the `if` body and emission continues at the other.

Loops come from back edges (`v` dominates `u` for the edge `u -> v`): `while` /
numeric `for` / generic `for` / `while true`, with `break` for every edge that
leaves the loop.  Every block must be emitted exactly once, which is checked per
prototype; anything the rules cannot express raises `Unstructured` and the driver
falls back to an explicit program-counter machine marked `-- UNSTRUCTURED region`.

Three refinements keep more prototypes out of that fallback, and none of them
invents a path:

* **Forwarding blocks.**  A block whose only op is a `JMP` has no statements, so
  a reference to it can be redirected to its target; `resolve()` does that where
  the identity of a block matters (a chain link's shared target, a loop's exit).
  Such a block is a no-op, so `run()` accepts it as never emitted.
* **Loops with several exit edges.**  The `break` of a `while`/`for` resumes at
  the code after the loop, so a loop may leave through any number of edges as
  long as they all forward to the *same* block - the loop's continuation.  That
  is checked by resolving every exit; a loop whose exits land in two different
  places is still refused (it has no single continuation).
* **Decision chains with a shared target.**  A run of pure tests that all select
  the same block is one boolean expression (`a or b or c`, or an `and` chain seen
  from the failing side); it is emitted as one tested expression.  The chain's two
  ends are then closed with whichever shape their postdominator allows: an `if`
  whose body flows into the continuation, an inverted `if` when the continuation
  is the shared target, or an `if`/`else` when they meet at a third block or both
  return.

On top of that, `collapse()` joins nested arm-only tests: `if a then if b then X
end end` has exactly the two outcomes of `if a and b then X end` (a is evaluated
before b, and neither arm has anywhere else to go), so a compiler's
guard-by-guard nest becomes one condition.  Only a test whose arm is *only*
another else-less `if` is joined, and never one whose condition is a structurer
flag.  A nest of `while` heads is deliberately left alone: joining them would
change which test runs on the next iteration.
"""
from __future__ import annotations

import re

import cfg
import emit

PURE_OPS = {
    "MOVE", "LOADK", "BOOL", "BOOL_SKIP", "NEWTABLE", "GETFIELD", "GETIDX",
    "GETGLOBAL", "GETUPVAL", "ADD", "SUB", "MUL", "DIV", "MOD", "POW",
    "ADDK", "SUBK", "MULK", "DIVK", "MODK", "POWK", "NOT", "LEN", "CONCAT",
}


class Unstructured(Exception):
    pass


# `shared_arm` returns where the region goes on, which may legitimately be
# "nowhere" because the arms end the region; this marker keeps that distinct from
# "the rule does not apply here".
NOT_SHARED = object()

# A structurer variable (`_iN`) in condition position.  `verify_regions.py`
# recognises a flag by exactly this shape and keeps the value one path saw, so a
# flag must never be buried inside a larger expression.
FLAG_COND = re.compile(r"^(?:not )?_i\d+$")


def _logical_operand(expr):
    """`expr` as an operand of `and`/`or`: only an `or` needs parentheses.

    Every operator a lifted condition can contain (comparison, `not`, arithmetic,
    concatenation, call) binds tighter than `and`/`or`, so those are safe as they
    are; `and` is associative, so only a nested `or` has to be bracketed.
    """
    return "(%s)" % expr if " or " in expr else expr


def _operand(expr):
    """`expr` in an operand slot, bracketed only where the grammar needs it.

    A value moved out of a register can hold anything, but in an operand slot of
    a comparison or of `not` every operator the lift produces (arithmetic,
    concatenation, `#`, a call, a comparison) already binds tighter.  Only a
    leading `not` and an `and`/`or` are looser and have to be bracketed:
    `not a == b` would otherwise mean `not (a == b)`.
    """
    e = expr.strip()
    if e.startswith("not ") or " and " in e or " or " in e:
        return "(%s)" % e
    return e


class _Values:
    """A `reg()` stand-in that reads a register's *value* instead of its name.

    `branch_conds` asks for the registers a test reads; used with this wrapper,
    that asks the lifter to fold the definition into the test, which it does only
    when the definition is pure, read once and dead at the end of the link (see
    `Lifter.val`).  Everything else keeps its register name.
    """

    def __init__(self, lifter):
        self.L = lifter

    def reg(self, index):
        return _operand(self.L.val(index))


def branch_conds(op, snips, lifter=None):
    """(expression chosen on the taken arm, expression on the fall-through arm).

    The operand order of the constant-comparison branches differs between
    handlers (`if(l[e[2]]<e[4])` and `if(e[2]<l[e[4]])` both exist), so the role
    of each operand is taken from the verbatim snippet, never guessed.  Register
    names come from the lifter: a nested function whose own register collides
    with a captured upvalue is renamed, and a condition that spelled `r<k>`
    literally would then test the captured value instead of the register.
    """
    name = op["op"]
    a = op["args"]

    def R(idx):
        return lifter.reg(idx) if lifter is not None else f"r{idx}"
    if name == "BF_TRUTHY":
        r = R(a[0])
        return r, f"not {r}"
    if name == "BF_FALSY":
        r = R(a[0])
        return f"not {r}", r
    if name == "TFORCALL":
        return f"{R(a[0] + 3)} ~= nil", f"{R(a[0] + 3)} == nil"
    if name == "FORLOOP":
        return R(a[0]), f"not {R(a[0])}"
    if not name.startswith(("BF_", "BT_")):
        raise Unstructured(f"not a branch op: {name}")
    kind = name[3:]
    if kind.endswith("_R"):
        left, right = R(a[0]), R(a[1])
        if not (_isreg(a[0]) and _isreg(a[1])):
            raise Unstructured(f"non-register operand in {name} {a}")
        syms = {"NE_R": ("==", "~="), "EQ_R": ("~=", "=="),
                "LE_R": (">", "<="), "LT_R": (">=", "<")}
        if kind not in syms:
            raise Unstructured(f"branch form {name}")
        taken, fall = syms[kind]
        return f"{left} {taken} {right}", f"{left} {fall} {right}"
    if snips.k_const_first(op):
        const, reg = a[0], a[1]
    else:
        reg, const = a[0], a[1]
    if not _isreg(reg):
        raise Unstructured(f"branch register {reg!r} out of range in {name} {a}")
    r0 = R(reg)
    k = emit.literal(const)
    if kind == "LT_K":
        return f"{k} >= {r0}", f"{k} < {r0}"
    if kind == "EQ_K":
        return f"{r0} ~= {k}", f"{r0} == {k}"
    if kind == "NE_K":
        return f"{r0} == {k}", f"{r0} ~= {k}"
    raise Unstructured(f"branch form {name}")


def _isreg(v):
    return isinstance(v, int) and not isinstance(v, bool) and 0 <= v <= 63


def pd_compute(succ):
    """Postdominators of an induced subgraph.  Nodes without an in-region
    successor postdominate only the virtual exit (reported as -1)."""
    nodes = sorted(succ)
    if not nodes:
        return {}
    exit_id = -1
    pred = {n: [] for n in nodes}
    pred[exit_id] = []
    for n in nodes:
        outs = succ[n]
        if not outs:
            pred[exit_id].append(n)
        for s in outs:
            pred[s].append(n)
    seen, order, stack = set(), [], [(exit_id, False)]
    while stack:
        b, done = stack.pop()
        if done:
            order.append(b)
            continue
        if b in seen:
            continue
        seen.add(b)
        stack.append((b, True))
        for p in pred[b]:
            if p not in seen:
                stack.append((p, False))
    order.reverse()
    index = {b: i for i, b in enumerate(order)}
    ipdom = {exit_id: exit_id}
    changed = True
    while changed:
        changed = False
        for b in order:
            if b == exit_id:
                continue
            outs = [s for s in succ[b] if s in ipdom] or [exit_id]
            new = outs[0]
            for s in outs[1:]:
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
    return ipdom


class Structurer:
    def __init__(self, proto, lifter, ctx):
        self.p = proto
        self.L = lifter
        self.ctx = ctx
        self.snips = ctx.snips
        self.emitted = {}
        self.loops_done = set()
        self._pd_cache = {}

    # -- entry -------------------------------------------------------------
    def run(self):
        body = self.region(0, frozenset(), None, 0)
        missing = [b.id for b in self.p.blocks if not self.emitted.get(b.id)]
        real = [b.id for b in self.p.blocks if not self.emitted.get(b.id)
                and not self.is_trampoline(b.id)]
        if real:
            raise Unstructured(f"blocks never emitted: {real}")
        for bid in missing:
            self.ctx.count_region(self.p.index, "forwarding block folded")
        return collapse_arms(body)

    # -- block kinds -------------------------------------------------------
    def is_trampoline(self, bid):
        """A single-op `JMP` block: no statements, so it can be skipped.

        A loop header or a cut point of the region walk is never folded: the
        block has to stay addressable as the loop's head / region boundary.
        """
        blk = self.p.blocks[bid]
        if blk.end - blk.start != 1:
            return False
        if self.p.order_op(blk.start)["op"] != "JMP":
            return False
        if bid in self.p.loops_by_header:
            return False
        return len(self.targets(bid)) == 1

    def resolve(self, bid):
        """The first block reached from `bid` that is not a forwarding block."""
        seen = set()
        while bid is not None and bid not in seen and self.is_trampoline(bid):
            seen.add(bid)
            bid = self.targets(bid)[0]
        return bid

    # -- helpers -----------------------------------------------------------
    def last_pos(self, bid):
        return self.p.blocks[bid].last

    def last_op(self, bid):
        return self.p.order_op(self.p.blocks[bid].last)

    def targets(self, bid):
        pos = self.last_pos(bid)
        return [self.p.block_of[s] for s in self.p.succ[pos]]

    def take(self, bid):
        self.emitted[bid] = self.emitted.get(bid, 0) + 1

    def region_size(self, start, stops, cap=400):
        seen, stack, n = set(), [start], 0
        while stack and n < cap:
            b = stack.pop()
            if b in seen or b in stops:
                continue
            seen.add(b)
            n += 1
            stack.extend(self.p.blocks[b].succ)
        return n

    def postdom_for(self, start, stops):
        key = (start, frozenset(stops))
        hit = self._pd_cache.get(key)
        if hit is not None:
            return hit
        subset, stack = set(), [start]
        while stack:
            b = stack.pop()
            if b in subset or b in stops:
                continue
            subset.add(b)
            for s in self.p.blocks[b].succ:
                if s not in subset and s not in stops:
                    stack.append(s)
        succ = {b: [s for s in self.p.blocks[b].succ if s in subset] for b in subset}
        res = (subset, pd_compute(succ))
        self._pd_cache[key] = res
        return res

    @staticmethod
    def join_in(subset, pd, t, f):
        if t == f:
            return t
        chain = set()
        x = t
        while x is not None and x in pd and x in subset:
            chain.add(x)
            y = pd[x]
            x = y if y is not None and y in subset else None
        x = f
        while x is not None and x in pd and x in subset:
            if x in chain:
                return x
            y = pd[x]
            x = y if y is not None and y in subset else None
        return None

    # -- region emission ---------------------------------------------------
    def region(self, start, stops, lc, region_start):
        out = []
        b = start
        guard = 0
        limit = 4 * len(self.p.blocks) + 32
        while b is not None and b not in stops:
            guard += 1
            if guard > limit:
                raise Unstructured(f"runaway region from block {start}")
            if self.emitted.get(b):
                raise Unstructured(f"block {b} emitted twice")
            if b in self.p.loops_by_header and b not in self.loops_done:
                node, nxt = self.emit_loop(b, stops, lc)
                if node is not None:
                    out.append(node)
                b = nxt
                continue
            self.take(b)
            out.extend(self.L.lift_block(b))
            last = self.last_op(b)
            b = self.after_block(b, last, out, stops, lc, region_start)
        return out

    def after_block(self, b, last, out, stops, lc, region_start):
        name = last["op"]
        if cfg.is_return(last):
            out.extend(self.L.lift_terminator(self.last_pos(b)))
            return None
        if name in ("JMP", "BOOL_SKIP"):
            self.ctx.mark(self.p.index, self.last_pos(b), "struct")
            return self.goto(self.targets(b)[0], out, stops, lc)
        if name == "FORLOOP":
            return self.after_forloop(b, last, out, stops, lc)
        if cfg.is_cond(last):
            return self.after_cond(b, last, out, stops, lc, region_start)
        nxt = b + 1
        if nxt < len(self.p.blocks) and self.p.blocks[nxt].start == self.p.blocks[b].end:
            return nxt
        out.append(emit.Return())
        return None

    def guard_of(self, lc):
        if lc is None:
            return None
        return lc.get("guard")

    def goto(self, t, out, stops, lc):
        if lc is not None and t in lc["continue"]:
            self.ctx.count_region(self.p.index, "loop tail (iteration end)")
            return None
        guard = self.guard_of(lc)
        if guard is not None and t == guard[1]:
            out.append(emit.Stmt(f"{guard[0]} = true"))
            return None
        if t in stops:
            if lc is not None and t in lc["exits"]:
                out.append(emit.Break())
                self.ctx.count_region(self.p.index, "break")
            return None
        if self.emitted.get(t):
            raise Unstructured(f"jump back to already emitted block {t}")
        if lc is not None and t in lc["outer_exits"]:
            raise Unstructured(f"jump to an enclosing loop's exit block {t}")
        return t

    def arm_action(self, target, stops, lc):
        """Statements for an arm that leaves the current region."""
        guard = self.guard_of(lc)
        if guard is not None and target == guard[1]:
            return [emit.Stmt(f"{guard[0]} = true")]
        if target in stops:
            if lc is not None and target in lc["exits"]:
                return [emit.Break()]
            return []
        raise Unstructured(f"conditional arm leaves the region to block {target}")

    # -- conditionals ------------------------------------------------------
    def after_cond(self, b, last, out, stops, lc, region_start):
        self.ctx.mark(self.p.index, self.last_pos(b), "struct")
        t, f = self.targets(b)
        if t == f:
            return self.goto(t, out, stops, lc)
        taken_expr, fall_expr = branch_conds(last, self.snips, self.L)

        chain = self.cond_chain(t, f, stops)
        if chain:
            links, shared, end = chain
            node, nxt = self.emit_chain(taken_expr, fall_expr, t, f, links, shared, end,
                                        stops, lc, region_start)
            out.append(node)
            return nxt

        subset, pd = self.postdom_for(region_start, stops)
        t_in, f_in = t in subset, f in subset
        if not t_in and not f_in:
            acts = [self.arm_action(t, stops, lc), self.arm_action(f, stops, lc)]
            self.ctx.count_region(self.p.index, "if/else (both arms leave)")
            if not acts[0] and not acts[1]:
                out.append(emit.Comment("conditional folded: both arms leave to the same place"))
                self.ctx.count_fold(self.p.index, "redundant conditional")
                return None
            if not acts[0]:
                # only the fall-through arm has an effect: invert the test
                out.append(emit.If(fall_expr, acts[1], None))
                return None
            out.append(emit.If(taken_expr, acts[0], acts[1] if acts[1] else None))
            return None
        if not t_in:
            if t not in stops:
                raise Unstructured(f"taken arm leaves the region to block {t}")
            body = self.region(f, stops, lc, f)
            skip = self.arm_action(t, stops, lc)
            self.ctx.count_region(self.p.index, "if/else" if skip else "if")
            if skip and not body:
                # the fall-through arm has no statements of its own: invert the test
                out.append(emit.If(taken_expr, skip, None))
            elif body or skip:
                out.append(emit.If(fall_expr, body, skip if skip else None))
            return None
        if not f_in:
            if f not in stops:
                raise Unstructured(f"fall arm leaves the region to block {f}")
            body = self.region(t, stops, lc, t)
            skip = self.arm_action(f, stops, lc)
            self.ctx.count_region(self.p.index, "if/else" if skip else "if")
            if skip and not body:
                out.append(emit.If(fall_expr, skip, None))
            elif body or skip:
                out.append(emit.If(taken_expr, body, skip if skip else None))
            return None
        join = self.join_in(subset, pd, t, f)
        if join is None:
            # The arms do not reconverge *inside* this region.  They may still
            # reconverge at a block the enclosing region already stops at (that is
            # the usual `if ... then A else B end` whose join is the outer one);
            # in that case both arms are region leaves and become `if`/`else`.
            gj = self.p.join_of(t, f)
            outer = gj if gj is not None and gj != self.p.exit_block else None
            if outer is not None:
                shared = self.shared_arm(t, f, outer, out, stops, lc,
                                         taken_expr, fall_expr)
                if shared is not NOT_SHARED:
                    return shared
            if outer is not None and outer in stops:
                self.ctx.count_region(self.p.index, "if/else (arms meet outside)")
                body_t = self.region(t, stops, lc, t)
                body_f = self.region(f, stops, lc, f)
                out.append(emit.If(taken_expr, body_t, body_f if body_f else None))
                return None
            return self.one_sided(taken_expr, fall_expr, t, f, out, stops, lc)
        if join == t:
            body = self.region(f, frozenset(stops | {t}), lc, f)
            self.ctx.count_region(self.p.index, "if")
            if body:
                out.append(emit.If(fall_expr, body, None))
            return None if t in stops else t
        if join == f:
            body = self.region(t, frozenset(stops | {f}), lc, t)
            self.ctx.count_region(self.p.index, "if")
            if body:
                out.append(emit.If(taken_expr, body, None))
            return None if f in stops else f
        shared = self.shared_arm(t, f, join, out, stops, lc, taken_expr, fall_expr)
        if shared is not NOT_SHARED:
            return shared
        body_t = self.region(t, frozenset(stops | {join}), lc, t)
        body_f = self.region(f, frozenset(stops | {join}), lc, f)
        self.ctx.count_region(self.p.index, "if/else")
        out.append(emit.If(taken_expr, body_t, body_f if body_f else None))
        return None if join in stops else join

    def guarded_pair(self, first, second, join, out, stops, lc, first_expr):
        """Emit two regions that may run into each other, each block exactly once.

        `first` is entered under `first_expr`; a jump to `join` from inside it sets
        a flag, and only when that flag is clear does `second` run.  A path that
        falls out of `first` for any other reason has therefore reached `second`'s
        entry, and `second` is emitted (once) right behind it.
        """
        var = self.ctx.new_loop_var()
        out.append(emit.Stmt(f"local {var} = false"))
        inner = dict(lc) if lc else {"exits": set(), "continue": set(),
                                     "outer_exits": set()}
        inner["guard"] = (var, join)
        first_region = self.region(first, frozenset(stops | {join, second}), inner, first)
        if first_region:
            out.append(emit.If(first_expr, first_region, None))
        second_region = self.region(second, frozenset(stops | {join}), lc, second)
        if second_region:
            out.append(emit.If(f"not {var}", second_region, None))
        self.ctx.count_region(self.p.index, "guarded arm")
        return None if join in stops else join

    def shared_arm(self, t, f, join, out, stops, lc, taken_expr, fall_expr):
        """`guarded_pair` for the arms of a conditional, or NOT_SHARED.

        The arm that the other one cannot reach goes first, because the flag only
        protects against running *into* the second arm.
        """
        if t in self.reachable(f, frozenset(stops | {join})):
            return self.guarded_pair(f, t, join, out, stops, lc, fall_expr)
        if f in self.reachable(t, frozenset(stops | {join})):
            return self.guarded_pair(t, f, join, out, stops, lc, taken_expr)
        return NOT_SHARED

    def reachable(self, start, stops):
        seen, stack = set(), [start]
        while stack:
            b = stack.pop()
            if b in seen or b in stops:
                continue
            seen.add(b)
            stack.extend(self.p.blocks[b].succ)
        return seen

    def one_sided(self, taken_expr, fall_expr, t, f, out, stops, lc):
        # the VM lays the untaken arm out as the next block, so on a tie the
        # fall-through arm is the `if` body; a terminal arm is preferred when it
        # is strictly smaller (that is the `if c then return ... end` shape).
        # The arm that is not the body still has to keep its exit action (a
        # `break`, or a guard flag), so it becomes the else branch when it leaves
        # the region.
        size_t = self.region_size(t, frozenset(stops | {f}))
        size_f = self.region_size(f, frozenset(stops | {t}))
        if size_t < size_f:
            body = self.region(t, frozenset(stops | {f}), lc, t)
            skip = self.arm_action(f, stops, lc) if f in stops else []
            if skip and not body:
                out.append(emit.If(fall_expr, skip, None))
            elif body or skip:
                out.append(emit.If(taken_expr, body, skip if skip else None))
            return None if f in stops else f
        body = self.region(f, frozenset(stops | {t}), lc, f)
        skip = self.arm_action(t, stops, lc) if t in stops else []
        if skip and not body:
            out.append(emit.If(taken_expr, skip, None))
        elif body or skip:
            out.append(emit.If(fall_expr, body, skip if skip else None))
        return None if t in stops else t

    # -- short-circuit condition chains ------------------------------------
    def test_block(self, bid):
        """A block that ends in a one-target-each-way test and nothing else that
        can leave it.  Its statements are lifted into the chain unchanged, so they
        may have side effects as long as they stay between the tests that bracket
        them, which is what the chain emission does."""
        last = self.p.order_op(self.p.blocks[bid].last)
        return cfg.is_cond(last) and last["op"] not in ("FORLOOP", "TFORCALL")

    def chain_links(self, shared, cont, stops):
        """Links of a decision chain: pure tests, each with one predecessor, all
        of which select the same block `shared`.

        Walks from `cont`; every link must reach `shared` on one arm and the next
        link (or the chain's end) on the other.  Returns `([(block, taken_selects)],
        end)`: `taken_selects` says which of the link's two arms (the taken one or
        the fall-through one) chooses `shared`, so the expression can be rebuilt
        with the right polarity later.  None when the first block is not
        continued by such a test.
        """
        links = []
        cur = cont
        seen = set()
        while cur is not None and len(links) < 8:
            if cur == shared or cur in stops or cur in seen or self.emitted.get(cur):
                break
            if cur in self.p.loops_by_header:
                break
            if len(self.p.blocks[cur].pred) != 1 or not self.test_block(cur):
                break
            taken_expr, fall_expr = branch_conds(self.last_op(cur), self.snips, self.L)
            t2, f2 = (self.resolve(x) for x in self.targets(cur))
            if t2 == shared:
                selects_taken, other = True, f2
            elif f2 == shared:
                selects_taken, other = False, t2
            else:
                break
            if other == shared or other == cur:
                break
            seen.add(cur)
            links.append((cur, selects_taken))
            cur = other
        if not links:
            return None
        if self.emitted.get(cur) and cur not in stops:
            return None
        return links, cur

    def cond_chain(self, t, f, stops):
        """A run of pure tests sharing one target: `a or b or c` and its `and`
        dual.  Both orientations are tried, because which arm of the first test
        continues the chain depends on the polarity the compiler chose.
        """
        rt, rf = self.resolve(t), self.resolve(f)
        for shared, cont in ((rt, rf), (rf, rt)):
            if shared == cont or shared in stops or self.emitted.get(shared):
                continue
            got = self.chain_links(shared, cont, stops)
            if got:
                return got[0], shared, got[1]
        return None

    def lift_link(self, bid):
        """(`statements`, `(selects, complements)`) for one chain link block.

        A link's test is the block's terminator, and a plain lift never asks the
        lifter for it, so the operand loads the test reads stay statements
        (`r4 = r2 - r3; if r4 ~= r5`).  Lifting the block *with* its terminator -
        the terminator itself contributing no statement, only reading its
        registers as values - is what folds those loads into the test.  The fold
        happens only where the lifter proves it safe (read once, dead at the
        link's exit), so no value that is observed later moves into the
        condition; whatever stays a statement keeps the flag form.

        A block whose terminator already has a lowering handler is left to the
        ordinary lift, so a future emitter change cannot be bypassed here.
        """
        lifter = self.L
        last = self.last_op(bid)
        name = "op_" + last["op"]
        if getattr(lifter, name, None) is not None:
            return list(lifter.lift_block(bid)), branch_conds(last, self.snips, lifter)
        got = {}
        orig_setreg = lifter.setreg

        def test(op, args, pos, _wanted=got):
            _wanted["pair"] = branch_conds(op, self.snips, _Values(lifter))

        def setreg(reg, expr, pure=True):
            """Let a call's result stay foldable while this link is lifted.

            `Lifter.op_CALL` stores a call's result un-foldable, because a call is
            not a pure value; in a link that call is the only producer of what the
            test reads, and dropping its pending state would leave its statement
            behind.  What `pure=False` protects against - a pending value
            surviving an effect - is kept: everything else is invalidated first,
            and whether the value may actually move is still decided by the
            lifter's own use and liveness check.
            """
            if not pure:
                lifter.invalidate()
            return orig_setreg(reg, expr, True)

        setattr(lifter, name, test)
        lifter.setreg = setreg
        try:
            stmts = list(lifter.lift_block(bid, include_terminator=True))
        finally:
            delattr(lifter, name)
            del lifter.setreg
        return stmts, got["pair"]

    def emit_chain(self, taken_expr, fall_expr, t, f, links, shared, end,
                   stops, lc, region_start):
        sel = (taken_expr, fall_expr) if shared == self.resolve(t) else (fall_expr, taken_expr)
        lifted = []
        for bid, selects_taken in links:
            stmts, pair = self.lift_link(bid)
            if not selects_taken:
                pair = (pair[1], pair[0])
            self.take(bid)
            self.ctx.mark(self.p.index, self.last_pos(bid), "struct")
            lifted.append((bid, pair, stmts))
        nodes = []
        cond = self.fold_chain(sel, lifted)
        if cond is not None:
            self.ctx.count_fold(self.p.index, "condition chain folded into one expression")
        else:
            # A link carried statements of its own: keep the flag form, which is
            # what evaluates them at exactly the link's position.
            var = self.ctx.new_loop_var()
            nodes.append(emit.Stmt(f"local {var} = {sel[0]}"))
            for _bid, pair, stmts in lifted:
                nodes.append(emit.If(f"not {var}",
                                     stmts + [emit.Stmt(f"{var} = {pair[0]}")], None))
            cond = _Cond(var, f"not {var}", materialised=True)
        tail = []
        nxt = self.emit_chain_tail(cond, shared, end, tail, stops, lc, region_start)
        if not cond.used and not cond.materialised:
            # No shape asked for the outcome, but the VM still evaluated the links
            # to choose its edge: keep that evaluation (and only it) here.
            tail.insert(0, emit.If(cond.pos, [], None))
        nodes.extend(tail)
        self.ctx.count_region(self.p.index, "short-circuit condition chain")
        return (nodes[0] if len(nodes) == 1 else _Seq(nodes)), nxt

    def fold_chain(self, sel, links):
        """The whole chain as one `and`/`or` expression, or None.

        A link may only become part of the expression when its block lifts to no
        statements at all: its statements would have to be inlined into the test,
        and then the block's decision point disappears from the emitted tree while
        the CFG still has it - which is exactly what `verify_regions` compares. A
        link with statements therefore keeps the flag form.
        """
        pairs = [sel] + [pair for _bid, pair, _stmts in links]
        if any(stmts for _bid, _pair, stmts in links):
            return None
        return _Cond(" or ".join(_logical_operand(pair[0]) for pair in pairs),
                     " and ".join(_logical_operand(pair[1]) for pair in pairs))

    def emit_chain_tail(self, cond, shared, end, nodes, stops, lc, region_start):
        """Close a decision chain: `cond` tells whether a test selected `shared`.

        How the two outcomes are written depends on where they reconverge: the
        selected block may flow into the other outcome (plain `if`), the other
        outcome may flow into the selected block (the `if` is inverted around it),
        or they may meet at a third block / both leave the region (`if`/`else`).
        The outcome is consulted exactly once, so an expression spelling of it is
        evaluated exactly as often as the VM's own test was.
        """
        if shared in stops and end in stops:
            # both outcomes are already region leaves: only their exit action differs
            act_s = self.arm_action(shared, stops, lc)
            act_e = self.arm_action(end, stops, lc)
            if act_s or act_e:
                nodes.append(emit.If(cond.when(True), act_s, act_e if act_e else None))
            return None
        subset, pd = self.postdom_for(region_start, stops)
        join = None
        if shared in subset and end in subset:
            join = self.join_in(subset, pd, shared, end)
        if join is None:
            gj = self.p.join_of(shared, end)
            if gj is not None and gj != self.p.exit_block and (gj in subset or gj in stops):
                join = gj
        if join is not None and join == end:
            body = self.region(shared, frozenset(stops | {end}), lc, shared)
            if body:
                nodes.append(emit.If(cond.when(True), body, None))
            return None if end in stops else end
        if join is not None and join == shared:
            body = self.region(end, frozenset(stops | {shared}), lc, end)
            if body:
                nodes.append(emit.If(cond.when(False), body, None))
            return None if shared in stops else shared
        # The two outcomes meet at a third block (or both leave the region).  An
        # `if`/`else` is only faithful when neither outcome can run into the
        # other's entry; otherwise the shared tail is emitted once, behind a flag.
        bound = frozenset(stops) if join is None else frozenset(stops | {join})
        if join is not None:
            if end in self.reachable(shared, bound):
                return self.guarded_pair(shared, end, join, nodes, stops, lc,
                                         cond.when(True))
            if shared in self.reachable(end, bound):
                return self.guarded_pair(end, shared, join, nodes, stops, lc,
                                         cond.when(False))
        body_s = self.region(shared, bound | {end}, lc, shared)
        body_e = self.region(end, bound | {shared}, lc, end)
        if body_s or body_e:
            nodes.append(emit.If(cond.when(True), body_s, body_e if body_e else None))
        return None if join is None or join in stops else join

    # -- numeric for -------------------------------------------------------
    def after_forloop(self, b, last, out, stops, lc):
        pos = self.last_pos(b)
        self.ctx.mark(self.p.index, pos, "struct")
        a = last["args"]
        taken, fall = self.targets(b)
        if not (isinstance(a[1], int) and a[1] > pos):
            raise Unstructured(f"FORLOOP outside a recognised loop (op {self.p.order[pos]})")
        loop = self.p.loops_by_header.get(fall)
        if loop is None:
            raise Unstructured(f"numeric for without a back edge (op {self.p.order[pos]})")
        if len(loop["latches"]) != 1:
            raise Unstructured("numeric for with several latches")
        latch = next(iter(loop["latches"]))
        if self.last_op(latch)["op"] != "FORLOOP":
            raise Unstructured("numeric for whose latch is not a FORLOOP")
        exits, exit_b = self.loop_exits(fall, loop)
        if exit_b is None:
            raise Unstructured(f"numeric for with {len(loop['exits'])} exits "
                               f"{sorted(loop['exits'])} that do not resume at one block")
        self.loops_done.add(fall)
        outer = set(lc["outer_exits"]) if lc else set()
        lc_body = {"exits": exits, "continue": {fall}, "header": fall,
                   "outer_exits": outer | set(stops),
                   "guard": (lc.get("guard") if lc else None)}
        body = self.region(fall, frozenset(stops | exits | {latch}), lc_body, fall)
        self.take(latch)
        self.ctx.mark(self.p.index, self.last_pos(latch), "struct")
        tail = self.L.lift_block(latch)
        counter = self.loop_var()
        pre = [emit.Stmt(f"{self.L.reg(a[0] + 3)} = {counter}")]
        out.append(emit.NumFor(counter, self.L.reg(a[0]), self.L.reg(a[0] + 1),
                               self.L.reg(a[0] + 2), body + tail, pre))
        self.ctx.count_region(self.p.index, "numeric for")
        return None if exit_b in stops else exit_b

    # -- loops -------------------------------------------------------------
    def loop_exits(self, hdr, loop):
        """(`stop set` for the body region, the block control resumes at).

        A `break` resumes after the loop, so every edge that leaves the loop has
        to land on one and the same block.  Blocks in between must be forwarding
        blocks (`resolve`), otherwise the loop has no single continuation and the
        pc-machine fallback is still the only faithful emission.
        """
        raw = set(loop["exits"])
        sinks = {self.resolve(b) for b in raw}
        if len(sinks) != 1:
            return raw, None
        sink = next(iter(sinks))
        if sink in loop["nodes"]:
            return raw, None
        return raw | sinks, sink

    def emit_loop(self, hdr, stops, lc):
        loop = self.p.loops_by_header[hdr]
        nodes = loop["nodes"]
        latches = loop["latches"]
        exits, exit_b = self.loop_exits(hdr, loop)
        if exit_b is None:
            raise Unstructured(f"loop at block {hdr} has {len(loop['exits'])} exits "
                               f"{sorted(loop['exits'])} that do not resume at one block")
        outer = set(lc["outer_exits"]) if lc else set()
        self.loops_done.add(hdr)
        last = self.last_op(hdr)

        if last["op"] == "TFORCALL":
            return self.emit_genfor(hdr, loop, stops, outer, exit_b, lc, exits)

        if last["op"] == "JMP" and latches:
            self.take(hdr)
            head = self.L.lift_block(hdr)
            self.ctx.mark(self.p.index, self.last_pos(hdr), "struct")
            target = self.targets(hdr)[0]
            lc_body = {"exits": exits, "continue": {hdr}, "header": hdr,
                       "outer_exits": outer | set(stops),
                       "guard": (lc.get("guard") if lc else None)}
            body = self.region(target, frozenset(stops | exits | {hdr}), lc_body, target)
            self.ctx.count_region(self.p.index, "while true")
            return emit.While("true", head + body), (None if exit_b in stops else exit_b)

        if cfg.is_cond(last) and last["op"] != "FORLOOP":
            succs = self.targets(hdr)
            inside = [s for s in succs if s in nodes]
            outside = [s for s in succs if s not in nodes]
            if len(inside) == 1 and len(outside) == 1:
                taken_expr, fall_expr = branch_conds(last, self.snips, self.L)
                stay = taken_expr if succs[0] == inside[0] else fall_expr
                leave = fall_expr if succs[0] == inside[0] else taken_expr
                if inside[0] == hdr:
                    raise Unstructured("single-block loop")
                self.take(hdr)
                head = self.L.lift_block(hdr)
                self.ctx.mark(self.p.index, self.last_pos(hdr), "struct")
                lc_body = {"exits": exits, "continue": {hdr}, "header": hdr,
                           "outer_exits": outer | set(stops),
                           "guard": (lc.get("guard") if lc else None)}
                body = self.region(inside[0], frozenset(stops | exits | {hdr}),
                                   lc_body, inside[0])
                if self.head_precedes_test(hdr, last):
                    # the header's own statements do not feed the test, so the
                    # test may be evaluated before them
                    self.ctx.count_region(self.p.index, "while")
                    return (emit.While(stay, head + body),
                            None if exit_b in stops else exit_b)
                # A `while c do` evaluates `c` *before* its body, but the header
                # block computes the registers `c` reads, and it runs again on
                # every iteration: the test has to stay behind those statements.
                self.ctx.count_region(self.p.index, "while true (head-tested)")
                return (emit.While("true", head + [emit.If(leave, [emit.Break()])] + body),
                        None if exit_b in stops else exit_b)
        raise Unstructured(f"loop header block {hdr} ends with {last['op']}")

    def head_precedes_test(self, hdr, last):
        """True when `while <test> do <head> ... end` is faithful.

        The head's statements are executed on entry and again on every iteration,
        so they may only be moved behind the test when they cannot change what
        the test reads.
        """
        blk = self.p.blocks[hdr]
        written = set()
        for p in range(blk.start, blk.last):
            written |= cfg.op_writes(self.p.order_op(p), self.snips)
        return not (written & cfg.op_reads(last, self.snips))

    def emit_genfor(self, hdr, loop, stops, outer, exit_b, lc, exits):
        last = self.last_op(hdr)
        a = last["args"]
        base, count, taken, fall = a[0], a[1], a[2], a[3]
        if taken not in self.p.pos:
            raise Unstructured("generic for body is unreachable")
        taken_b = self.p.block_of[self.p.pos[taken]]
        if taken_b not in loop["nodes"]:
            raise Unstructured("generic for body is not inside its loop")
        self.take(hdr)
        pre = self.L.lift_block(hdr)
        self.ctx.mark(self.p.index, self.last_pos(hdr), "struct")
        if pre:
            # The header block runs again on every iteration, *before* the
            # iterator call.  `for ... in ... do` cannot express anything ahead of
            # that call, so those statements have no faithful place in the loop.
            raise Unstructured("generic for whose header block has statements "
                               "before the iterator call")
        lc_body = {"exits": exits, "continue": {hdr}, "header": hdr,
                   "outer_exits": outer | set(stops),
                   "guard": (lc.get("guard") if lc else None)}
        body = self.region(taken_b, frozenset(stops | exits | {hdr}), lc_body, taken_b)
        cnt = count if isinstance(count, int) and 1 <= count <= 4 else 2
        n = self.loop_var("")
        names = [f"{'kvwx'[i]}{n}" for i in range(cnt)]
        targets = [self.L.reg(base + 3 + i) for i in range(cnt)]
        pre2 = [emit.Stmt(f"{', '.join(targets)} = {', '.join(names)}")]
        exprs = [self.L.reg(base), self.L.reg(base + 1), self.L.reg(base + 2)]
        self.ctx.count_region(self.p.index, "generic for")
        return (emit.GenFor(names, exprs, body, pre2),
                None if exit_b in stops else exit_b)

    # -- naming ------------------------------------------------------------
    def loop_var(self, prefix="i"):
        """A name for a loop variable, keeping the driver's counter.

        The counter is what makes the name unique across the whole output, so it
        is reused; only the `_i` prefix is dropped, because that prefix says
        "structurer temporary" and a loop variable is not one.  Guard flags keep
        it: `verify_regions.py` recognises a structurer flag by exactly the
        `_i<digits>` shape.
        """
        return prefix + re.sub(r"\D", "", self.ctx.new_loop_var())


def collapse_arms(body):
    """`if a then if b then X end end` -> `if a and b then X end`.

    The two forms have the same outcomes: `a` is evaluated before `b`, and `b`
    only when `a` held, which is what `and` does; neither arm has anywhere else
    to go, so no path is added or lost.  This is what turns a compiler's
    guard-by-guard nest (a chain of `if ~= 1 then if ~= 2 then`) into one
    condition, and it is also what closes a folded decision chain into its
    enclosing guard.

    `run()` applies it to the tree the structurer built.  A pass that later turns
    the statements in front of such a nest into part of a condition (the
    optimiser's value folding does exactly that) can leave the same shape behind,
    so the function is usable on any statement list and should be applied again
    after such a pass.
    """
    out = []
    for node in body:
        if isinstance(node, emit.If):
            node.then_body = collapse_arms(node.then_body)
            if node.else_body:
                node.else_body = collapse_arms(node.else_body)
            # An outer `else` would run when the *inner* test fails, which the
            # joined condition cannot express, and a structurer flag has to stay
            # a test of its own.
            while (node.else_body is None
                   and len(node.then_body) == 1
                   and isinstance(node.then_body[0], emit.If)
                   and node.then_body[0].else_body is None
                   and not FLAG_COND.match(node.cond)
                   and not FLAG_COND.match(node.then_body[0].cond)):
                inner = node.then_body[0]
                node = emit.If(f"{_logical_operand(node.cond)} and "
                               f"{_logical_operand(inner.cond)}",
                               inner.then_body, None)
        elif isinstance(node, (emit.While, emit.NumFor, emit.GenFor, emit.DoBlock)):
            node.body = collapse_arms(list(node.body))
        out.append(node)
    return out


class _Cond:
    """The outcome of a decision chain, in both spellings.

    `pos` is true when one of the chain's tests selected the shared block, `neg`
    when none did.  Both are built from the same link expressions in the same
    order (`or` over the links, `and` over their complements), so replacing the
    chain with either spelling evaluates exactly the links the VM evaluated, in
    the same order.  A chain whose links keep statements has no expression: it
    keeps a flag variable, and then the two spellings are `v` / `not v`
    (`materialised`), which is also what already evaluates `pos` where it stands.
    """

    def __init__(self, pos, neg, materialised=False):
        self.pos = pos
        self.neg = neg
        self.materialised = materialised
        self.used = materialised

    def when(self, positive):
        """The spelling for one outcome, recording that the outcome was needed."""
        self.used = True
        return self.pos if positive else self.neg


class _Seq(emit.Node):
    """A node that renders several sibling nodes (used for condition chains)."""

    def __init__(self, nodes):
        self.nodes = nodes

    def render(self, level):
        lines = []
        for node in self.nodes:
            lines.extend(node.render(level))
        return lines
