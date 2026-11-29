"""IR model and builder for the MoonSec V2 payload.

Layer summary (established by the preceding stages):

  * The payload instruction array of a prototype is *chunked*: an entry whose
    `label` dispatches to a fused handler, followed by `k-1` operand-carrying
    entries (their label field is 0 and carries no meaning).
  * A fused handler body is a concatenation of per-instruction snippets
    separated by `d=d+o;e=n[d];` (advance pc, fetch next instruction).
  * Therefore snippet k of a chunk describes the operation of chunk entry k,
    with its operands taken from that entry's fields.

`build_ir()` turns that into a flat op list per prototype plus a chunked-pc ->
IR-index map, so jump targets can be rewritten.

Operand roles used in the shape table:
  R  register number taken from a field
  K  constant value taken from a field
  T  chunked pc target taken from a field
  N  small integer taken from a field
"""
import json
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import binread  # noqa: E402  (deobfuscator/ on sys.path by callers)

SPLIT = re.compile(r"d=d\+o;e=n\[d\];")
DECL = re.compile(r"^(?:local\s+[A-Za-z_][A-Za-z0-9_]*(?:\s*,\s*[A-Za-z_][A-Za-z0-9_]*)*\s*;\s*)+")
BREAK_TAIL = re.compile(r"\s*;?\s*break\s*;?$")
FIELD_BRACKET = re.compile(r"\be\[\(([-+*/%^()\s\d.xXa-fA-F]+)\)\]")

# Interpreter-internal names and Lua keywords that must survive canonicalization.
RESERVED = set("elndokgmCSALNVypj") | {
    "local", "do", "then", "else", "elseif", "if", "not", "for", "in", "end",
    "return", "break", "while", "function", "and", "or", "nil", "true", "false",
    "repeat", "until",
}
TEMP_RE_CACHE = {}


def _arith(expr):
    """Evaluate an arithmetic field-index expression such as (0x3d-60)."""
    import dispatch

    try:
        node = dispatch.Expr(
            __import__("luatok").significant(__import__("luatok").tokenize(expr))
        ).parse()
        val = dispatch.evaluate(node)
        if isinstance(val, float) and val.is_integer():
            val = int(val)
        return val
    except Exception:
        return None


def canonical(norm):
    """Collapse snippet-specific temp names so equal operations share a shape."""
    def repl(m):
        name = m.group(0)
        if name in RESERVED or re.fullmatch(r"[FR]\d+", name):
            return name
        return "$T"
    return re.sub(r"\b[A-Za-z_][A-Za-z0-9_]*\b", repl, norm)


def normalize(frag, strip_decl=True):
    frag = FIELD_BRACKET.sub(lambda m: f"F{_arith(m.group(1))}", frag.strip())
    if strip_decl:
        frag = DECL.sub("", frag)
    frag = re.sub(r"\s+", " ", frag)
    frag = BREAK_TAIL.sub("", frag).strip()
    frag = re.sub(r"\be\[(\d+)\]", "F\\1", frag)
    frag = re.sub(r"\bl\[F(\d+)\]", "R\\1", frag)
    return frag.strip()


def fields_used(norm):
    return sorted({int(m) for m in re.findall(r"\b[FR](\d+)\b", norm)})


class Chunk:
    """One dispatched entry plus the operand entries its handler consumes."""

    __slots__ = ("start", "label", "entries", "vsnips", "extra")

    def __init__(self, start, label, entries, vsnips):
        self.start = start
        self.label = label
        self.entries = entries      # list of instruction records, index 0 = head
        self.vsnips = vsnips        # visible snippets (declaration-only ones dropped)
        self.extra = 0              # extra entries consumed by a variable-length op

    def __repr__(self):
        return f"Chunk({self.start},{self.label},n={len(self.entries)})"


def chunk_prototype(instrs, handler_snippets):
    """Split a prototype's instruction array into chunks.

    `handler_snippets` maps label -> list of raw snippet texts. A declaration-only
    snippet (`local a;`) is dropped: it is a prologue for later snippets, not an
    operation. CLOSURE consumes one extra entry per upvalue after the head.
    """
    idxs = sorted(instrs)
    chunks = []
    i = 0
    while i < len(idxs):
        head = instrs[idxs[i]]
        label = head.get(1)
        raws = handler_snippets[label]
        extra = 0
        if label == 145:                       # CLOSURE: 1 + upvalue-count entries
            extra = head.get(4) or 0
        total = len(raws) + extra
        entries = [instrs[idxs[i + k]] for k in range(total)]
        chunks.append(Chunk(idxs[i], label, entries, list(raws)))
        i += total
    return chunks


def is_decl_only(raw):
    stripped = DECL.sub("", raw.strip())
    return not stripped.strip(" ;")


def load_handlers(opcodes_json):
    rows = json.load(open(opcodes_json, encoding="utf-8"))
    return {r["value"]: SPLIT.split(r["body"]) for r in rows}
