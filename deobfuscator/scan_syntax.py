"""Scan the sample for constructs that stock Lua 5.1 cannot parse.

The sample is Luau source (compound assignment `a-= a` is used 242 times inside
the flattened dispatcher). Knowing the complete set of such constructs decides
whether a shim is enough or a real Luau runtime is required.
"""
import os
import re

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRC = os.path.join(ROOT, "samples", "sample.lua")

PATTERNS = {
    "floor_div //": r"//",
    "continue": r"\bcontinue\b",
    "backtick string": "`",
    "type annotation ::": r"::",
    "arrow ->": r"->",
    "type kw": r"\btype\b",
    "export kw": r"\bexport\b",
    "concat-assign ..=": r"\.\.=",
    "compound += -= *= /= %= ^=": r"(?<![-+*/%^.=<>])[-+*/%^]=(?!=)",
    "goto/label": r"\bgoto\b",
}


def main():
    with open(SRC, encoding="utf-8") as fh:
        text = fh.read()
    for name, pat in PATTERNS.items():
        hits = [m.start() for m in re.finditer(pat, text)]
        sample = ""
        if hits:
            sample = repr(text[max(0, hits[0] - 30):hits[0] + 30])
        print(f"{name:32s} {len(hits):5d}  {sample}")


if __name__ == "__main__":
    main()
