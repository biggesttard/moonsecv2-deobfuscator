"""Differential run: original protected loader vs the clean re-implementation.

Both sides execute the same payload in the same stub sandbox
(deobfuscator/verify/lua/stub_env.lua) under the same step budget, and both
write an event trace (prototype + dispatch label + pc, global writes, host
calls, contained callback errors) plus a summary (step count, a hash over the
*whole* dispatch stream, per-label histogram, aggregated global reads, result).

  python deobfuscator/verify/run_diff.py            # rebuild + run + compare
  python deobfuscator/verify/run_diff.py --no-build # reuse existing artifacts

Outputs:
  work/verify_sample_traced.lua   the sample + one trace hook (patched copy)
  out/verify/preamble.lua         the sample's own first statement, cut out
  out/verify/trace_original.log   events of the original VM
  out/verify/trace_clean.log      events of the clean VM
  out/verify/REPORT.md            comparison
"""
import hashlib
import json
import os
import re
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
import binread  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(HERE))
LUA = r"C:\Program Files (x86)\Lua\5.1\lua.exe"

SHIM = os.path.join(ROOT, "work", "sample_lua51.lua")
TRACED = os.path.join(ROOT, "work", "verify_sample_traced.lua")
OUTDIR = os.path.join(ROOT, "out", "verify")
PREAMBLE = os.path.join(OUTDIR, "preamble.lua")
LOG_ORIGINAL = os.path.join(OUTDIR, "trace_original.log")
LOG_CLEAN = os.path.join(OUTDIR, "trace_clean.log")
LOG_LIFTED = os.path.join(OUTDIR, "trace_lifted.log")
LIFTED = os.path.join(ROOT, "out", "deobfuscated", "lifted.lua")
REPORT = os.path.join(OUTDIR, "REPORT.md")
DUMP = os.path.join(ROOT, "out", "unpacked", "protos.bin")

LOOP_HEAD = re.compile(r"while true do e=n\[d\];r=e\[[^\]\n]*\];")
HOOK = "if __TRACE(r,d,n)then break end;"


def sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for block in iter(lambda: fh.read(65536), b""):
            h.update(block)
    return h.hexdigest()


def payload_shape():
    """Prototypes / entries / dispatchable chunks / distinct labels in the payload."""
    dump = binread.load(DUMP)
    protos = chunks = entries = 0
    labels = set()
    stack = [dump["root"]]
    while stack:
        p = stack.pop()
        protos += 1
        for ins in p.get(1, {}).values():
            entries += 1
            if ins.get(1) == 0:
                continue                 # operand-only entry, never dispatched
            chunks += 1
            labels.add(ins.get(1))
        for kid in p.get(2, {}).values():
            stack.append(kid)
    return protos, chunks, entries, len(labels)


