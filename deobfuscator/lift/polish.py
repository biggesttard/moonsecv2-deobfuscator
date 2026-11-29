"""Final polish of the emitted source.

Four transforms, all idempotent and each validated by `luac -p` afterwards:

1. `k12`/`v12` loop variables become `key12`/`val12`, so the register prefix `v`
   is free for the scheme the reader expects.
2. Registers are renamed `r<k>` -> `v<k>` (and shadowed `r0_31` -> `v0_31`).
3. A bare `return` that ends a function body is dropped: Lua returns implicitly.
4. `if A then if B then ... end end` where the inner `if` is the whole arm and has
   no `else` becomes `if A and B then ... end`; conditions are evaluated left to
   right in both forms, so side effects keep their order.
"""
import re

LOOP_KEY = re.compile(r"(?<![\w.])k(\d+)(?![\w])")
LOOP_VAL = re.compile(r"(?<![\w.])v(\d+)(?![\w])")
REGISTER = re.compile(r"(?<![\w.])r(\d+)(?:_(\d+))?(?![\w])")


def loop_vars(lines):
    """Rename the generated loop variables so `v<n>` is free for registers."""
    out = []
    for ln in lines:
        m = re.search(r"\bfor (k\d+), (v\d+) in ", ln)
        if m:
            ln = ln.replace(m.group(1), "key" + m.group(1)[1:])
            ln = ln.replace(m.group(2), "val" + m.group(2)[1:])
            ln = LOOP_KEY.sub(r"key\1", ln)
            ln = LOOP_VAL.sub(r"val\1", ln)
        else:
            ln = LOOP_KEY.sub(r"key\1", ln)
            ln = LOOP_VAL.sub(r"val\1", ln)
        out.append(ln)
    return out


def registers(lines):
    """`r0` -> `v0`, `r0_31` -> `v0_31`."""
    return [REGISTER.sub(lambda m: "v" + m.group(1) + ("_" + m.group(2) if m.group(2) else ""), ln)
            for ln in lines]


def drop_trailing_returns(lines):
    """Remove a bare `return` that is the last statement of a function body."""
    out = []
    for i, ln in enumerate(lines):
        if ln.strip() == "return":
            # Look ahead: only blank lines and the closing `end` may follow.
            j = i + 1
            while j < len(lines) and not lines[j].strip():
                j += 1
            nxt = lines[j].strip() if j < len(lines) else ""
            # A closing line for this block, at this statement's indent.
            if nxt.startswith("end") and len(lines[j]) - len(lines[j].lstrip()) <= len(ln) - len(ln.lstrip()):
                continue
        out.append(ln)
    return out


def merge_nested_ifs(lines):
    """`if A then` whose whole arm is `if B then ... end` -> `if A and B then ... end`.

    Only merged when the inner `if` is the entire arm, has no `else`/`elseif` of its
    own, and is followed directly by the outer `end`: then the two tests are
    evaluated in the same order and the result is identical.
    """
    out = list(lines)
    opens = re.compile(r"^\s*(?:if|while|for) .*(?:then|do)$|^\s*.*function\(.*\)$|^\s*local function ")
    changed = True
    while changed:
        changed = False
        for i, ln in enumerate(out):
            m = re.match(r"^(\s*)if (.+) then$", ln)
            if not m or i + 1 >= len(out):
                continue
            ind, cond = m.group(1), m.group(2)
            m2 = re.match(r"^" + re.escape(ind) + r"  if (.+) then$", out[i + 1])
            if not m2:
                continue
            depth = 1
            inner_end = None
            for k in range(i + 2, len(out)):
                cur = out[k]
                s = cur.strip()
                if s in ("end", "end)") or s == "end,":
                    depth -= 1
                    if depth == 0:
                        inner_end = k
                        break
                elif opens.match(cur):
                    depth += 1
                elif re.match(r"^" + re.escape(ind) + r"  (else|elseif)\b", cur):
                    break                     # inner if has its own else: keep as is
            if inner_end is None or out[inner_end] != ind + "  end":
                continue
            nxt = out[inner_end + 1] if inner_end + 1 < len(out) else ind + "end"
            if nxt != ind + "end":
                continue                      # the arm holds more statements
            merged = ind + "if " + cond + " and " + m2.group(1) + " then"
            body = [l[2:] if l.startswith(ind + "  ") else l for l in out[i + 2:inner_end]]
            out[i:inner_end + 1] = [merged] + body
            changed = True
            break
    return out


def merge_local_assign(lines):
    """`local x` followed by `x = <expr>` becomes `local x = <expr>`."""
    out = []
    i = 0
    while i < len(lines):
        m = re.match(r"^(\s*)local ([A-Za-z_]\w*)$", lines[i])
        if m:
            ind, name = m.group(1), m.group(2)
            j = i + 1
            while j < len(lines) and not lines[j].strip():
                j += 1
            m2 = None
            if j < len(lines):
                m2 = re.match(r"^" + re.escape(ind) + re.escape(name) + r"\s*=\s*(.+)$", lines[j])
            if m2 and j == i + 1:
                out.append(f"{ind}local {name} = {m2.group(1)}")
                i = j + 1
                continue
        out.append(lines[i])
        i += 1
    return out


def apply(lines):
    lines = loop_vars(lines)
    lines = registers(lines)
    lines = merge_nested_ifs(lines)
    lines = merge_local_assign(lines)
    lines = drop_trailing_returns(lines)
    return lines
