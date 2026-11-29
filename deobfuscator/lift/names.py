"""Register naming for the lifted output.

Registers keep their VM identity (`r<k>`) unless a name can be derived mechanically
from what the register is *first* assigned in that function. Nothing about the
author's intent is guessed: a register first assigned `math.abs` becomes `abs`, one
first assigned `settings.AuraFarm` becomes `AuraFarm`, a register holding a string
literal becomes `str`. Collisions get a numeric suffix; Lua keywords, the bare
globals the emitter produces and interpreter-internal names are never reused.

Registers captured as upvalues by a nested function are **not** renamed: the nested
function refers to them by their VM name (`r<k>`), so renaming one side only would
silently turn the reference into a global lookup.
"""
import re

# Parameters are renamed from the field they are stored into (or arg/argN).
RENAME_PARAMS = True

LUA_KEYS = {
    "and", "break", "do", "else", "elseif", "end", "false", "for", "function",
    "if", "in", "local", "nil", "not", "or", "repeat", "return", "then", "true",
    "until", "while", "_ENV", "_G",
}

# Interpreter-internal names; a derived name must never collide with them.
RESERVED = {"l", "e", "n", "d", "C", "S", "A", "L", "N", "V", "y", "j", "m", "p"}

REG_RE = re.compile(r"\br\d+(?:_\d+)?\b")
ASSIGN_RE = re.compile(r"^(\s*)(r\d+(?:_\d+)?)\s*=\s*(.+)$")
FUNC_OPEN_RE = re.compile(r"^(\s*)local function ([A-Za-z_]\w*)\(")
FUNC_END_RE = re.compile(r"^(\s*)end$")


def base_name(expr):
    """Name for a register from the expression it is first assigned."""
    expr = expr.strip()
    m = re.fullmatch(r"[A-Za-z_]\w*(?:\.[A-Za-z_]\w*)+", expr)
    if m:
        return expr.rsplit(".", 1)[1]
    m = re.fullmatch(r"[A-Za-z_]\w*\[['\"]([A-Za-z_]\w*)['\"]\]", expr)
    if m:
        return m.group(1)
    if re.fullmatch(r"[A-Za-z_]\w*", expr):
        return expr
    if re.fullmatch(r"(['\"]).*\1", expr, re.S):
        return "str"
    if re.fullmatch(r"-?\d+(?:\.\d+)?(?:[eE][-+]?\d+)?", expr):
        return "num"
    if expr in ("true", "false"):
        return "flag"
    if expr == "{}":
        return "tbl"
    if expr.endswith(")") and "(" in expr:
        callee = expr.split("(", 1)[0].strip()
        if re.fullmatch(r"[A-Za-z_]\w*", callee):
            return callee
        return None
    if expr.endswith("]") and "[" in expr:
        return "item"
    return None


def function_blocks(lines):
    """Split rendered text into (start, end, depth) blocks for `local function` bodies."""
    blocks = []
    stack = []
    for i, ln in enumerate(lines):
        m = FUNC_OPEN_RE.match(ln)
        if m:
            stack.append((m.group(1), i))
            continue
        m = FUNC_END_RE.match(ln)
        if m and stack and stack[-1][0] == m.group(1):
            indent, start = stack.pop()
            blocks.append((start, i, len(indent)))
    return blocks


PARAM_STORE_RE = re.compile(r"^\s*([A-Za-z_]\w*(?:\.[A-Za-z_]\w*|\[[^\]]+\])*)\s*=\s*(r\d+(?:_\d+)?)\s*$")


def param_names(body, params, taken):
    """Names for a function's parameters.

    A parameter that the body stores into one field (`settings.Flag = r0`) is
    named after that field; anything else becomes `arg`, `arg2`, ... - positional
    and honest. Returns a dict mapping the old name to the new one.
    """
    used = set(taken)
    mapping = {}
    field_hint = {}
    for ln in body[:8]:
        m = PARAM_STORE_RE.match(ln)
        if not m:
            continue
        target, reg = m.group(1), m.group(2)
        if reg in params and "." in target:
            field_hint.setdefault(reg, target.rsplit(".", 1)[1])
    n = 0
    for reg in params:
        n += 1
        base = field_hint.get(reg)
        if base and base not in LUA_KEYS and base not in RESERVED and base.isidentifier():
            name = base
        else:
            name = "arg" if len(params) == 1 else f"arg{n}"
        while name in used or name in mapping.values():
            name = f"{name}_{n}"
        mapping[reg] = name
        used.add(name)
    return mapping


