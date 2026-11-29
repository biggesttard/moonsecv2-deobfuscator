"""Independent Python reimplementation of the MoonSec V2 payload decoder.

Derivation sources (nothing here runs the Lua loader):

  * the prelude's own arithmetic constants (samples/sample.lua bytes 84..2414),
  * the alphabet transform J() at char offsets ~2000..2414 plus its argument
    literal (sample bytes 2760..172539),
  * the primitive closures `local e={...}` at char offsets 69581..70781,
  * the prototype reader `local function Q()` at char offsets ~70781..72181.

The transform chain is:

  payload literal (UTF-8 bytes)
    -> alphabet codes: 16 distinct 3-byte codes -> digits 0..15
    -> digit pairs -> one byte each  (base-16, high digit first)
    -> byte stream ("J"), 28286 bytes
    -> 4 primitives (1/2/4-byte ints, bit extractor, IEEE-754 double, strings)
       all obfuscated by one rolling key `l` (mod 256 after each read)
    -> prototype records (Q)

Everything operates on BYTES: Lua 5.1 strings are byte arrays, so `#n` and
`n:sub(i,j)` are byte based.  This matters: the 15 exotic code points are
3 bytes each in UTF-8 and each alphabet code is one 3-byte window.

Output: out/unpacked/protos_independent.bin, same tagged format as
deobfuscator/lua/serialize.lua:  {root=<proto tree>, extra={}}.
"""
import hashlib
import math
import os
import struct
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
MARKER = b"..:::MoonSec::.."
SAMPLE = os.path.join(ROOT, "samples", "sample.lua")
OUT = os.path.join(ROOT, "out", "unpacked", "protos_independent.bin")
LUA = r"C:\Program Files (x86)\Lua\5.1\lua.exe"

# ---------------------------------------------------------------- constants
# Each entry: name -> (source text of the definition, value).
# Values are evaluated below from the source text with Lua division/modulo
# semantics; the integer assertion documents that nothing was rounded.
CONST_SRC = [
    ("g", "(72-0x44)/(((0x3180/96)+-0x66)/0xf)"),
    ("k", "(0x1a-(68-(-0x59+(368-0xeb))))-(100-0x63)"),
    ("j", "((-0x69+(318-0xaa))-42)+(-94+0x60)"),
    ("o", "(0x2d+-43)-(84+(-102+(-123+0x8e)))"),
    ("w", "(70-(0xe3-((808-0x1bd)-203)))"),
    ("D", "(111+(-0x89-((-0xc49/185)+-12)))"),
    ("M", "(41-(((3168256/0xee)/128)-66))"),
    ("b", "((1245/(0x3148/(0x3148/83)))/5)"),
    ("c", "(417/((0x85f5/(0x1ac-267))+-74))"),
    ("f", "((-0x26+((-2111088/0xce)/122))+125)"),
    ("h", "(150/((35889-(35944-0x463c))/239))"),
    ("U", "(((0x465ba6/(-0x40+(344+-0x53)))/249)-92)"),
    ("O", "(54/(-86+(0x54c0/(467-0x113))))"),
    ("x", "(-0x41+(((-1566/0x57)+-44)+0x81))"),
    ("i", "(0x4f-(3234/((-100+0x2a10)/0xfe)))"),
    ("_", "((((0x23af80/151)/0x79)-91)-0x23)"),
    ("P", "(280/(0x28be/((-0x2c+226)+-33)))"),
    ("u", "(((-0x53de/((-23+0xac3d)/0xc3))-0x1)+0x64)"),
    ("B", "(77-(167+(-0x58-(0x6a+-100))))"),
    ("s", "(184/((282+((-32452/0xf4)+0x14))-0x7b))"),
    ("t", "((((-0xd7bf+27567)/208)+0x35)+84)"),
    ("v", "((992+((-0x163a+2830)/0x37))/235)"),
    ("y", "(0x45+-67)-(86-(0x4980/(0x1da-250)))"),
    ("m", "(((363-0xcf)+-101)-53)-(216/0x6c)"),
    ("L", "(1004/0xfb)*((63+(-0x999/91))+-0x20)"),
    ("n", "(-0x70+114)*((0x77b6/(0x9362/245))+-0x47)"),
    ("p", "(40960/0x28)*(((0x16cd+-95)/0x57)/0x21)"),
    ("W", "(0xad-(0xd8+(-0x38+(-0x8d6/58))))"),
    ("S", "(((-0x60+336)+-112)/0x40)*(0x53-81)"),
    ("r", "(0x227-(0x2ab-(850-0x1ce)))"),
]


