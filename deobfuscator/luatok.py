"""Minimal Lua/Luau tokenizer shared by the analysis passes.

Handles short strings with escapes, long-bracket strings/comments of any level,
line comments, decimal/hex numbers, and multi-character operators including the
Luau compound-assignment forms. Tokens keep their source span so callers can
rewrite text without disturbing anything else.
"""
import re

NAME_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
NUM_RE = re.compile(r"0[xX][0-9a-fA-F]+|\d+\.?\d*(?:[eE][-+]?\d+)?|\.\d+(?:[eE][-+]?\d+)?")
OPS3 = ("...", "..=")
OPS2 = ("..", "==", "~=", "<=", ">=", "+=", "-=", "*=", "/=", "%=", "^=")
OPS1 = "+-*/%^#=<>;:,(){}[]."


class Tok:
    __slots__ = ("kind", "text", "start", "end")

    def __init__(self, kind, text, start, end):
        self.kind = kind
        self.text = text
        self.start = start
        self.end = end

    def __repr__(self):
        return f"Tok({self.kind},{self.text!r},{self.start})"


def _long_bracket(text, i):
    """Return (level, content_start) if text[i:] opens a long bracket, else None."""
    if i >= len(text) or text[i] != "[":
        return None
    j = i + 1
    while j < len(text) and text[j] == "=":
        j += 1
    if j < len(text) and text[j] == "[":
        return (j - i - 1, j + 1)
    return None


def tokenize(text):
    toks = []
    i = 0
    n = len(text)
    while i < n:
        ch = text[i]
        if ch in " \t\r\n\v\f":
            i += 1
            continue
        if ch == "-" and text.startswith("--", i):
            lb = _long_bracket(text, i + 2)
            if lb:
                level, j = lb
                close = "]" + "=" * level + "]"
                k = text.find(close, j)
                k = n if k < 0 else k + len(close)
                toks.append(Tok("comment", text[i:k], i, k))
                i = k
            else:
                k = text.find("\n", i)
                k = n if k < 0 else k
                toks.append(Tok("comment", text[i:k], i, k))
                i = k
            continue
        if ch in "\"'":
            j = i + 1
            while j < n:
                c = text[j]
                if c == "\\":
                    j += 2
                    continue
                if c == ch:
                    j += 1
                    break
                j += 1
            toks.append(Tok("string", text[i:j], i, j))
            i = j
            continue
        lb = _long_bracket(text, i)
        if lb:
            level, j = lb
            close = "]" + "=" * level + "]"
            k = text.find(close, j)
            k = n if k < 0 else k + len(close)
            toks.append(Tok("string", text[i:k], i, k))
            i = k
            continue
        if ch.isdigit() or (ch == "." and i + 1 < n and text[i + 1].isdigit()):
            m = NUM_RE.match(text, i)
            toks.append(Tok("number", m.group(0), i, m.end()))
            i = m.end()
            continue
        m = NAME_RE.match(text, i)
        if m:
            toks.append(Tok("name", m.group(0), i, m.end()))
            i = m.end()
            continue
        for ops in (OPS3, OPS2):
            for op in ops:
                if text.startswith(op, i):
                    toks.append(Tok("op", op, i, i + len(op)))
                    i += len(op)
                    break
            else:
                continue
            break
        else:
            if ch in OPS1:
                toks.append(Tok("op", ch, i, i + 1))
                i += 1
            else:
                # Unknown byte (non-ASCII identifier material, etc.)
                toks.append(Tok("op", ch, i, i + 1))
                i += 1
    toks.append(Tok("eof", "", n, n))
    return toks


def significant(toks):
    return [t for t in toks if t.kind != "comment"]
