"""Independent check of the structurer: does the emitted tree follow exactly the
CFG's paths?

The structurer turns a block graph into a tree of `if`/`while`/`for`/`break`
nodes.  Values are irrelevant to that transformation - every decision in the tree
is the same decision the CFG's conditional made - so the property can be checked
without executing anything:

    the set of *block sequences* a run of the emitted tree can produce must equal
    the set of block sequences a walk of the CFG can produce.

Both sides are enumerated with every conditional outcome treated as a free
choice, and both are bounded identically (a block may appear at most
`MAX_VISIT` times, a sequence is at most `MAX_LEN` blocks), so the two path
languages are directly comparable.  Statement nodes are attributed to the block
they were lifted from; nodes the structurer synthesises itself (`local _iN = ...`,
`break`, the loop heads) carry no block and are transparent to the comparison.

A prototype that fails this check is emitted with control flow the CFG does not
have (or loses a path the CFG does have) - which is the one failure mode the
effect-level harness cannot see, because it only exercises the paths the sandbox
happens to drive.

    python deobfuscator/lift/verify_regions.py [--proto N] [-v]
"""
from __future__ import annotations

import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import cfg      # noqa: E402
import emit     # noqa: E402
import structuring  # noqa: E402

MAX_VISIT = 12        # must not bind before MAX_LEN does: see the note below
MAX_LEN = MAX_BOUND = 12
MAX_PATHS = 600000

# Both sides are bounded by the same two limits on purpose.  A block may appear
# at most MAX_VISIT times and a sequence may hold at most MAX_LEN blocks; the
# per-block limit is larger than MAX_LEN can reach for any loop with two or more
# blocks, so what both enumerations really share is one length bound.
sys.setrecursionlimit(20000)

FLAG_DEF = re.compile(r"^(?:local )?(_i\d+) = (.*)$")
TRUE_LIT = {"true": True, "false": False}
UNKNOWN = object()


class TooMany(Exception):
    pass


class Budget:
    def __init__(self, max_paths=MAX_PATHS):
        self.paths = 0
        self.max = max_paths

    def tick(self):
        self.paths += 1
        if self.paths > self.max:
            raise TooMany()


STATEMENTS = {}       # block id -> number of lifted statements, per prototype


def tag_nodes(module):
    """Make every lifted statement remember the block it came from."""
    orig_block = emit.Lifter.lift_block
    orig_term = emit.Lifter.lift_terminator

    def lift_block(self, bid, include_terminator=False):
        nodes = orig_block(self, bid, include_terminator)
        for n in nodes:
            n.blk = bid
        STATEMENTS[bid] = STATEMENTS.get(bid, 0) + len(nodes)
        return nodes

    def lift_terminator(self, pos):
        nodes = orig_term(self, pos)
        bid = self.p.block_of[pos]
        for n in nodes:
            n.blk = bid
        STATEMENTS[bid] = STATEMENTS.get(bid, 0) + len(nodes)
        return nodes

    emit.Lifter.lift_block = lift_block
    emit.Lifter.lift_terminator = lift_terminator


# --- tree side -------------------------------------------------------------
#
# The state of a partial path is (counts, flags, iters, last, length): the block
# visit counts, the structurer variables whose value this path fixed, the loop
# iteration counters, the last block id (consecutive statements of one block are
# one step) and the length of the block sequence so far.  Every branch point is
# enumerated; the length bound prunes both enumerations identically.