def lua_eval(src):
    """Evaluate a prelude constant expression with Lua 5.1 number semantics.

    All the prelude expressions are integer arithmetic with exact divisions, so
    Python's `/` and `%` (floor semantics, as in Lua) agree with the loader.
    """
    expr = src.replace("^", "**")
    value = eval(expr, {"__builtins__": {}}, {})  # noqa: S307 - literal arithmetic
    if isinstance(value, float):
        if not value.is_integer():
            raise ValueError(f"{src} = {value} is not integral")
        value = int(value)
    return value


CONST = {name: lua_eval(src) for name, src in CONST_SRC}

# Names used by the decoder, resolved from the prelude (see decoder_notes.md):
#   J (1st)  = table.insert      C = table.concat        K = config[1328] (concat)
#   A        = string.byte       Y = string.char         Q (1st) = string.sub
#   H        = math.ldexp        N = unpack
# The prelude aliases instruction fields through these numbers: the operand
# slots are 3 and 4, the constant-remapped slot is 2.
# (x=h=i=_=2, w=D=M=b=c=f=3, P=u=B=s=t=v=4)
FIELD_CONST = CONST["x"]   # 2 : first operand slot remapped through constants
FIELD_OP1 = CONST["w"]     # 3
FIELD_OP2 = CONST["P"]     # 4

G = CONST["g"]     # 2
K_ = CONST["k"]    # 1
J_ = CONST["j"]    # 3  (byte count - 1 of the 4-byte reader)
O_ = CONST["o"]    # 1  (stream starts at index 1)
C_ = 13            # local C = ((-0x34+338)/22) inside the primitives scope
L_ = CONST["L"]    # 16 (digit base, also alphabet size)
S_ = CONST["S"]    # 4  (stride of the 4-byte reader)
W_ = CONST["W"]    # 52 == 13*4, mantissa scale shift
N_ = CONST["n"]    # 256
R_ = CONST["r"]    # 256
P_ = CONST["p"]    # 2048
Y_ = CONST["y"]    # 0
M_ = CONST["m"]    # 0
Q_U = 183 - 121    # Q's own `local U=(0xb7+-121)` = 62 (shadows the prelude U=2)


# ------------------------------------------------------- layer 1: alphabet
def extract_literal(raw):
    """Return the payload literal's bytes (between the quotes)."""
    if raw.count(MARKER) != 1:
        raise ValueError("marker is not unique")
    start = raw.find(MARKER)
    if raw[start - 1:start] != b'"':
        raise ValueError("marker is not the start of a string literal")
    end = raw.find(b'"', start + len(MARKER))
    if end < 0:
        raise ValueError("unterminated literal")
    return raw[start:end]


def alphabet_decode(lit):
    """Bytes -> digit codes -> output byte stream.

    J(n) builds a table of the 16 distinct 3-byte windows starting after the
    16-byte marker and assigns them the digits 0..15 in order, then reads the
    remaining stream two windows at a time and emits digit0*16+digit1.
    """
    if not lit.startswith(MARKER):
        raise ValueError("bad marker")
    pos = len(MARKER)               # e = l+k = 16+1 in 1-based terms
    table = {}
    for digit in range(L_):
        code = lit[pos:pos + J_]
        if len(code) != J_:
            raise ValueError("truncated code table")
        table[code] = digit
        pos += J_
    if len(table) != L_:
        raise ValueError(f"code table has {len(table)} distinct codes, expected {L_}")
    body = lit[pos:]
    if len(body) % (2 * J_):
        raise ValueError(f"body of {len(body)} bytes does not tile into window pairs")
    out = bytearray()
    for i in range(0, len(body), 2 * J_):
        hi = table[body[i:i + J_]]
        lo = table[body[i + J_:i + 2 * J_]]
        out.append(hi * L_ + lo)
    return bytes(out), table, pos


