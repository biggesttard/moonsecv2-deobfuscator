# MoonSec V2 Deobfuscator

![Python](https://img.shields.io/badge/python-3.8%2B-blue?logo=python&logoColor=white)
![License](https://img.shields.io/badge/license-MIT-green)
![No dependencies](https://img.shields.io/badge/dependencies-none-brightgreen)
![Prototypes](https://img.shields.io/badge/prototypes-65%2F65-brightgreen)
![Coverage](https://img.shields.io/badge/IR%20coverage-100%25-brightgreen)

A deterministic static deobfuscator for **MoonSec V2** — a Lua/Luau obfuscator used to protect Roblox scripts behind an exotic-alphabet encoded payload, a register VM with a randomised fused dispatcher, and a multi-layer binary decoder. This tool peels every layer without executing the payload, produces a fully annotated primitive-op IR, and lifts it back to readable, structured Lua.

No dependencies. No network. Python 3.8+.

---

## Demo

**Input** — MoonSec V2 protected script (242 KB, Luau source, exotic-whitespace payload):

```lua
_, Protected_by_MoonSecV2, Discord = 'discord.gg/...'
-- ...
local payload = "..:::MoonSec::..᠀ ᠀᠀  ᠀ ..."  -- 67k chars of exotic whitespace
-- six rolling-key decoders, prototype reader, register VM with 242-arm fused dispatcher
```

**Running the deobfuscator:**

```
$ python deobfuscator/deobfuscate.py
[shim]    244 Luau compound assignments rewritten
[decode]  65 prototypes / 2228 entries  (step1 == decode_blob: 65/65, 2228/2228 ✓)
[dispatch] 243 cases / 138 labels used  (opaque predicates stripped)
[ir]      2041 ops / 1162 chunks  (0 unmatched, 0 unresolved targets)
[lift]    836 lines  (65/65 prototypes structured, 0 pc machines)
out/deobfuscated/lifted.lua
```

**With behavioural verification:**

```
$ python deobfuscator/deobfuscate.py --verify
[verify]  original VM trace == clean VM trace == lifted trace  ✓
out/verify/REPORT.md
```

**Recovered output** — structured Lua, registers folded into expressions:

```lua
-- Before (raw register transcription):
r1 = math.abs
r2 = string.split(r0, "_")
r1 = r1(r2[2])

-- After (folded by the optimiser):
r1 = math.abs(string.split(r0, "_")[2])
```

836 lines of ASCII Lua for 2041 IR ops. All 65 prototypes structured — no labels, no `goto`, no pc-dispatch machines. 63 of 64 nested functions inlined at their single call site.

---

## How It Works

MoonSec V2 stacks 7 protection layers. The deobfuscator removes each one deterministically:

```
┌──────────────────────────────────┐
│   MoonSec V2 Protected Script    │
└──────────────┬───────────────────┘
               │
               ▼
┌──────────────────────────────────┐
│ 1. Luau Shim                     │ ➔ Rewrites 244 Luau compound assignments
│                                  │   (a-=a, d+=k, e*=-1) so Lua 5.1 can parse it
└──────────────┬───────────────────┘
               │
               ▼
┌──────────────────────────────────┐
│ 2. Payload Decode                │ ➔ Extracts the 67k-char exotic-whitespace
│                                  │   literal; maps 15 Unicode code points to
│                                  │   hex digit pairs; decodes to 28286 bytes
└──────────────┬───────────────────┘
               │
               ▼
┌──────────────────────────────────┐
│ 3. Prototype Extraction          │ ➔ Runs six rolling-key decoders to read
│                                  │   the prototype tree: 65 protos, 2228 entries,
│                                  │   verified by an independent Python decoder
└──────────────┬───────────────────┘
               │
               ▼
┌──────────────────────────────────┐
│ 4. Dispatcher Resolution         │ ➔ Parses the 242-arm binary-search ladder;
│                                  │   strips opaque predicates (a-=a guards);
│                                  │   produces a clean label → handler table
└──────────────┬───────────────────┘
               │
               ▼
┌──────────────────────────────────┐
│ 5. Primitive IR Build            │ ➔ Chunks fused entries, matches each snippet
│                                  │   to a named op (MOVE, CALL, GETFIELD, ...);
│                                  │   resolves all branch targets; 2041 ops total
└──────────────┬───────────────────┘
               │
               ▼
┌──────────────────────────────────┐
│ 6. CFG Structuring & Lifting     │ ➔ Builds CFG, dominator tree, natural loops;
│                                  │   structures into if/while/for; folds registers
│                                  │   into expressions; names locals by first use
└──────────────┬───────────────────┘
               │
               ▼
┌──────────────────────────────────┐
│ 7. Behavioural Verification      │ ➔ Rebuilds a clean VM from the extracted IR,
│                                  │   traces original + clean + lifted under the
│                                  │   same sandbox, diffs all three outputs
└──────────────┬───────────────────┘
               │
               ▼
┌──────────────────────────────────┐
│   Clean Lua Source + IR + Report │
└──────────────────────────────────┘
```

1. **Luau Shim** (`deobfuscator/luau_shim.py`): MoonSec V2 uses Luau (Roblox's Lua dialect) compound assignment syntax — `a -= a`, `d += k`, `e *= -1` — which stock Lua 5.1 rejects. The shim finds all 244 occurrences by token and rewrites them to standard Lua in-place so the rest of the pipeline can parse normally.

2. **Payload Decode** (`deobfuscator/step1_dump.py`, `deobfuscator/decode_blob.py`): The protected script embeds a single string literal built from 15 exotic Unicode whitespace code points (U+00A0, U+2000–U+200B, U+202F, U+205F). Each code point's UTF-8 encoding is a 3-byte sequence; those bytes, read as hex digit pairs, decode to a 28286-byte stream. The payload is decoded twice by two independent implementations and structurally diffed — 65/65 prototypes, 2228/2228 entries identical.

3. **Prototype Extraction** (`deobfuscator/step1_dump.py`): Six closures in the loader share one rolling key to read 1/2/4-byte integers, 1-based bit fields, `math.ldexp` IEEE-754 doubles, and length-prefixed key-rolled strings. The instrumented loader swaps the final `return L(Q(), {}, R())()` call for a struct dump — the payload is never executed during this stage.

4. **Dispatcher Resolution** (`deobfuscator/dispatch.py`, `deobfuscator/step3_opcodes.py`): The register VM uses a `while true do` loop with a 242-arm binary-search dispatch ladder. Every arm contains opaque predicates (`a -= a` identity guards) and fused per-instruction snippets separated by `d = d + o; e = n[d]`. The dispatcher parser strips the search tree and all guards, leaving 243 clean case bodies covering label values 0–255. Only 138 labels are actually used by the payload.

5. **Primitive IR Build** (`deobfuscator/lift/build.py`, `deobfuscator/lift/shapes.py`, `deobfuscator/lift/patterns.py`): Each prototype's entry array is chunked: a dispatch entry with its handler heads a chunk, followed by operand-only entries (label field 0). Shape matching maps each snippet to a named primitive op — `MOVE`, `LOADK`, `CALL`, `GETFIELD`, `JMP`, `BF_*`, `CLOSURE`, etc. — producing 2041 ops over 1162 chunks, with all branch targets resolved to IR indices. Zero unmatched snippets. Zero unresolved targets.

6. **CFG Structuring & Lifting** (`deobfuscator/lift/driver.py`, `deobfuscator/lift/cfg.py`, `deobfuscator/lift/structuring.py`, `deobfuscator/lift/emit.py`): Builds the control-flow graph, dominator tree, and natural loop set per prototype. Structures all 65 prototypes into `if`/`while`/`for` — zero fallback pc-dispatch machines. The optimiser folds constants and single-assignment registers back into expressions, recovers `SELF` method calls, and eliminates dead stores. `names.py` assigns identifiers from first assignment context. 63 of 64 nested functions are inlined at their single call site.

7. **Behavioural Verification** (`deobfuscator/verify/`): Builds a clean reference VM from the extracted IR using only standard Lua constructs — no MoonSec dispatcher, no fused entries, no opaque predicates. Runs the original obfuscated script, the clean VM, and the lifted Lua all under the same sandboxed stub environment (no file, network, or process access), captures their effect traces, and diffs all three. A passing verification report means the lifted source and the clean VM produce identical behaviour to the original payload.

---

## MoonSec V2 Protection Layers

| Layer | What it does | How it's removed |
|---|---|---|
| Luau syntax | 244 compound assignments (`-=`, `+=`, `*=`) | Token-level rewrite (`luau_shim.py`) |
| Exotic-alphabet payload | 15 Unicode whitespace codepoints encode the binary payload | UTF-8 byte mapping, hex decode |
| Rolling-key record decoders | Six closures with shared state decode integers, doubles, strings | Python reimplementation from loader source |
| Fused dispatcher | 242-arm binary-search ladder with opaque predicate guards | Dispatcher parser strips search tree and guards |
| Chunked entry format | Fused per-instruction snippets + operand-only entries | Chunk walk partitions all 2228 entries exactly |
| Register VM | 65 prototypes, 138 opcodes, fused handler bodies | Primitive IR build + shape matching |
| Environment indirection | `\ddd`-escaped names, dead selector chains | Resolved statically during prototype extraction |

---

## Quick Start

**Requirements:** Python 3.8 or newer. No third-party packages — standard library only. For `--verify`, stock Lua 5.1 (`lua`) must be on your PATH.

```bash
# Decode, build IR, lift to source
python deobfuscator/deobfuscate.py

# Also run the three-way behavioural differential check
python deobfuscator/deobfuscate.py --verify

# View the deobfuscated output
cat out/deobfuscated/lifted.lua

# Read the decompilation coverage report
cat out/deobfuscated/REPORT.md

# Read the verification report
cat out/verify/REPORT.md
```

Output lands in `out/` (created on first run, fully regenerable):

| Output | Contents |
|---|---|
| `out/deobfuscated/lifted.lua` | Recovered Lua source (836 lines) |
| `out/deobfuscated/REPORT.md` | IR-to-source coverage, inline vs. kept functions |
| `out/dispatch/opcodes.txt` | Label → handler body, opaque predicates stripped |
| `out/ir/proto_NN.ilu` | Per-prototype primitive-op IR listings |
| `out/ir/index.json` | Machine-readable IR index |
| `out/verify/REPORT.md` | Three-way behavioural diff report |
| `out/recon/payload_overview.md` | What the payload is, host APIs it needs |
| `out/recon/decoder_notes.md` | Byte-level layer chain of the encoded payload |

---

## Running Individual Stages

```bash
# Step 1 — decode the payload (instrumented loader, payload never runs)
python deobfuscator/step1_dump.py

# Step 1 cross-check — independent Python decoder
python deobfuscator/decode_blob.py
python deobfuscator/compare_dumps.py     # structural diff: 65/65, 2228/2228 ✓

# Step 3 — parse dispatcher + join with instruction usage
python deobfuscator/dispatch.py
python deobfuscator/step3_opcodes.py

# IR build + structural checks
python deobfuscator/lift/build.py
python deobfuscator/lift/verify_structure.py   # reachability, dead records, targets
python deobfuscator/lift/check_regions.py      # emitted CFG vs IR CFG
python deobfuscator/lift/chunk_stats.py        # true dispatch frequency per label

# Independent IR consistency review
python deobfuscator/review/check1_calls.py
python deobfuscator/review/check2_globals.py
python deobfuscator/review/check3_constants.py
python deobfuscator/review/check4_registers.py
python deobfuscator/review/check5_frequencies.py

# Lift IR → structured Lua
python deobfuscator/lift/driver.py

# Behavioural verification (requires lua 5.1 on PATH)
python deobfuscator/verify/run_diff.py
```

---

## Project Layout

```
samples/
  sample.lua              MoonSec V2-protected input (read-only; never modified)

deobfuscator/
  deobfuscate.py          Pipeline driver — runs all stages end to end
  luau_shim.py            Luau → Lua 5.1 normalisation (compound assignments)
  luatok.py               Lua/Luau tokenizer shared by analysis passes
  step1_dump.py           Instrumented loader: decode payload, never run it
  decode_blob.py          Independent Python decoder (cross-check of step1)
  compare_dumps.py        Structural diff of the two decodes
  binread.py              Reader for the tagged binary dumps step1 produces
  dispatch.py             Parse the flattened dispatcher into case ranges
  step3_opcodes.py        Join case ranges with instruction usage → handler table
  dump_tree.py            Payload structure and constant review
  inspect.py              Readable views of the sample (out/recon/)
  scan_syntax.py          Syntax-level scan of the outer script
  view.py                 Quick payload viewer
  step2_shape.py          Exploration: snippet shape analysis (provenance)
  step4_primitives.py     Exploration: primitive matching (provenance)
  step5_fusion_check.py   Exploration: fusion model validation (provenance)
  step5b_chunking.py      Exploration: exact chunk-partition proof (provenance)
  step6_snippets.py       Exploration: snippet extraction (provenance)

  lift/
    SEMANTICS.md          IR op semantics contract — read this first
    ir.py                 IR model: snippet normalisation and chunking
    shapes.py             Snippet shape → primitive op mapping table
    patterns.py           Regex families for shapes that keys cannot group
    build.py              Build the IR (out/ir/) + coverage report
    verify_structure.py   Reachability, dead-record, target checks on the IR
    check_regions.py      Emitted CFG vs IR CFG (path language comparison)
    check_targets.py      Diagnostic for unresolved branch targets
    check_branch_forms.py Branch shape diagnostics
    check_no_globals.py   Accidental-global check on lifted output
    diag_cfg.py           CFG / dominator / loop dumper for diagnosis
    chunk_stats.py        True dispatch frequency per label
    list_shapes.py        Enumerate distinct snippet shapes
    driver.py             Lift the IR back to structured Lua
    cfg.py                CFG, dominators, loops, liveness (used by the lifter)
    structuring.py        Control-flow region recovery
    emit.py               Statement tree + register-machine lowering
    optimize.py           Statement-tree optimiser (folding, DCE, SELF recovery)
    inline.py             Function inlining at single call sites
    polish.py             Final readability passes
    names.py              Register naming from first-assignment context
    metrics.py            Readability metrics
    ir.py                 IR model (see above)
    tests_optimize.py     Unit tests for the optimiser

  review/                 Independent IR consistency checks
    ir_common.py          Shared IR loader for review scripts
    check1_calls.py       Call-site arity and return-slot checks
    check2_globals.py     Global read/write inventory
    check3_constants.py   Constant type and value distribution
    check4_registers.py   Register liveness and definition checks
    check5_frequencies.py Opcode frequency analysis
    probe_*.py            Targeted diagnostic probes

  verify/                 Clean-VM rebuild + three-way differential harness
    build_clean_vm.py     Rebuild a clean reference VM from the IR
    run_diff.py           Trace original + clean + lifted, diff all three
    _probe.py             Probe utilities
    lua/
      stub_env.lua        Sandbox environment (no io/os/require/debug)
      trace.lua           Effect/dispatch tracer
      run_original.lua    Driver for the original obfuscated script
      run_clean.lua       Driver for the clean reference VM
      run_lifted.lua      Driver for the lifted Lua source

  lua/
    serialize.lua         Lua-side serializer used by instrumentation

REPORT.md                 Layer breakdown, counts, and verification results
```

---

## License

MIT — see [LICENSE](LICENSE).
