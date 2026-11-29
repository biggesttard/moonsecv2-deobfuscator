"""Normalize the sample from Luau source to Lua 5.1 source.

The sample is Luau: it uses compound assignment (`a-= a`, `e*=-1`, `d+= k`), which
stock Lua 5.1 rejects. Every compound assignment in this file has a bare local
name as its target and a side-effect-free right-hand side prefix, so rewriting
`X op= Y` to `X = X op Y` is semantics-preserving here. The rewrite is done on
tokens, never on raw text, so strings and comments are untouched.

This is a compatibility shim for the loader, not a deobfuscation step: the shimmed
file must still produce exactly the same decoded payload.
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import luatok

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRC = os.path.join(ROOT, "samples", "sample.lua")
DST = os.path.join(ROOT, "work", "sample_lua51.lua")

COMPOUND = {"+=": "+", "-=": "-", "*=": "*", "/=": "/", "%=": "%", "^=": "^", "..=": ".."}


def shim(text):
    toks = luatok.tokenize(text)
    edits = []
    stats = {}
    for idx, tok in enumerate(toks):
        if tok.kind != "op" or tok.text not in COMPOUND:
            continue
        target = toks[idx - 1]
        if target.kind != "name":
            sys.exit(f"unsupported compound target at {tok.start}: {target.text!r} {tok.text}")
        op = COMPOUND[tok.text]
        edits.append((target.start, tok.end, f"{target.text} = {target.text} {op} "))
        stats[tok.text] = stats.get(tok.text, 0) + 1
    out = []
    pos = 0
    for start, end, repl in edits:
        out.append(text[pos:start])
        out.append(repl)
        pos = end
    out.append(text[pos:])
    return "".join(out), stats


def main():
    with open(SRC, encoding="utf-8") as fh:
        text = fh.read()
    result, stats = shim(text)
    os.makedirs(os.path.dirname(DST), exist_ok=True)
    with open(DST, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(result)
    print(f"rewritten compound assignments: {stats}  chars {len(text)} -> {len(result)}")
    print(f"wrote {os.path.relpath(DST, ROOT)}")


if __name__ == "__main__":
    main()