# ------------------------------------------------------- layer 2: primitives
class Reader:
    """The six closures of `local e={...}`, on a 1-based Lua byte string."""

    def __init__(self, stream):
        self.s = stream
        self.d = O_          # local d=o
        self.l = 110         # local l=110

    def _at(self, pos):
        if pos < 1 or pos > len(self.s):
            raise EOFError(f"read past end of stream at byte {pos} of {len(self.s)}")
        return self.s[pos - 1]

    def u8(self):
        """e[2]: `local e=A(J,d,d); d=d+k; l=(l+C)%r; return (e+l-C+p)%n`."""
        v = self._at(self.d)
        self.d += K_
        self.l = (self.l + C_) % R_
        return (v + self.l - C_ + P_) % N_

    def u16(self):
        """e[3]: two bytes, little endian, key-rotated by C=13 / C*g=26."""
        low = self._at(self.d)
        high = self._at(self.d + 1)
        self.l = (self.l + C_ * G) % R_
        self.d += G
        return ((high + self.l - C_ + N_ * (G * S_)) % N_) * R_ + \
               ((low + self.l - C_ * G + R_ * (G ** J_)) % N_)

    def u32(self):
        """e[1]: four bytes, little endian, key-rotated by 13,26,39,52."""
        b0 = self._at(self.d)            # least significant
        b1 = self._at(self.d + 1)
        b2 = self._at(self.d + 2)
        b3 = self._at(self.d + 3)        # most significant
        self.d += S_
        self.l = (self.l + C_ * S_) % R_
        return (((b3 + self.l - C_ + N_ * (S_ * G)) % N_) * ((G * P_) ** G)) + \
               (((b2 + self.l - C_ * G + N_ * (G ** J_)) % R_) * (N_ * R_)) + \
               (((b1 + self.l - C_ * J_ + P_) % R_) * N_) + \
               ((b0 + self.l - C_ * S_ + P_) % R_)

    @staticmethod
    def bits(x, first, last=None):
        """e[4]: 1-based inclusive bit field, or a single bit test."""
        if last is None:
            half = G ** (first - K_)
            return O_ if (x % (half + half)) >= half else M_
        span = G ** ((last - K_) - (first - O_) + K_)
        v = (x / (G ** (first - O_))) % span
        return int(v - v % O_)

    def double(self):
        """e[5]: two u32s -> IEEE-754 double, sign/exp/mantissa split by bits()."""
        low = self.u32()
        high = self.u32()
        mant = self.bits(high, 1, 20) * (G ** (L_ * G)) + low
        exp = self.bits(high, 21, 31)
        sign = (-O_) ** self.bits(high, 32)
        implicit = O_
        if exp == M_:
            if mant == Y_:
                return sign * 0.0
            implicit = M_
            exp = K_
        elif exp == (N_ * (G ** J_)) - K_:
            return sign * math.inf if mant == M_ else sign * math.nan
        return math.ldexp(sign * (implicit + mant / (G ** W_)),
                          exp - ((R_ * S_) - O_))

    def string(self):
        """e[6]: length-prefixed bytes, each byte rotated by the rolling key."""
        n = self.u32()
        if n == M_:
            return b""
        raw = self.s[self.d - 1:self.d - 1 + n]
        self.d += n
        out = bytearray()
        for ch in raw:
            out.append((ch + self.l) % R_)
            self.l = (self.l + C_) % N_
        return bytes(out)


# ------------------------------------------------------- layer 3: prototypes
def read_proto(r):
    """`local function Q()`: one prototype record."""
    instr = {}          # [1] instructions, 1-based
    children = {}       # [2] child prototypes, 0-based (a[e-k])
    consts = {}         # constant pool, 1-based
    node = {1: instr, 2: children, 3: None, 4: {}}

    # constant readers, keyed by the low byte's value % 50
    def k_bool():
        return not (0 == r.u8())            # `not(#{} == e[2]())`

    def k_double():
        return r.double()

    def k_string():
        return r.string()

    def k_altstring():
        s = r.string()
        key = K_                            # local d=1
        out = bytearray()
        for ch in s:
            key = (key + Q_U) % R_          # Q's own local U = 183-121 = 62
            out.append((ch + key) % N_)
        return bytes(out)

    kinds = {0: k_double, 1: k_bool, 2: k_altstring, 3: k_string}

    node[3] = r.u8()                        # i[3]=e[2]()
    for i in range(K_, r.u32() + K_):       # for e=k,#children do a[e-k]=Q()
        children[i - K_] = read_proto(r)

    for o in range(K_, r.u32() + K_):       # constants
        kind = r.u8()
        fn = kinds.get(kind % 50)
        if fn is not None:
            consts[o] = fn()

    for n in range(K_, r.u32() + K_):       # instructions
        mode = r.u8()
        if r.bits(mode, 1, 1) != Y_:        # bit 1 clear -> real instruction
            continue
        fmt = r.bits(mode, 2, 3)
        flags = r.bits(mode, 4, 6)
        fields = {1: r.u16(), 2: r.u16()}
        if fmt == 0:
            fields[FIELD_OP1] = r.u16()
            fields[FIELD_OP2] = r.u16()
        elif fmt == 1:
            fields[FIELD_OP1] = r.u32()
        elif fmt == 2:
            fields[FIELD_OP1] = r.u32() - (G ** L_)
        elif fmt == 3:
            fields[FIELD_OP1] = r.u32() - (G ** L_)
            fields[FIELD_OP2] = r.u16()
        else:
            raise ValueError(f"unexpected instruction format {fmt} in proto")
        for bit, slot in ((1, FIELD_CONST), (2, FIELD_OP1), (3, FIELD_OP2)):
            if r.bits(flags, bit, bit) == K_:
                if fields[slot] in consts:
                    fields[slot] = consts[fields[slot]]
                else:                      # l[x] is nil -> the key disappears
                    del fields[slot]
        instr[n] = fields
    return node


