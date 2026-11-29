"""Inlining of single-use local functions, as a post-render text transform.

The lifter emits every prototype as `local function f_<id>(...)` and then uses it by
name. When a closure has exactly one use - typically passed as the callback of a UI
call - the definition can be inlined into that use, which is how the original
source most likely read:

    local function f_51(r0)              r19(r20, r21, r22, function(r0)
      r3.AuraFarm = r0            ->       r3.AuraFarm = r0
      r13()                                r13()
    end                                  end)
    r19(r20, r21, r22, f_51)

Conditions used here:
  * the name is referenced exactly once in the file, on a single line, so nothing
    is duplicated and no effect is reordered (creating a closure has no effect);
  * the function does not reference its own name (no recursion through the name);
  * the use site lies after the definition, so the lexical scope is unchanged;
  * all registers are declared in the outermost prologue, so a body that reads a
    register keeps reading the same variable after it moves.
"""
import re

FUNC_OPEN_RE = re.compile(r"^(\s*)local function ([A-Za-z_]\w*)(\(.*)$")
FUNC_END_RE = re.compile(r"^(\s*)end$")


def functions(lines):
    """(start, end, indent, name, signature) for every `local function` block."""
    out = []
    stack = []
    for i, ln in enumerate(lines):
        m = FUNC_OPEN_RE.match(ln)
        if m:
            stack.append((m.group(1), i, m.group(2), "function" + m.group(3)))
            continue
        m = FUNC_END_RE.match(ln)
        if m and stack and stack[-1][0] == m.group(1):
            indent, start, name, sig = stack.pop()
            out.append((start, i, indent, name, sig))
    return out


def _uses(lines, name, block):
    rx = re.compile(r"(?<![\w.])" + re.escape(name) + r"(?![\w])")
    hits = []
    start, end = block
    for i, ln in enumerate(lines):
        if start <= i <= end or ln.lstrip().startswith("--"):
            continue
        for m in rx.finditer(ln):
            hits.append((i, m.start(), m.end()))
    return hits


def inline_once(lines):
    """Inline the first inlinable closure. Returns (lines, was_inlined)."""
    for start, end, indent, name, sig in functions(lines):
        body = lines[start + 1:end]
        if re.search(r"(?<![\w.])" + re.escape(name) + r"(?![\w])", "\n".join(body)):
            continue                              # self-reference: keep the name
        hits = _uses(lines, name, (start, end))
        if len(hits) != 1:
            continue
        lui, cs, ce = hits[0]
        if lui < start:
            continue                              # forward reference: not our case
        use = lines[lui]
        prefix, suffix = use[:cs], use[ce:]
        base = len(use) - len(use.lstrip())
        depth = len(indent) + 2
        body_out = []
        for ln in body:
            if not ln.strip():
                body_out.append("")
                continue
            rel = max(0, (len(ln) - len(ln.lstrip())) - depth)
            body_out.append(" " * (base + 2 + rel) + ln.strip())
        replacement = [prefix + sig] + body_out + [" " * base + "end" + suffix]
        lines[lui:lui + 1] = replacement
        del lines[start:end + 1]
        return lines, True
    return lines, False


def inline_all(lines):
    """Inline every single-use closure; returns (lines, count)."""
    n = 0
    while True:
        lines, did = inline_once(lines)
        if not did:
            return lines, n
        n += 1
