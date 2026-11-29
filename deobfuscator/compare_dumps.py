"""Structural diff of the two decoded prototype dumps.

  out/unpacked/protos.bin             decoded by the Lua loader (stage 1)
  out/unpacked/protos_independent.bin decoded by deobfuscator/decode_blob.py

Both files use the tagged format written by deobfuscator/lua/serialize.lua
(top-level table {root=<prototype tree>, extra=<anything>}) and are read back
with deobfuscator/binread.py.

The comparison target is the prototype tree (`root`).  `extra` is not part of
the payload: stage 1 stuffs its own diagnostics in there ({env=..., cfg=...}),
while the independent decoder writes an empty table, which the task allows.
That difference is reported separately and does not affect the verdict.

Usage: python deobfuscator/compare_dumps.py [-v|--verbose]
Exit status 0 only when the prototype trees are structurally identical.
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import binread  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
REF = os.path.join(ROOT, "out", "unpacked", "protos.bin")
IND = os.path.join(ROOT, "out", "unpacked", "protos_independent.bin")

VERBOSE = "-v" in sys.argv or "--verbose" in sys.argv
MAX_REPORT = 40


def typename(v):
    if v is None:
        return "nil"
    if isinstance(v, bool):
        return "boolean"
    if isinstance(v, (int, float)):
        return "number"
    if isinstance(v, (bytes, str)):
        return "string"
    if isinstance(v, dict):
        return "table"
    return type(v).__name__


def same(a, b, seen=None):
    """Structural equality; returns (equal, list of difference descriptions)."""
    if seen is None:
        seen = set()
    if typename(a) != typename(b):
        return False, [f"type {typename(a)} != {typename(b)}"]
    if not isinstance(a, dict):
        if isinstance(a, float) and isinstance(b, float) and a != a and b != b:
            return True, []                       # NaN == NaN for our purposes
        return (a == b), ([] if a == b else [f"{a!r} != {b!r}"])
    key = (id(a), id(b))
    if key in seen:
        return True, []
    seen.add(key)
    diffs = []
    ka, kb = set(a), set(b)
    for k in sorted(ka - kb, key=repr):
        diffs.append(f"key {k!r} only in reference")
    for k in sorted(kb - ka, key=repr):
        diffs.append(f"key {k!r} only in independent")
    for k in sorted(ka & kb, key=repr):
        ok, sub = same(a[k], b[k], seen)
        if not ok:
            diffs.extend(f"[{k!r}] {s}" for s in sub)
    return (not diffs), diffs


def flatten(proto):
    """(path, prototype) pre-order list; children are keyed 0..n-1."""
    out = []

    def walk(node, path):
        out.append((path, node))
        for k in sorted(node.get(2, {})):
            walk(node[2][k], f"{path}/{k}")

    walk(proto, "root")
    return out


def value_stats(proto):
    """Count constant-value types across one prototype."""
    counts = {"number": 0, "string": 0, "boolean": 0, "other": 0}
    for instr in proto.get(1, {}).values():
        for k, v in instr.items():
            if k == 1:
                continue
            counts[typename(v) if typename(v) in counts else "other"] += 1
    return counts


def main():
    ref = binread.load(REF)
    ind = binread.load(IND)
    print(f"reference   {os.path.relpath(REF, ROOT)}")
    print(f"independent {os.path.relpath(IND, ROOT)}")

    rp, ip = flatten(ref["root"]), flatten(ind["root"])
    print()
    print(f"prototypes : reference {len(rp):>5}   independent {len(ip):>5}")
    ri = sum(len(p.get(1, {})) for _, p in rp)
    ii = sum(len(p.get(1, {})) for _, p in ip)
    print(f"instructions: reference {ri:>4}   independent {ii:>4}")
    print(f"opcode labels: {len({v.get(1) for _, p in rp for v in p.get(1, {}).values()})}"
          " distinct")

    bad_paths = [(a[0], b[0]) for a, b in zip(rp, ip) if a[0] != b[0]]
    if bad_paths:
        print(f"  prototype tree shape mismatch: {bad_paths[:5]}")

    print()
    print(f"{'path':<16}{'instr':>6}{'ops':>6}  status")
    problems = []
    for (path, a), (_, b) in zip(rp, ip):
        ok, sub = same(a, b)
        if not ok:
            problems.append((path, sub))
        if VERBOSE or not ok:
            print(f"{path:<16}{len(a.get(1, {})):>6}"
                  f"{len({v.get(1) for v in a.get(1, {}).values()}):>6}  "
                  + ("ok" if ok else "DIFF  " + "; ".join(sub[:4])))

    total = 0
    for path, sub in problems:
        total += len(sub)
        print(f"\n{path}: {len(sub)} difference(s)")
        for s in sub[:MAX_REPORT]:
            print("   !", s)
        if len(sub) > MAX_REPORT:
            print(f"   ... {len(sub) - MAX_REPORT} more")

    # `extra` is harness output, not payload: report it but do not fail on it.
    ok_extra, extra_diffs = same(ref.get("extra"), ind.get("extra"))
    print()
    if ok_extra:
        print("extra: identical")
    else:
        print(f"extra: differs by design ({len(extra_diffs)} path(s)) - "
              "stage 1 records its own diagnostics there")
        for d in extra_diffs:
            print("   ~", d)

    root_ok = not problems and not bad_paths and len(rp) == len(ip)
    stats_ref = [value_stats(p) for _, p in rp]
    agg = {k: sum(s[k] for s in stats_ref) for k in stats_ref[0]}
    print()
    print(f"value fields per kind (reference): {agg}")
    print("root tree:", "IDENTICAL" if root_ok else "DIFFERENT")
    print("RESULT:", "MATCH" if root_ok else "MISMATCH")
    return 0 if root_ok else 1


if __name__ == "__main__":
    sys.exit(main())
