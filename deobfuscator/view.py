"""Readable line-oriented view of the sample for analysis.

Emits out/recon/view.txt where each line is 200 source characters prefixed with
its absolute character offset in the sample, and exotic identifier characters
are mapped to a..o. Offsets stay exact; the blob region is elided to a marker so
the code around it stays navigable.

usage: python deobfuscator/inspect.py
"""
import os

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRC = os.path.join(ROOT, "samples", "sample.lua")
OUTDIR = os.path.join(ROOT, "out", "recon")

ALPHABET = [
    0x00A0, 0x2000, 0x2001, 0x2002, 0x2003, 0x2004, 0x2005, 0x2006, 0x2007,
    0x2008, 0x2009, 0x200A, 0x200B, 0x202F, 0x205F,
]
MAP = {chr(cp): "abcdefghijklmno"[i] for i, cp in enumerate(ALPHABET)}

# Blob spans (exotic-char payload string literals) get collapsed.
ELIDE = [(2415, 69581)]  # inside the "..:::MoonSec::.." literal


def main():
    with open(SRC, encoding="utf-8") as fh:
        text = fh.read()
    view = "".join(MAP.get(ch, ch) for ch in text)

    lines = []
    pos = 0
    n = len(view)
    while pos < n:
        skip = None
        for a, b in ELIDE:
            if pos <= a < pos + 200:
                skip = (a, b)
                break
        if skip:
            head = view[pos:skip[0]]
            lines.append(f"@{pos:06d} {head}<<<BLOB {skip[0]}..{skip[1]} elided, {skip[1]-skip[0]} chars>>>")
            pos = skip[1]
            continue
        lines.append(f"@{pos:06d} {view[pos:pos+200]}")
        pos += 200

    with open(os.path.join(OUTDIR, "view.txt"), "w", encoding="utf-8", newline="\n") as fh:
        fh.write("\n".join(lines) + "\n")
    print(f"lines={len(lines)} chars={n}")


if __name__ == "__main__":
    main()