def rename_function(lines, start, end, forbidden=()):
    """Rename the registers of the function body `lines[start:end]`.

    Returns the number of registers renamed. Statements of nested functions are
    left alone: each nested function is renamed by its own call.
    """
    body = lines[start:end + 1]
    # Blocks strictly inside this one (the block starting at 0 is this function).
    nested_ranges = [(s, e) for s, e, _ in function_blocks(body)
                     if not (s == 0 and e == len(body) - 1)]

    def inside_nested(i):
        return any(s <= i <= e for s, e in nested_ranges)

    # Names already visible in this body. Field accesses (`t.abs`) do not occupy a
    # name, so they are excluded from the taken set.
    taken = set()
    for i, ln in enumerate(body):
        if inside_nested(i):
            continue
        taken.update(re.findall(r"(?<![.\w])[A-Za-z_]\w*", ln))

    mapping = {}
    used = set(taken)
    # Parameters are positional values, not registers: name them from the field
    # they are stored into, or `arg`/`argN`.
    sig = re.search(r"\(([^)]*)\)", body[0]) if RENAME_PARAMS else None
    if sig:
        params = [p.strip() for p in sig.group(1).split(",") if p.strip()]
        if params:
            # A nested function may capture a parameter by name; renaming it in the
            # parent alone would turn that capture into a global lookup.
            nested_text = "\n".join("\n".join(body[s:e + 1]) for s, e in nested_ranges)
            nested_idents = set(re.findall(r"(?<![.\w])[A-Za-z_]\w*", nested_text))
            declared_p = {p for p in params if p not in nested_idents}
            if declared_p:
                pmap = param_names(body, declared_p, taken | set(mapping.values()))
                mapping.update(pmap)
                used.update(pmap.values())
    # Only registers this function *declares* may be renamed. A name that comes
    # from the enclosing function is an upvalue: renaming it here would create a
    # new global and silently drop the capture.
    declared = set()
    for i, ln in enumerate(body):
        if inside_nested(i):
            continue
        m = re.match(r"^\s*local\s+([\w, ]+?)\s*$", ln)
        if m:
            declared.update(x.strip() for x in m.group(1).split(","))
        m = re.match(r"^\s*local\s+([\w, ]+?)\s*=", ln)
        if m:
            declared.update(x.strip() for x in m.group(1).split(","))
    # Only a register assigned exactly once carries a single meaning; reusing a
    # name derived from one of several assignments would misdescribe the others.
    counts = {}
    for i, ln in enumerate(body):
        if inside_nested(i):
            continue
        m = ASSIGN_RE.match(ln)
        if m:
            counts[m.group(2)] = counts.get(m.group(2), 0) + 1
    for i, ln in enumerate(body):
        if inside_nested(i):
            continue
        m = ASSIGN_RE.match(ln)
        if not m:
            continue
        reg = m.group(2)
        if reg in mapping or reg in forbidden or counts.get(reg, 0) != 1:
            continue
        if reg not in declared:
            continue
        base = base_name(m.group(3))
        if not base or base in LUA_KEYS or base in RESERVED or not base.isidentifier():
            continue
        name = base
        n = 2
        while name in used:
            name = f"{base}_{n}"
            n += 1
        mapping[reg] = name
        used.add(name)

    if not mapping:
        return 0

    for i in range(len(body)):
        if inside_nested(i):
            continue
        body[i] = REG_RE.sub(lambda m: mapping.get(m.group(0), m.group(0)), body[i])
    lines[start:end + 1] = body
    return len(mapping)


def rename_all(lines, forbidden_by_func=None):
    """Rename every `local function` body, innermost first.

    `forbidden_by_func` maps a function name to the register names it must keep
    (registers captured as upvalues by nested functions).
    """
    total = 0
    order = sorted(function_blocks(lines), key=lambda b: -b[2])
    for start, end, _ in order:
        name = FUNC_OPEN_RE.match(lines[start])
        fname = name.group(2) if name else None
        forbidden = (forbidden_by_func or {}).get(fname, ())
        total += rename_function(lines, start, end, forbidden)
    return total
