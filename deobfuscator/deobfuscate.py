"""MoonSec V2 deobfuscator — full pipeline driver.

    python deobfuscator/deobfuscate.py            # decode -> dispatch -> IR -> source
    python deobfuscator/deobfuscate.py --verify   # also run the behavioural check

Every stage is restartable and writes its artifacts under out/:

  out/recon/        readable views of the sample and analysis notes
  out/unpacked/     decoded payload (prototype tree) + independent decode
  out/dispatch/     the flattened dispatcher resolved to a label -> handler table
  out/ir/           primitive-op IR per prototype (.ilu listings + index.json)
  out/deobfuscated/ lifted Lua source, if the source stage is available
  out/verify/       behavioural traces and the verification report

The input is never modified: stages work on samples/sample.lua and on copies
under work/.
"""
import os
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PY = sys.executable or "python"

STAGES = [
    ("shim     Luau -> Lua 5.1 source normalisation", ["deobfuscator/luau_shim.py"]),
    ("view     readable views of the sample", ["deobfuscator/view.py"]),
    ("decode   dump the decoded prototype tree", ["deobfuscator/step1_dump.py"]),
    ("verify0  independent decode of the payload", ["deobfuscator/decode_blob.py"]),
    ("verify0  compare against the loader dump", ["deobfuscator/compare_dumps.py"]),
    ("dispatch parse the flattened dispatcher", ["deobfuscator/dispatch.py"]),
    ("dispatch label -> handler table", ["deobfuscator/step3_opcodes.py"]),
    ("review   payload constants and structure", ["deobfuscator/dump_tree.py"]),
    ("ir       build the primitive-op IR", ["deobfuscator/lift/build.py"]),
    ("ir       chunk/label statistics", ["deobfuscator/lift/chunk_stats.py"]),
    ("ir       structural checks", ["deobfuscator/lift/verify_structure.py"]),
    ("source   register naming/readability metrics", ["deobfuscator/lift/metrics.py"]),
    ("source   accidental-global check", ["deobfuscator/lift/check_no_globals.py"]),
]

OPTIONAL_STAGES = [
    ("source   lift the IR back to Lua", ["deobfuscator/lift/driver.py"]),
]

VERIFY_STAGES = [
    ("verify   differential behaviour check", ["deobfuscator/verify/run_diff.py"]),
]


def run(label, argv):
    print(f"\n=== {label}")
    result = subprocess.run([PY] + argv, cwd=ROOT)
    if result.returncode != 0:
        print(f"!!! stage failed: {' '.join(argv)} (exit {result.returncode})")
        return False
    return True


def main():
    ok = True
    for label, argv in STAGES:
        if not os.path.exists(os.path.join(ROOT, argv[0])):
            print(f"--- skipping {label}: {argv[0]} not present")
            continue
        ok = run(label, argv) and ok
    for label, argv in OPTIONAL_STAGES:
        if os.path.exists(os.path.join(ROOT, argv[0])):
            ok = run(label, argv) and ok
        else:
            print(f"--- skipping {label}: {argv[0]} not present")
    if "--verify" in sys.argv:
        for label, argv in VERIFY_STAGES:
            if os.path.exists(os.path.join(ROOT, argv[0])):
                ok = run(label, argv) and ok
            else:
                print(f"--- skipping {label}: {argv[0]} not present")
    print("\npipeline finished" + ("" if ok else " with failures"))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
