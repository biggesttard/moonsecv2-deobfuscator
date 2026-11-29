"""Accidental-global check for the lifted output.

Every assignment inside a function must target a name that function declares (or a
parameter), a `_pc` of an unstructured machine, or one of the payload's real global
names. Anything else means a rename or a fold got out of sync with the declaration
- the classic symptom is a captured register that the parent no longer declares.
"""

import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
PATH = os.path.join(ROOT, "out", "deobfuscated", "lifted.lua")

FUNC_RE = re.compile(r"^(\s*)(?:local )?function ([A-Za-z_]\w*)\(")
END_RE = re.compile(r"^(\s*)end$")
ASSIGN_RE = re.compile(r"^(\s*)([A-Za-z_]\w*)\s*=(?!=)")

# Globals the payload itself writes (SETGLOBAL in the IR): assignments to these at
# the top level are expected, inside a function they are still suspicious.
PAYLOAD_GLOBALS = {"__secureeq", "FRLjmfMcurfb", "pCESKFYP"}


def function_blocks(lines):
    out = []
    stack = []
    for i, ln in enumerate(lines):
        m = FUNC_RE.match(ln)
        if m:
            stack.append((m.group(1), i, m.group(2)))
            continue
        m = END_RE.match(ln)
        if m and stack and stack[-1][0] == m.group(1):
            indent, start, name = stack.pop()
            out.append((start, i, name))
    return out


def declared_in(lines, start, end):
    """Names a function declares: parameters plus every `local` in its own scope."""
    names = set()
    m = re.match(r"^\s*(?:local )?function \w+\(([^)]*)\)", lines[start])
    if m:
        names.update(p.strip() for p in m.group(1).split(",") if p.strip())
    for ln in lines[start:end + 1]:
        m = re.match(r"^\s*local\s+([\w, ]+?)\s*(?:=|$)", ln)
        if m:
            names.update(x.strip() for x in m.group(1).split(",") if x.strip())
        m = re.match(r"^\s*local\s+function\s+([A-Za-z_]\w*)", ln)
        if m:
            names.add(m.group(1))
    return names


def main():
    if not os.path.exists(PATH):
        sys.exit(f"missing {PATH}")
    lines = open(PATH, encoding="ascii").read().split("\n")
    problems = []
    for start, end, name in function_blocks(lines):
        declared = declared_in(lines, start, end)
        for j in range(start, end + 1):
            m = ASSIGN_RE.match(lines[j])
            if not m:
                continue
            target = m.group(2)
            if target in declared or target.startswith("_pc"):
                continue
            problems.append((name, j + 1, target, lines[j].strip()[:90]))
    if not problems:
        print("no accidental globals")
        return 0
    print(f"{len(problems)} assignment(s) to names the enclosing function does not declare:")
    for name, ln, target, text in problems[:25]:
        print(f"  {name}:{ln}  {target}   {text}")
    return 1


if __name__ == "__main__":
    sys.exit(main())