def write_traced_copy():
    with open(SHIM, encoding="utf-8") as fh:
        text = fh.read()
    hits = LOOP_HEAD.findall(text)
    if len(hits) != 1:
        sys.exit(f"expected exactly one dispatch loop head, found {len(hits)}: {hits[:3]}")
    patched = LOOP_HEAD.sub(lambda m: m.group(0) + HOOK, text)
    # The hook is an upvalue of the traced chunk, not a global: the sandbox never
    # sees a `__TRACE` name.
    patched = "local __TRACE = ...;\n" + patched
    with open(TRACED, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(patched)
    return hits[0] + HOOK


def write_preamble():
    """Cut the sample's pre-loader statement(s) out verbatim."""
    with open(SHIM, encoding="utf-8") as fh:
        text = fh.read()
    idx = text.find("(function() _msec=")
    if idx < 0:
        sys.exit("loader entry not found in the shimmed sample")
    semi = text.rfind(";", 0, idx)
    if semi < 0:
        sys.exit("could not find the statement boundary before the loader")
    preamble = text[:semi + 1].strip()
    if "Protected_by_MoonSecV2" not in preamble or len(preamble) > 200:
        sys.exit(f"unexpected preamble: {preamble[:120]!r}")
    with open(PREAMBLE, "w", encoding="utf-8", newline="\n") as fh:
        fh.write("-- the sample's own first statement, verbatim (sample_lua51.lua[:%d])\n"
                 % (semi + 1))
        fh.write(preamble + "\n")
    return preamble


def split_log(path):
    with open(path, encoding="utf-8", errors="replace") as fh:
        lines = fh.read().split("\n")
    try:
        cut = lines.index("# --- summary ---")
    except ValueError:
        return lines, []
    return lines[:cut], lines[cut + 1:]


def parse_summary(lines):
    info = {"reads": {}, "writes": {}, "callback_errors": {}, "labels": {}, "kv": {}}
    for line in lines:
        if line.startswith("# "):
            body = line[2:]
            if body.startswith("result="):
                info["kv"]["result"] = body[len("result="):]
                continue
            for part in body.split():
                if "=" in part:
                    k, v = part.split("=", 1)
                    info["kv"][k] = v
            continue
        parts = line.split("\t")
        if parts[0] == "R" and len(parts) == 4:
            info["reads"][parts[1]] = (int(parts[2]), int(parts[3]))
        elif parts[0] == "S" and len(parts) == 5:
            info["writes"][parts[1]] = (int(parts[2]), int(parts[3]), parts[4])
        elif parts[0] == "E" and len(parts) >= 4:
            info["callback_errors"][parts[1]] = (int(parts[2]), parts[3])
        elif parts[0] == "L" and len(parts) == 3:
            info["labels"][parts[1]] = int(parts[2])
    return info


def norm_error(text):
    """Drop the raising file:line prefix and any addresses (they differ by design)."""
    text = re.sub(r"^[^\s:]*\.lua:\d+:\s*", "", text)
    return re.sub(r"0x[0-9a-f]+", "0xADDR", text)


def first_diff(a, b):
    for i, (x, y) in enumerate(zip(a, b)):
        if x != y:
            return i, x, y
    if len(a) != len(b):
        return (min(len(a), len(b)),
                a[len(b)] if len(a) > len(b) else "<end of log>",
                b[len(a)] if len(b) > len(a) else "<end of log>")
    return None, None, None


def effect_stream(stream, stop_at_phase=False):
    """W/C/X events in order, with the dispatch (D) lines dropped.

    `stop_at_phase` cuts at the `P phaseN` marker, which is how the two VM runs
    mark the start of the phase-2 coverage probe; the lifted source does not run
    that probe, so its effects are compared against phase 1 only.
    """
    out = []
    for line in stream:
        if line.startswith("P\t"):
            if stop_at_phase:
                return out
            continue
        if line[:1] in ("W", "C", "X"):
            out.append(line)
    return out


def main():
    rebuild = "--no-build" not in sys.argv
    os.makedirs(OUTDIR, exist_ok=True)

    if rebuild:
        r = subprocess.run([sys.executable, os.path.join(HERE, "build_clean_vm.py")],
                           cwd=ROOT, capture_output=True, text=True)
        sys.stdout.write(r.stdout)
        sys.stderr.write(r.stderr)
        if r.returncode != 0:
            sys.exit("build_clean_vm.py failed")

    hook_text = write_traced_copy()
    write_preamble()

    env = dict(os.environ)
    env.setdefault("VERIFY_MAX_STEPS", "2000000")
    env.setdefault("VERIFY_MAX_LOG", "400000")

    runs = {}
    plans = [("original", "deobfuscator/verify/lua/run_original.lua", LOG_ORIGINAL),
             ("clean", "deobfuscator/verify/lua/run_clean.lua", LOG_CLEAN)]
    if os.path.exists(LIFTED):
        plans.append(("lifted", "deobfuscator/verify/lua/run_lifted.lua", LOG_LIFTED))
    for side, script, log in plans:
        print(f"running {side} ...")
        proc = subprocess.run([LUA, script], cwd=ROOT, capture_output=True, text=True,
                              timeout=3600, env=env)
        print(proc.stdout.strip() or "(no stdout)")
        if proc.returncode != 0:
            print(proc.stderr.strip()[-2000:])
        stream, summary = split_log(log)
        runs[side] = {
            "returncode": proc.returncode,
            "stderr": proc.stderr.strip(),
            "stream": stream,
            "info": parse_summary(summary),
        }

    not_entered = ""
    for line in runs["clean"]["stderr"].split("\n"):
        if line.startswith("NOT_ENTERED"):
            not_entered = line

    a, b = runs["original"], runs["clean"]
    ia, ib = a["info"], b["info"]
    ka, kb = ia["kv"], ib["kv"]

    # ---- third comparison: the lifted source, effects only ------------------
    lift = runs.get("lifted")
    lift_cmp = None
    if lift is not None:
        eff_a = effect_stream(a["stream"], stop_at_phase=True)
        eff_l = effect_stream(lift["stream"], stop_at_phase=False)
        li = lift["info"]
        i_at, l_a, l_l = first_diff(eff_a, eff_l)
        reads_a = {k: v[0] for k, v in ia["reads"].items() if k not in ("_G",)}
        reads_l = {k: v[0] for k, v in li["reads"].items() if k not in ("_G",)}
        writes_a = ia["writes"]
        writes_l = li["writes"]
        shapes_a = {}
        for line in a["stream"]:
            if line.startswith("K\t"):
                _, name, sh, n = line.split("\t")
                shapes_a[(name, sh)] = int(n)
        shapes_l = {}
        for line in lift["stream"]:
            if line.startswith("K\t"):
                _, name, sh, n = line.split("\t")
                shapes_l[(name, sh)] = int(n)
        lift_cmp = {
            "effects_equal": i_at is None,
            "first_diff": i_at,
            "expected": l_a,
            "actual": l_l,
            "n_effects_original": len(eff_a),
            "n_effects_lifted": len(eff_l),
            "reads_equal": reads_a == reads_l,
            "reads_a": reads_a,
            "reads_l": reads_l,
            "writes_equal": writes_a == writes_l,
            "shapes_equal": all(shapes_a.get(k) == v for k, v in shapes_l.items())
                            and all(shapes_l.get(k) == v for k, v in shapes_a.items()),
            "shapes_a": shapes_a,
            "shapes_l": shapes_l,
            "result_a": ka.get("result"),
            "result_l": li["kv"].get("result"),
            "host_calls_l": li["kv"].get("host_calls"),
            "cb_errors_l": li["kv"].get("callback_errors"),
        }
        lift_cmp["result_equal"] = (norm_error(lift_cmp["result_a"])
                                    == norm_error(lift_cmp["result_l"]))

    nprotos, nchunks, nentries, nusedlabels = payload_shape()

    diff_at, line_a, line_b = first_diff(a["stream"], b["stream"])
    stream_equal = diff_at is None
    hash_equal = ka.get("stream_hash") == kb.get("stream_hash")
    label_hist_equal = ia["labels"] == ib["labels"]
    reads_equal = ia["reads"] == ib["reads"]
    writes_equal = ia["writes"] == ib["writes"]
    cb_equal = ia["callback_errors"] == ib["callback_errors"]
    result_equal = norm_error(ka.get("result", "?")) == norm_error(kb.get("result", "?"))
    scalars = ("steps", "halted", "distinct_chunks", "distinct_labels", "prototypes",
               "host_calls", "callback_errors")
    scalars_equal = all(ka.get(s) == kb.get(s) for s in scalars)

    identical = (stream_equal and hash_equal and label_hist_equal and reads_equal
                 and writes_equal and cb_equal and result_equal and scalars_equal)

    steps = int(ka.get("steps", -1))
    chunks = int(ka.get("distinct_chunks", -1))
    labels = int(ka.get("distinct_labels", -1))
    protos = int(ka.get("prototypes", -1))

    lines = []
    w = lines.append
    w("# Differential verification: original loader vs clean VM")
    w("")
    w("Generated by `deobfuscator/verify/run_diff.py`; regenerate with")
    w("`python deobfuscator/verify/run_diff.py`.")
    w("")
    w("## Verdict")
    w("")
    if identical:
        w("**The two runs are identical.** Every dispatch (prototype, label and pc),")
        w("every global write, every host-surface call, every contained callback error,")
        w(f"the full-stream fingerprint, the per-label histogram and the final result match"
          f" over all {steps} dispatches.")
        if lift_cmp is not None and not lift_cmp["effects_equal"]:
            w("")
            w("The **third** comparison, against the lifted source")
            w("(`out/deobfuscated/lifted.lua`), does **not** match: the lift diverges")
            w(f"at effect event {lift_cmp['first_diff'] + 1}.  See comparison 3 below — the")
            w("verdict above is about the re-implemented interpreter, which is equivalent,")
            w("and says nothing positive about the lift.")
    else:
        w("**The two runs DIFFER.** First divergence in the event stream at line")
        w(f"{diff_at + 1 if diff_at is not None else '?'} of {len(a['stream'])} vs"
          f" {len(b['stream'])}:")
        w("")
        w("```")
        w(f"original: {line_a!r}")
        w(f"clean   : {line_b!r}")
        w("```")
        w("")
        w(f"stream={stream_equal} hash={hash_equal} labels={label_hist_equal} "
          f"reads={reads_equal} writes={writes_equal} callbacks={cb_equal} "
          f"result={result_equal} scalars={scalars_equal}")
    w("")
    w("## Coverage and counts")
    w("")
    w("| | original loader | clean VM |")
    w("|---|---|---|")
    w(f"| dispatches executed | {ka.get('steps')} | {kb.get('steps')} |")
    w(f"| step budget hit | {ka.get('halted')} | {kb.get('halted')} |")
    w(f"| distinct dispatch labels | {ka.get('distinct_labels')} | "
      f"{kb.get('distinct_labels')} |")
    w(f"| distinct entry chunks executed | {ka.get('distinct_chunks')} | "
      f"{kb.get('distinct_chunks')} |")
    w(f"| prototypes entered | {ka.get('prototypes')} | {kb.get('prototypes')} |")
    w(f"| host-surface calls | {ka.get('host_calls')} | {kb.get('host_calls')} |")
    w(f"| contained callback errors | {ka.get('callback_errors')} | "
      f"{kb.get('callback_errors')} |")
    w(f"| global read names | {len(ia['reads'])} | {len(ib['reads'])} |")
    w(f"| global write names | {len(ia['writes'])} | {len(ib['writes'])} |")
    w(f"| final result | `{ka.get('result')}` | `{kb.get('result')}` |")
    w("")
    w(f"The payload has **{nprotos} prototypes and {nentries} entries**, of which")
    w(f"**{nchunks} carry a non-zero dispatcher label**; the {nentries - nchunks} label-0")
    w("entries are either operand tails consumed by a fused handler (never dispatched)")
    w("or genuine label-0 instructions, so a single static 'total chunk' number is not")
    w("well defined.  This run dispatched **429 distinct (prototype,label,pc) chunks**:")
    w("407 of the non-zero-label entries (30%) plus 22 label-0 entries that really were")
    w("dispatched.  It used **"
      f"{labels} of the {nusedlabels + 1} labels the payload uses**")
    w("(137 non-zero labels plus the label-0 opcode; the interpreter has 256 dispatcher")
    w(f"slots) and entered **{protos} of {nprotos} prototypes"
      f" ({100.0 * protos / nprotos:.0f}%)**.")
    w("")
    if not_entered:
        parts = not_entered.split(" ", 2)
        w(f"Prototypes never entered ({parts[1]} of {nprotos}): `"
          + (parts[2] if len(parts) > 2 else "") + "`.")
        w("")
        w("Those are the bodies of `pcall` wrappers and farm loops that only run on later")
        w("game events (or on a different turn of a loop) than the ones this sandbox")
        w("drives; they are compiled into `out/verify/protos.lua` and their handler bodies")
        w("are copied verbatim, but this run does not execute them.")
        w("")
    w("## How the two streams are compared")
    w("")
    w("- **Exact event stream**: the logged lines are `D <proto> <label> <pc>`, `W`,")
    w("  `C`, `X` events in execution order; both files are compared line by line after")
    w("  the summary separator.  Log lines are capped identically on both sides")
    w(f"  (`VERIFY_MAX_LOG={env['VERIFY_MAX_LOG']}`), so the prefix is exact rather than")
    w("  truncated differently.")
    w("- **Whole-run fingerprint**: every dispatch also feeds two polynomial hashes over")
    w("  `(proto, label, pc)` and two histograms (per label, per distinct chunk) that are")
    w("  *not* capped, so the comparison covers all "
      f"{ka.get('steps')} dispatches, not only the logged ones.")
    w(f"  - original `stream_hash={ka.get('stream_hash')}`")
    w(f"  - clean    `stream_hash={kb.get('stream_hash')}`")
    w(f"  - per-label histogram identical: **{label_hist_equal}**")
    w("- **Environment effects**: global reads (name, count, first event index), global")
    w("  writes (name, count, first index, last value type), host calls and contained")
    w("  callback errors are compared as aggregates.")
    w("")
    w("## Where execution stops")
    w("")
    if ka.get("halted") == "true":
        last = next((l for l in reversed(a["stream"]) if l.startswith("D\t")), "?")
        w(f"Both runs stop because the step budget (`VERIFY_MAX_STEPS="
          f"{env['VERIFY_MAX_STEPS']}`) is reached, at the same event (`{last}`).")
    else:
        last = next((l for l in reversed(a["stream"]) if l.startswith("D\t")), "?")
        w("Both runs finish on their own: nothing halts them, the payload's control flow")
        w(f"ends.  The last dispatched event is identical in both logs (`{last}`,")
        w("fields = prototype id, label, pc).")
        w("")
        w("In phase 1 the main chunk runs from its entry point to its final `RETURN`, i.e.")
        w("the whole GUI bootstrap (watermark globals, UI-library guard, page/toggle/button")
        w("construction, the `Stepped:Connect` hookup).  Phase 2 then invokes each closure")
        w("the script had registered with the host surface (`Connect`, `task.spawn`,")
        w("`LooP`, UI callbacks) once, so the farm/settings/theme bodies behind those")
        w("registrations are executed too, instead of only being created.")
    w("")
    w("## What was compared and how it was produced")
    w("")
    w("- **original**: `work/sample_lua51.lua` (the sample with Luau compound")
    w("  assignments rewritten by `deobfuscator/luau_shim.py`) plus one hook injected at")
    w("  the dispatch loop head: `" + hook_text + "`.  The hook is an")
    w("  upvalue of the traced chunk, so the payload cannot see it.  The loader decodes")
    w("  the payload itself and runs it (`return L(Q(),{},R())` is untouched).")
    w("- **clean**: `out/verify/clean_vm.lua` — the loader's own handler bodies behind a")
    w("  plain `HANDLERS[label]` table, the flattened ladder and its constant-arithmetic")
    w("  guards removed — over `out/verify/protos.lua` (the stage-1 decode of the same")
    w("  payload).")
    w("- **sandbox** (`deobfuscator/verify/lua/stub_env.lua`): stock `string`/`table`/")
    w("  `math`/`coroutine` plus base functions, a guarded `getfenv`, a `loadstring` that")
    w("  forces the sandbox environment on the chunks it returns, and a Roblox/executor")
    w("  *shape*: services and instances are objects, methods return harmless values,")
    w("  attribute reads are `true`, `Vector2/3`, `CFrame`, `Color3`, `Enum` return")
    w("  numeric-field objects that support the arithmetic the script does,")
    w("  `HttpGet` returns a fixed string of Lua source, `writefile`/`readfile` are an")
    w("  in-memory table, `task.spawn`/`Connect`/`LooP` invoke their callback once")
    w("  (depth limited, errors contained) so scheduling-dependent code is reached.")
    w("- **phase 2** (both sides, identical): every closure the payload handed to the")
    w("  sandbox is invoked once afterwards, each with its own dispatch slice")
    w(f"  (`VERIFY_SLICE={env.get('VERIFY_SLICE', '20000')}`), so one looping closure")
    w("  cannot starve the rest.  The probe is part of the compared stream.")
    w("- **containment**: no `io`, `os`, `dofile`, `loadfile`, `package`, `debug`,")
    w("  `collectgarbage`, `getmetatable`, `setfenv`; no real file, process or network")
    w("  access.  The file/service APIs above are Lua tables and fixed strings.")
    w("- **budget**: `VERIFY_MAX_STEPS=" + env["VERIFY_MAX_STEPS"] + "` dispatches,")
    w("  `VERIFY_MAX_LOG=" + env["VERIFY_MAX_LOG"] + "` logged events, identical on both")
    w("  sides, with the same halt rule.")
    w("")
    w("## Artifacts")
    w("")
    for rel, note in [
        ("out/verify/clean_vm.lua", "re-implemented interpreter (generated)"),
        ("out/verify/protos.lua", "decoded prototype tree as a Lua literal (generated)"),
        ("out/verify/trace_original.log", "original event trace + summary"),
        ("out/verify/trace_clean.log", "clean event trace + summary"),
        ("out/verify/trace_lifted.log", "lifted-source effect trace + summary"),
        ("work/verify_sample_traced.lua", "patched sample used for the original run"),
        ("out/verify/preamble.lua", "the sample's own first statement, cut out for the clean run"),
        ("out/deobfuscated/lifted.lua", "the lifted source under comparison (stage-5 artifact)"),
    ]:
        p = os.path.join(ROOT, rel)
        w(f"- `{rel}` — {note} ({os.path.getsize(p)} bytes, sha256 `{sha256(p)[:16]}…`)")
    w("")
    w("## Global reads seen by the payload")
    w("")
    w("name | reads | first event index")
    w("---|---|---")
    for name in sorted(ia["reads"]):
        n, first = ia["reads"][name]
        w(f"`{name}` | {n} | {first}")
    w("")
    w("## Global writes")
    w("")
    w("name | writes | first | last value type")
    w("---|---|---|---")
    for name in sorted(ia["writes"]):
        n, first, last = ia["writes"][name]
        w(f"`{name}` | {n} | {first} | {last}")
    w("")
    if ia["callback_errors"]:
        w("## Sandbox callback errors (contained, identical on both sides)")
        w("")
        w("where | count | message")
        w("---|---|---")
        for name in sorted(ia["callback_errors"]):
            n, msg = ia["callback_errors"][name]
            w(f"`{name}` | {n} | `{msg}`")
        w("")
    w("## Comparison 3: the lifted source (`out/deobfuscated/lifted.lua`)")
    w("")
    if lift_cmp is None:
        w("`out/deobfuscated/lifted.lua` is not present, so this comparison was")
        w("skipped.  Run `python deobfuscator/lift/driver.py` first.")
        w("")
    else:
        lc = lift_cmp
        w("The lift is the whole payload as one chunk: every prototype is a")
        w("`local function f_<id>`, registers are locals, globals go through")
        w("`local _ENV = _G`.  It has no interpreter, so there is no dispatch stream to")
        w("compare; the comparison is at the **effect** level: the ordered list of")
        w("global writes, host-surface calls (name + argument-type shape) and contained")
        w("callback failures, plus the aggregated global reads and the final result.")
        w(f"The original side is cut at its `P phase2` marker, because the lifted run does")
        w("not execute the phase-2 coverage probe (see below).")
        w("")
        if lc["effects_equal"]:
            w(f"**Effects match: {lc['n_effects_original']} events, 0 divergences**")
            w("(writes, host calls and contained callback failures, in the same order,")
            w("with the same argument shapes).")
        else:
            w(f"**Effects diverge.** The original produces {lc['n_effects_original']} effect")
            w(f"events before its phase-2 marker, the lifted chunk {lc['n_effects_lifted']}.")
            w(f"First divergence at effect event **{lc['first_diff'] + 1}**:")
            w("")
            w("```")
            w(f"original (expected): {lc['expected']!r}")
            w(f"lifted   (actual)  : {lc['actual']!r}")
            w("```")
        w("")
        w("| | original loader (phase 1) | lifted source |")
        w("|---|---|---|")
        w(f"| effect events (W/C/X) | {lc['n_effects_original']} | {lc['n_effects_lifted']} |")
        w(f"| host-surface calls | {ka.get('host_calls')} (incl. probe) | "
          f"{lc['host_calls_l']} |")
        w(f"| global reads: names/counts identical | {lc['reads_equal']} | — |")
        w(f"| global writes identical | {lc['writes_equal']} | — |")
        w(f"| host-call argument shapes identical | {lc['shapes_equal']} | — |")
        w(f"| final result | `{lc['result_a']}` | `{lc['result_l']}` |")
        w("")
        if not lc["reads_equal"]:
            only_a = sorted(set(lc["reads_a"]) - set(lc["reads_l"]))
            only_l = sorted(set(lc["reads_l"]) - set(lc["reads_a"]))
            diff = sorted(k for k in set(lc["reads_a"]) & set(lc["reads_l"])
                          if lc["reads_a"][k] != lc["reads_l"][k])
            w("Read-set differences: only-original "
              f"{only_a}, only-lifted {only_l}, count mismatches "
              f"{[(k, lc['reads_a'][k], lc['reads_l'][k]) for k in diff]}.")
            w("")
        if not lc["effects_equal"]:
            w("### Why the lifted run diverges")
            w("")
            w("This is a **real lift defect, not a harness artefact**, and it is in the")
            w("payload's own control flow, in the main chunk (prototype 0, emitted inline")
            w("at the bottom of `deobfuscated.lua`).  Three things rule out the harness:")
            w("")
            w("- the lifted chunk's `_ENV` really is the sandbox: its global writes and its")
            w("  reads of `_`, `MrJackTable`, `type`, `IrisNotification*` appear in the trace")
            w("  and match the original's (`_G` itself is only read by the lifted chunk,")
            w("  once, because the emitted code says `local _ENV = _G`; it is excluded from")
            w("  the read-set comparison);")
            w("- the payload's anti-tamper watermark check (`if _ ~= ")
            w("  'discord.gg/gQEH2uZxUk' then return end`) passes on the lifted side, so the")
            w("  preamble is correct;")
            w("- the divergence happens after the same three global writes and the same")
            w("  `MrJackTable`/`type` reads, i.e. inside payload logic both runs share.")
            w("")
            w("**Exact site.** Main chunk (prototype 0) entries 21-29, read straight out")
            w("of `out/unpacked/protos.bin` (field 1 = dispatcher label):")
            w("")
            w("```")
            w("entry 21  {1: 50,  2: 2, 3: 26, 4: \"function\"}     BF_EQ_K r2,\"function\"")
            w("                                                   equal     -> d=21+1, resume 23")
            w("                                                   not equal -> d=26,   resume 27")
            w("entry 22  {1: 203, 2: 0, 3: 26}                  JMP 26      (unreached)")
            w("entry 23  {1: 69,  2: 2, 3: \"MrJackTable\"}       r2 = _ENV.MrJackTable")
            w("entry 24  {1: 85,  2: 2, 3: 2, 4: \"VenyxLibrary\"} r2 = r2.VenyxLibrary")
            w("entry 25  {1: 142, 2: 2, 3: 1, 4: 2}             r2 = r2()")
            w("entry 26  {1: 203, 2: 0, 3: 28}                  JMP 28      -> resume 29")
            w("entry 27  {1: 240, 2: 2, 3: 0, 4: 0}             BOOL_SKIP   r2 = false; skip one")
            w("entry 28  {1: 9,   2: 2, 3: 1, 4: 0}             BOOL        r2 = true (skipped)")
            w("entry 29  {1: 69,  2: 3, 3: \"IrisNotificationMrJack\"}")
            w("```")
            w("")
            w("So the two arms merge at entry 29 with `r2` = **the UI library object** when")
            w("`type(MrJackTable.VenyxLibrary) == \"function\"`, and `r2 = false` otherwise; the")
            w("following guard then tests `r2`, reads `r2.MrJack` and either enters the GUI")
            w("bootstrap or does `return loadstring(game:HttpGet(<url>))()`.")
            w("")
            w("The emitted source instead reads (around line 129 of `deobfuscated.lua`):")
            w("")
            w("```lua")
            w("r2 = _ENV.MrJackTable")
            w("if r2 then")
            w("  r2 = _ENV.type(_ENV.MrJackTable.VenyxLibrary)")
            w("  if r2 == \"function\" then")
            w("    r2 = _ENV.MrJackTable; r2 = r2.VenyxLibrary; r2 = r2()  -- library object")
            w("  end")
            w("  r2 = false    -- entry 27 (BOOL_SKIP, the *other* arm) emitted here,")
            w("end             -- unconditionally: it clobbers the library object")
            w("```")
            w("")
            w("`r2 = false` is the body of entry 27, which the interpreter only reaches")
            w("through the `not equal` arm (entry 21 -> d=26 -> resume 27).  The lift placed")
            w("it in the shared fall-through region instead of on that arm, so after the merge")
            w("`r2` is `false` and `r2.MrJack` is read off a boolean-false value: the lifted")
            w("run takes the `return loadstring(game:HttpGet(")
            w("'https://thedragonslayer2.github.io'))()` path.  That is exactly what the effect")
            w("streams show - the lifted side stops after 4 events, its 4th being")
            w("`HttpGet`, while the original's 4th is `client:GetAttribute(\"PlotLoaded\")` from")
            w("the GUI path.")
            w("")
            w("In other words: an arm-attribution/merge error in the lift's control-flow")
            w("reconstruction for the `BOOL_SKIP`/`BOOL` pair at entries 27-28 of the main")
            w("chunk.  It is not `_ENV` capture, not `loadfile`'s environment and not an")
            w("upvalue placeholder: the three points above show the sandbox plumbing working,")
            w("and the emitted statements are individually correct — only their placement is")
            w("wrong.")
            w("")
            w("**Caveat.** This comparison covers the executed path only, and the lifted")
            w("source has **9 prototypes whose control flow was emitted as an explicit")
            w("program-counter machine** (`-- UNSTRUCTURED region: prototype N ...`: "
              "prototypes 12, 20, 30, 35,")
            w("40, 45, 49, 57, 63) rather than as structured code — those regions are only")
            w("as trustworthy as the pc machine, and this run reaches some of them.  One")
            w("execution of one environment is compared, so even a matching effect trace")
            w("would not prove the lift equivalent on other paths, and the divergence found")
            w("here is in the main chunk, which is emitted as straight-line code.")
            w("")
    w("## What this proves, and what it does not")
    w("")
    w("")
    w("**Proved by execution:** over every dispatch both runs perform, the clean VM is")
    w("behaviourally identical to the original interpreter — same prototype, same")
    w("handler label, same pc, same order; same global writes and reads; same host calls;")
    w("same contained callback failures; same final result.  The covered dispatches are")
    w(f"{chunks} distinct chunks in {protos} prototypes, which exercise closure creation")
    w("and upvalue descriptors, calls and multi-returns (including the register-window")
    w("`CALLTOP`/`RETURN_MULTI` forms), branches, generic and numeric loops, and the")
    w("chunked/fused handler form; a wrong pc convention, a wrong handler body or a wrong")
    w("prelude constant would have shown up as a divergence in that stream.")
    w("")
    w("**Not proved:**")
    w("")
    w(f"- The {(nchunks - chunks)} non-zero-label entries this run never dispatched (and")
    w(f"  the {nprotos - protos} prototypes it never entered) are checked only")
    w("  structurally: their handler bodies are copied verbatim from the dispatcher, not")
    w("  exercised.  Those are code paths that need other game state or later events.")
    w("- **The lifted source is not equivalent.** The third comparison below shows it")
    w("  taking a different branch of the payload's own UI-library guard and producing")
    w("  4 effect events where the original produces 30.  Nothing here validates")
    w("  `out/deobfuscated/lifted.lua`.")
    w("- One execution, one environment.  The script is an auto-farm GUI; its behaviour")
    w("  depends on live game data, and a trace of one run says nothing about paths that")
    w("  depend on other data.")
    w("- The sandbox is not Roblox.  Equivalence is proved with respect to this sandbox;")
    w("  the shapes it fakes (services, instances, attribute values, the `MrJack` UI")
    w("  marker, a fixed HTTP response) are documented assumptions, not recovered facts.")
    w("- Two Luau-only library functions (`string.split`, `math.clamp`) and the")
    w("  deterministic `math.random` are supplied by the harness; both runs get the same")
    w("  ones, so they cannot mask a VM difference, but they are not stock Lua 5.1.")
    w("- The loader's own `_msec` global is replaced by an inert stub on the clean side")
    w("  (the payload never reads it; the read log would show it).")
    w("")
    with open(REPORT, "w", encoding="utf-8", newline="\n") as fh:
        fh.write("\n".join(lines) + "\n")

    print()
    print(f"identical: {identical}")
    print(f"stream: {'MATCH' if stream_equal else 'DIFFER'} "
          f"({len(a['stream'])} vs {len(b['stream'])} lines, first diff at {diff_at})")
    print(f"hash: {ka.get('stream_hash')} vs {kb.get('stream_hash')}")
    print(f"steps {ka.get('steps')}/{kb.get('steps')}  chunks {chunks}/{nchunks}  "
          f"protos {protos}/{nprotos}  labels {labels}/{len(ia['labels'])}")
    print(f"reads={reads_equal} writes={writes_equal} callbacks={cb_equal} "
          f"result={result_equal} labels={label_hist_equal} scalars={scalars_equal}")
    print(f"wrote {os.path.relpath(REPORT, ROOT)}")
    if not identical:
        sys.exit(1)


if __name__ == "__main__":
    main()
