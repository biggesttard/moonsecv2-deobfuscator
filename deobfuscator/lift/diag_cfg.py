"""Diagnostic: dump the block graph of one prototype (or of every prototype the
structurer refuses), so an unstructured region's reason can be read off the
actual edges instead of guessed.

    python deobfuscator/lift/diag_cfg.py 30 40     # these prototypes
    python deobfuscator/lift/diag_cfg.py --failed   # everything that is unstructured

Per block: id, op range, predecessors, successors, idom, ipdom, enclosing loop
header, and the block's ops (`op arg...`) with the last op's targets spelled out.
"""
from __future__ import annotations

import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import cfg      # noqa: E402
import emit     # noqa: E402
import structuring  # noqa: E402


def op_line(proto, pos):
    op = proto.order_op(pos)
    args = ", ".join(repr(a) for a in op["args"])
    extra = ""
    if op.get("skip"):
        extra += f" skip={op['skip']}"
    return f"{op['op']} {args}{extra}"


def dump(proto, reason=None):
    print("=" * 78)
    print(f"prototype {proto.index}  path={'/'.join(str(x) for x in proto.path)}  "
          f"ops={len(proto.ops)} reach={len(proto.order)} blocks={len(proto.blocks)}")
    if reason:
        print(f"  structurer refused: {reason}")
    print(f"  idom dir: {sorted(proto.idom.items())}")
    print(f"  ipdom dir (with virtual exit {proto.exit_block}): "
          f"{sorted(proto.ipdom.items())}")
    for hdr, loop in sorted(proto.loops_by_header.items()):
        print(f"  loop: header=B{hdr} nodes={sorted(loop['nodes'])} "
              f"latches={sorted(loop['latches'])} exits={sorted(loop['exits'])}")
    for blk in proto.blocks:
        succ = proto.blocks[blk.id].succ
        pred = proto.blocks[blk.id].pred
        last = proto.order_op(blk.last)
        tags = []
        if blk.id in proto.loops_by_header:
            tags.append("LOOP-HEADER")
        if last["op"] == "JMP":
            step = 1 + (last.get("skip") or 0)
            if blk.last + step < len(proto.order):
                tags.append("falls")
        print(f"  B{blk.id} ops[{blk.start},{blk.end}) pred={pred} succ={succ} "
              f"idom={proto.idom.get(blk.id)} ipdom={proto.ipdom.get(blk.id)} "
              f"loop={proto.loop_of.get(blk.id)} {' '.join(tags)}")
        for p in range(blk.start, blk.end):
            tgt = ""
            if p == blk.last and cfg.is_cond(last):
                b = proto.block_of[p]
                tgt = f"   -> taken B{proto.block_of[proto.succ[p][0]]}, " \
                      f"fall B{proto.block_of[proto.succ[p][1]]}"
            elif p == blk.last and last["op"] == "JMP":
                tgt = f"   -> B{proto.block_of[proto.succ[p][0]]}"
            print(f"       p{p}: {op_line(proto, p)}{tgt}")


def trace(proto):
    """Print the structurer's own region walk, so the failing step is visible."""
    lifter = _FakeLifter(proto)
    ctx = _FakeCtx(None, proto)
    ctx.snips = emit.Snippets()
    orig_region = structuring.Structurer.region
    depth = [0]

    def region(self, start, stops, lc, region_start):
        pad = "  " * depth[0]
        print(f"{pad}region(start=B{start}, stops={sorted(stops)}, "
              f"region_start=B{region_start})")
        depth[0] += 1
        try:
            res = orig_region(self, start, stops, lc, region_start)
        finally:
            depth[0] -= 1
        print(f"{pad}  -> leaves at {res}")
        return res

    structuring.Structurer.region = region
    try:
        structuring.Structurer(proto, lifter, ctx).run()
        print("structured")
    except structuring.Unstructured as exc:
        print(f"REFUSED: {exc}")
    except Exception as exc:                    # noqa: BLE001 - diagnostic only
        print(f"ERROR {type(exc).__name__}: {exc}")
    finally:
        structuring.Structurer.region = orig_region


def main(argv):
    snips = emit.Snippets()
    protos = cfg.load(snips=snips)
    by_index = {p.index: p for p in protos}
    if argv and argv[0] == "--trace":
        for a in argv[1:]:
            print("=" * 78)
            print(f"prototype {a}")
            trace(by_index[int(a)])
        return 0
    if argv and argv[0] == "--failed":
        reasons = {}
        for p in protos:
            lifter = _FakeLifter(p)
            try:
                structuring.Structurer(p, lifter, _FakeCtx(snips, p)).run()
            except structuring.Unstructured as exc:
                reasons[p.index] = str(exc)
            except Exception as exc:            # noqa: BLE001 - diagnostic only
                reasons[p.index] = f"{type(exc).__name__}: {exc}"
        print(f"unstructured: {sorted(reasons)}")
        for pi in sorted(reasons):
            dump(by_index[pi], reasons[pi])
        return 0
    for a in argv:
        pi = int(a)
        dump(by_index[pi])
    return 0


class _FakeLifter:
    """Enough of the Lifter surface for the structurer's bookkeeping."""

    def __init__(self, proto):
        self.p = proto

    def reg(self, r):
        return f"r{r}"

    def lift_block(self, bid, include_terminator=False):
        return []

    def lift_terminator(self, pos):
        return []


class _FakeCtx:
    def __init__(self, snips, proto):
        self.snips = snips
        self.proto = proto
        self.n = 0

    def new_loop_var(self):
        self.n += 1
        return f"_i{self.n}"

    def mark(self, *a):
        pass

    def count_region(self, *a):
        pass

    def count_fold(self, *a):
        pass

    def note_unresolved(self, *a):
        pass

    def make_closure(self, *a):
        raise RuntimeError("closure in diagnostic run")


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