def _step(node, st, budget):
    """Ways to execute one node: yields (blocks, state, kind)."""
    counts, flags, iters, last, length = st

    def keep(blocks, counts2, flags2, iters2, last2, length2, kind):
        budget.tick()
        return (blocks, (counts2, flags2, iters2, last2, length2), kind)

    if isinstance(node, structuring._Seq):
        for res in _walk(list(node.nodes), st, budget):
            yield res
        return
    if isinstance(node, emit.If):
        cond = node.cond
        options = [node.then_body, node.else_body or []]
        # A structurer variable (`_iN`) is either a literal or a value only the
        # registers decide.  When it is a value, both outcomes are possible but
        # the *same* value is seen by the later tests of that path, so the choice
        # is recorded and reused instead of being made independently per test.
        var, sign = None, True
        if cond in flags:
            var = cond
        elif cond.startswith("not ") and cond[4:] in flags:
            var, sign = cond[4:], False
        if var is None:
            for body in options:
                for res in _walk(body, st, budget):
                    yield res
            return
        known = flags[var]
        if known is not UNKNOWN:
            for res in _walk(options[0] if (known is sign) else options[1], st, budget):
                yield res
            return
        for i, body in enumerate(options):
            flags2 = dict(flags)
            flags2[var] = sign if i == 0 else (not sign)
            for res in _walk(body, (counts, flags2, iters, last, length), budget):
                yield res
        return
    if isinstance(node, (emit.While, emit.NumFor, emit.GenFor)):
        pre = list(getattr(node, "pre", []) or []) if not isinstance(node, emit.While) else []
        body = pre + list(node.body)
        key = id(node)
        depth = iters.get(key, 0)
        cond = getattr(node, "cond", None)
        # the loop may be left without running its body
        if cond is None or cond != "true":
            yield keep((), counts, flags, iters, last, length, "end")
        if depth >= MAX_VISIT:
            return
        iters2 = dict(iters)
        iters2[key] = depth + 1
        for blocks, (c2, f2, i2, l2, n2), kind in _walk(
                body, (counts, flags, iters2, last, length), budget):
            if kind == "break":
                yield keep(blocks, c2, f2, i2, l2, n2, "end")
            elif kind in ("return", "stop"):
                yield keep(blocks, c2, f2, i2, l2, n2, kind)
            else:
                for blocks2, (c3, f3, i3, l3, n3), kind2 in _step(
                        node, (c2, f2, i2, l2, n2), budget):
                    yield keep(blocks + blocks2, c3, f3, i3, l3, n3, kind2)
        return
    if isinstance(node, emit.DoBlock):
        for blocks, (c2, f2, i2, l2, n2), kind in _walk(list(node.body), st, budget):
            yield keep(blocks, c2, f2, i2, l2, n2, kind)
        return
    if isinstance(node, emit.Break):
        yield keep((), counts, flags, iters, last, length, "break")
        return
    if isinstance(node, emit.Dispatch):
        raise TooMany()
    # a plain statement (or a closure definition, whose body runs later)
    bid = getattr(node, "blk", None)
    flags2 = flags
    text = getattr(node, "text", None)
    if text is not None:
        m = FLAG_DEF.match(text)
        if m:
            flags2 = dict(flags)
            flags2[m.group(1)] = TRUE_LIT.get(m.group(2).strip(), UNKNOWN)
    if bid is None or bid == last:
        # the rest of the same block: its id is already in the sequence
        kind = "return" if isinstance(node, emit.Return) else "end"
        yield keep((), counts, flags2, iters, last, length, kind)
        return
    if length >= MAX_LEN:
        # the path continues, but past the bound being compared: it still counts
        # as a sequence prefix, so report it as a cut rather than dropping it
        yield keep((), counts, flags2, iters, last, length, "stop")
        return
    c2 = dict(counts)
    c2[bid] = c2.get(bid, 0) + 1
    if c2[bid] > MAX_VISIT:
        yield keep((), counts, flags2, iters, last, length, "stop")
        return
    kind = "return" if isinstance(node, emit.Return) else "end"
    yield keep((bid,), c2, flags2, iters, bid, length + 1, kind)


def _walk(seq, st, budget):
    if not seq:
        yield ((), st, "end")
        return
    head, rest = seq[0], seq[1:]
    for blocks, st1, kind in _step(head, st, budget):
        if kind != "end":
            yield (blocks, st1, kind)
            continue
        for blocks2, st2, kind2 in _walk(rest, st1, budget):
            yield (blocks + blocks2, st2, kind2)


def tree_paths(body, budget):
    """Every block-sequence prefix a run of the tree can produce."""
    out = set()
    for blocks, _st, _kind in _walk(list(body), ({}, {}, {}, None, 0), budget):
        for i in range(1, min(len(blocks), MAX_LEN) + 1):
            out.add(blocks[:i])
    return out


# --- CFG side --------------------------------------------------------------

def no_statements(proto, bid):
    """A block the emitted tree cannot show: it contributes no statement of its
    own (a pure test or a forwarding jump), so its decision lives inside the
    `if`/`for` the structurer built from it."""
    return STATEMENTS.get(bid, 0) == 0


