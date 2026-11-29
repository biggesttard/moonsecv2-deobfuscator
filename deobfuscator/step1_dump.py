"""Stage 1: capture the decoded MoonSec V2 prototype tree.

The loader ends with `return L(Q(),{},R())()`, i.e. it decodes the payload
(Q) and then immediately runs it. We swap that tail for a dump call so the
payload never executes: only the decoder runs.

Output: out/unpacked/protos.bin  (custom tagged binary, see lua/serialize.lua)
"""
import os
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRC = os.path.join(ROOT, "work", "sample_lua51.lua")  # Luau shim output
WORK = os.path.join(ROOT, "work")
OUT = os.path.join(ROOT, "out", "unpacked")
LUA = r"C:\Program Files (x86)\Lua\5.1\lua.exe"

TAIL = "return L(Q(),{},R())()"
# The trailing space matters: the original text continues with `end)` and Lua
# lexes `endend` as one name.
PATCHED_TAIL = (
    "do local __p=Q(); __MSEC_DUMP(__p,{env=R(),cfg=e}) end; return function() end "
)


def main():
    os.makedirs(WORK, exist_ok=True)
    os.makedirs(OUT, exist_ok=True)
    with open(SRC, encoding="utf-8") as fh:
        text = fh.read()

    n = text.count(TAIL)
    if n != 1:
        sys.exit(f"expected exactly one {TAIL!r}, found {n}")

    patched = text.replace(TAIL, PATCHED_TAIL)
    target = os.path.join(WORK, "s1_dump.lua")
    with open(target, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(patched)

    # Lua 5.1 on Windows cannot open paths outside the ANSI code page, and this
    # workspace path is not ASCII, so the child only ever sees relative paths.
    runner = os.path.join(WORK, "s1_run.lua")
    with open(runner, "w", encoding="utf-8", newline="\n") as fh:
        fh.write('dofile("deobfuscator/lua/serialize.lua")\n')
        fh.write('dofile("work/s1_dump.lua")\n')

    env = dict(os.environ, MSEC_DUMP_OUT="out/unpacked/protos.bin")
    result = subprocess.run([LUA, "work/s1_run.lua"], cwd=ROOT, capture_output=True, text=True, env=env)
    sys.stdout.write(result.stdout)
    sys.stderr.write(result.stderr)
    print(f"exit={result.returncode}")


if __name__ == "__main__":
    main()
