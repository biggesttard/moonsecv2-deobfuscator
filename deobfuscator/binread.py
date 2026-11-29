"""Reader for the tagged binary dumps produced by deobfuscator/lua/serialize.lua."""
import struct


class Bin:
    def __init__(self, path):
        with open(path, "rb") as fh:
            self.buf = fh.read()
        self.pos = 0
        # Ids are assigned in first-visit order by the writer, so the reader
        # increments the same counter for every table it materialises.
        self.refs = {}
        self.next_ref = 0

    def u32(self):
        (v,) = struct.unpack_from("<I", self.buf, self.pos)
        self.pos += 4
        return v

    def tagged(self):
        tag = self.buf[self.pos:self.pos + 1]
        self.pos += 1
        if tag == b"z":
            return None
        if tag == b"b":
            v = self.buf[self.pos]
            self.pos += 1
            return bool(v)
        if tag == b"n":
            n = self.u32()
            text = self.buf[self.pos:self.pos + n].decode("ascii")
            self.pos += n
            # MSVC's printf spells the IEEE specials this way.
            special = {"1.#INF": float("inf"), "-1.#INF": float("-inf"),
                       "1.#IND": float("nan"), "-1.#IND": float("nan")}
            if text in special:
                return special[text]
            v = float(text)
            return int(v) if v.is_integer() and abs(v) < 2 ** 53 else v
        if tag == b"s":
            n = self.u32()
            v = self.buf[self.pos:self.pos + n]
            self.pos += n
            try:
                return v.decode("utf-8")
            except UnicodeDecodeError:
                return v
        if tag == b"T":
            count = self.u32()
            out = {}
            self.refs[self.next_ref] = out
            self.next_ref += 1
            for _ in range(count):
                k = self.tagged()
                out[k] = self.tagged()
            return out
        if tag == b"R":
            return self.refs[self.u32()]
        if tag == b"o":
            n = self.u32()
            name = self.buf[self.pos:self.pos + n].decode("ascii")
            self.pos += n
            return Opaque(name)
        raise ValueError(f"bad tag {tag!r} at {self.pos - 1}")


class Ref:
    def __init__(self, idx):
        self.idx = idx

    def __repr__(self):
        return f"<ref {self.idx}>"


class Opaque:
    def __init__(self, name):
        self.name = name

    def __repr__(self):
        return f"<{self.name}>"


def load(path):
    return Bin(path).tagged()