# ------------------------------------------------------- serialisation
def _u32(n):
    return struct.pack("<I", n)


def _num(v):
    if isinstance(v, bool):
        raise TypeError("bool is not a number")
    if isinstance(v, int):
        text = repr(v)
    elif v == v and not math.isinf(v) and float(v).is_integer() and abs(v) < 2 ** 53:
        text = repr(int(v))
    else:
        text = "%.17g" % v
    return b"n" + _u32(len(text)) + text.encode()


def encode(value, refs=None, state=None):
    """Same tags as deobfuscator/lua/serialize.lua."""
    if refs is None:
        refs, state = {}, [0]
    if value is None:
        return b"z"
    if isinstance(value, bool):
        return b"b\x01" if value else b"b\x00"
    if isinstance(value, (int, float)):
        return _num(value)
    if isinstance(value, bytes):
        return b"s" + _u32(len(value)) + value
    if isinstance(value, str):
        raw = value.encode()
        return b"s" + _u32(len(raw)) + raw
    if isinstance(value, dict):
        if id(value) in refs:
            return b"R" + _u32(refs[id(value)])
        refs[id(value)] = state[0]
        state[0] += 1
        parts = []
        for k, v in value.items():
            parts.append(encode(k, refs, state) + encode(v, refs, state))
        return b"T" + _u32(len(parts)) + b"".join(parts)
    if isinstance(value, (list, tuple)):
        return encode(dict(enumerate(value, 1)), refs, state)
    raise TypeError(f"cannot encode {type(value)}")


def verify_constants():
    """Evaluate the identical prelude expressions in Lua 5.1 and diff them.

    This only checks the arithmetic of the constant definitions; it does not
    run the loader or any decode logic.
    """
    lines = ["-- generated by deobfuscator/decode_blob.py --verify-constants",
             "local function p(n,v) io.write(n,' ',string.format('%.17g',v),'\\n') end"]
    for name, src in CONST_SRC:
        lines.append("p('%s',(%s))" % (name, src))
    os.makedirs(os.path.join(ROOT, "work"), exist_ok=True)
    with open(os.path.join(ROOT, "work", "const_check.lua"), "w", newline="\n") as fh:
        fh.write("\n".join(lines) + "\n")
    if not os.path.exists(LUA):
        print(f"lua not found at {LUA}; skipping verification")
        return None
    proc = subprocess.run([LUA, "work/const_check.lua"], cwd=ROOT,
                          capture_output=True, text=True)
    if proc.returncode != 0:
        print("lua failed:", proc.stderr.strip())
        return None
    lua_vals = {}
    for line in proc.stdout.split("\n"):
        if not line.strip():
            continue
        name, text = line.split(" ", 1)
        lua_vals[name] = float(text)
    bad = []
    print(f"{'name':<3} {'python':>8} {'lua 5.1':>8}  status")
    for name, _ in CONST_SRC:
        py, lu = CONST[name], lua_vals.get(name)
        ok = lu is not None and py == lu
        print(f"{name:<3} {py:>8} {lu!s:>8}  {'ok' if ok else 'MISMATCH'}")
        if not ok:
            bad.append(name)
    print(f"constants verified against Lua 5.1: {len(CONST_SRC) - len(bad)}/{len(CONST_SRC)}")
    return not bad


def main():
    if "--verify-constants" in sys.argv:
        return 0 if verify_constants() else 1
    with open(SAMPLE, "rb") as fh:
        raw = fh.read()
    lit = extract_literal(raw)
    stream, table, body_start = alphabet_decode(lit)
    print(f"literal: {len(lit)} bytes ({len(lit.decode('utf-8'))} chars)")
    print(f"alphabet: {len(table)} codes of {J_} bytes, body starts at byte {body_start}")
    print(f"byte stream: {len(stream)} bytes, sha256 {hashlib.sha256(stream).hexdigest()}")

    r = Reader(stream)
    root = read_proto(r)
    print(f"consumed {r.d - 1} of {len(stream)} stream bytes, final key l={r.l}")

    blob = encode({"root": root, "extra": {}})
    with open(OUT, "wb") as fh:
        fh.write(blob)
    nproto = 0
    ninstr = 0
    stack = [root]
    while stack:
        p = stack.pop()
        nproto += 1
        ninstr += len(p[1])
        stack.extend(p[2].values())
    print(f"prototypes: {nproto}  instructions: {ninstr}  wrote {OUT} ({len(blob)} bytes)")


if __name__ == "__main__":
    sys.exit(main())
