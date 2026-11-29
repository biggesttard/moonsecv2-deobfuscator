"""Scratch probe: print the flattened dispatcher's block tree (read-only).

Not part of the verification pipeline; kept because it answers the one question
build_clean_vm.py must get right: how the original arms advance the pc.
"""
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
import dispatch  # noqa: E402
import luatok  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(HERE))
SRC = os.path.join(ROOT, "work", "sample_lua51.lua")


def main():
    text = open(SRC, encoding="utf-8").read()
    toks = luatok.significant(luatok.tokenize(text))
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
    sub = toks[start:]
    blocks = dispatch.build_blocks(sub)
    root = blocks[0]
    end_char = sub[root.close_idx].start
    print("root span tokens", root.open_idx, root.close_idx, "char", sub[root.open_idx].start, end_char)
    print("--- text just before the dispatch loop closes ---")
    print(repr(text[end_char - 600:end_char + 400]))
    print()
    print("--- statements in root body before first child block ---")
    print(repr(text[sub[root.open_idx].start:sub[root.children[0].open_idx - 2].start]))

    def dump(b, depth=0, limit=None):
        guard = " ".join(t.text for t in b.cond) if b.cond else ""
        body = text[sub[b.open_idx].start:sub[b.children[0].open_idx - 2].start] if b.children else \
            text[sub[b.open_idx].start:sub[b.close_idx].start]
        body = " ".join(body.split())
        print("  " * depth + f"{b.kind} [{guard}] kind={'leaf' if not b.children else 'level'} "
              f"nchild={len(b.children)} body={body[:160]!r}")
        for c in b.children:
            dump(c, depth + 1)

    for c in root.children:
        dump(c)
    print()
    print("total blocks", len(blocks))


if __name__ == "__main__":
    main()