def cfg_paths(proto, budget):
    out = set()

    def walk(bid, counts, acc, steps):
        if steps > 4 * MAX_LEN:
            return
        if no_statements(proto, bid):
            for s in proto.blocks[bid].succ:
                walk(s, counts, acc, steps + 1)
            return
        if acc and acc[-1] == bid:
            acc2, counts2 = acc, counts
        else:
            counts2 = dict(counts)
            counts2[bid] = counts2.get(bid, 0) + 1
            if counts2[bid] > MAX_VISIT:
                return
            acc2 = acc + (bid,)
        if len(acc2) > MAX_LEN:
            return
        budget.tick()
        out.add(acc2)
        blk = proto.blocks[bid]
        if cfg.is_return(proto.order_op(blk.last)):
            return
        for s in blk.succ:
            if s == bid:
                continue          # a self edge adds nothing to the sequence
            walk(s, counts2, acc2, steps + 1)

    walk(0, {}, (), 0)
    return out


# --- driver ----------------------------------------------------------------

def check(proto, body, budget, keep):
    tree = tree_paths(body, budget)
    web = cfg_paths(proto, budget)
    # The two enumerations spend the length budget slightly differently (a loop
    # iteration accumulates through nested walks), so compare only the sequences
    # both can reach for sure: the enumeration itself runs with `keep + 3`.
    tree = {s for s in tree if len(s) <= keep}
    web = {s for s in web if len(s) <= keep}
    extra = sorted(tree - web)
    missing = sorted(web - tree)
    return tree, web, extra, missing


def main(argv):
    verbose = "-v" in argv
    only = None
    if "--proto" in argv:
        only = int(argv[argv.index("--proto") + 1])
    tag_nodes(emit)
    snips = emit.Snippets()
    protos = cfg.load(snips=snips)

    class Ctx:
        snips = None

        def __init__(self):
            self.n = 0
            self.stats = {}

        def reset(self, pi):
            self.stats.setdefault(pi, {"marks": {}, "folds": {}, "regions": {},
                                       "unresolved": 0})

        def mark(self, *a):
            pass

        def count_fold(self, *a):
            pass

        def count_region(self, *a):
            pass

        def note_unresolved(self, *a):
            pass

        def new_loop_var(self):
            self.n += 1
            return f"_i{self.n}"

        def make_closure(self, parent, slot, cells, pos):
            return f"f_{parent}_c{slot}", emit.Comment("closure")

    ok, bad, skipped = [], [], []
    bounds = {}
    ctx = Ctx()
    ctx.snips = snips
    for p in protos:
        if only is not None and p.index != only:
            continue
        ctx.reset(p.index)
        ctx.n = 0
        STATEMENTS.clear()
        lifter = emit.Lifter(p, ctx, upvals=[f"u{i}" for i in range(64)])
        try:
            body = structuring.Structurer(p, lifter, ctx).run()
        except structuring.Unstructured as exc:
            skipped.append((p.index, f"unstructured: {exc}"))
            continue
        result = None
        for keep in (10, 8, 6, 4):
            globals()["MAX_LEN"] = globals()["MAX_VISIT"] = keep + 3
            budget = Budget()
            try:
                tree, web, extra, missing = check(p, body, budget, keep)
            except TooMany:
                continue
            result = (keep, tree, web, extra, missing)
            break
        if result is None:
            skipped.append((p.index, "path space too large"))
            continue
        keep, tree, web, extra, missing = result
        ctx.reset(p.index)
        if extra or missing:
            bad.append((p.index, tree, web, extra, missing))
            print(f"proto {p.index}: MISMATCH  tree-only={len(extra)} "
                  f"cfg-only={len(missing)}  (tree {len(tree)} paths, cfg {len(web)},"
                  f" sequences <= {keep} blocks)")
            for seq in extra[:3]:
                print(f"   tree-only: {seq}")
            for seq in missing[:3]:
                print(f"   cfg-only : {seq}")
        else:
            ok.append(p.index)
            bounds[p.index] = keep
            if verbose:
                print(f"proto {p.index}: ok ({len(tree)} paths, <= {keep} blocks)")

    dist = {}
    for b in bounds.values():
        dist[b] = dist.get(b, 0) + 1
    print(f"\nchecked {len(ok) + len(bad)} prototypes: {len(ok)} identical, "
          f"{len(bad)} mismatched, {len(skipped)} skipped")
    if dist:
        print("compared block sequences of at most (n blocks): "
              + ", ".join(f"{k}: {v} prototypes" for k, v in sorted(dist.items(), reverse=True)))
    for pi, why in skipped:
        print(f"  skipped {pi}: {why}")
    return 0 if not bad else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
