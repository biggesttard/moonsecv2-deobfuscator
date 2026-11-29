# MoonSec V2 deobfuscator

Deterministic pipeline that turns a MoonSec V2-protected Lua/Luau script into an
auditable description of what it actually executes: the decoded prototype tree,
the flattened dispatcher resolved into a label → handler table, and a
primitive-op IR per prototype from which readable Lua is lifted.

Input is never modified. Everything under `out/` is generated and regenerable.

```
python deobfuscator/deobfuscate.py            # decode -> dispatch -> IR -> source
python deobfuscator/deobfuscate.py --verify   # + behavioural differential check
```

## Layout

```
samples/sample.lua        the protected input (immutable)
deobfuscator/             this tool
  deobfuscate.py          pipeline driver
  luau_shim.py            Luau -> Lua 5.1 normalisation (compound assignment)
  luatok.py               Lua/Luau tokenizer shared by the analysis passes
  inspect.py              readable views of the sample (out/recon)
  step1_dump.py           instrumented loader: decode the payload, never run it
  decode_blob.py          independent decoder (cross-check of step1_dump)
  compare_dumps.py        structural diff of the two decodes
  binread.py              reader for the tagged binary dumps
  dispatch.py             parse the flattened dispatcher into case ranges
  step3_opcodes.py        join cases with instruction usage -> handler table
  dump_tree.py            payload structure/constant review
  lift/ir.py              IR model: snippet normalisation, chunking
  lift/shapes.py          snippet shape -> primitive op table
  lift/patterns.py        regex families for shapes that keys cannot group
  lift/build.py           build the IR (out/ir) + coverage report
  lift/verify_structure.py reachability / dead-record / target checks on the IR
  lift/check_regions.py  emitted control flow vs IR control flow (path languages)
  lift/diag_cfg.py        CFG / dominator / loop dumper for diagnosis
  lift/chunk_stats.py     true dispatch frequency per label
  lift/check_targets.py   diagnostic for unresolved branch targets
  lift/driver.py       lift the IR back to structured Lua
  lift/optimize.py        statement-tree optimiser (folding, DCE, SELF recovery)
  lift/names.py           register naming from first assignment
  lift/metrics.py         readability metrics
  lift/check_no_globals.py   accidental-global check
  lift/cfg.py             CFG, dominators, loops, liveness (used by the lifter)
  lift/structuring.py       control-flow region recovery
  lift/emit.py            statement tree + register-machine lowering
  lift/SEMANTICS.md       IR semantics contract (read this first)
  review/                 independent consistency checks on the IR
  verify/                 clean-VM rebuild + three-way differential harness
    lua/stub_env.lua      sandbox environment (no io/os/require/debug)
    lua/trace.lua         effect/dispatch tracer
    lua/run_{original,clean,lifted}.lua
  lua/serialize.lua       Lua-side serializer used by the instrumentation
  verify/                 clean-VM rebuild + differential tracing
  lua/serialize.lua       Lua-side serializer used by the instrumentation
out/                      generated artifacts (see below)
work/                     regenerable intermediates (patched loader copies)
```

## What the sample turned out to be

Offsets below are character offsets into `samples/sample.lua` (139022 chars,
242574 bytes UTF-8); `out/recon/view.txt` is a line-oriented view of the same
offsets with the payload literal elided.

1. **Header + Luau syntax.** `_, Protected_by_MoonSecV2, Discord = 'discord.gg/…'`
   at offset 0. The body uses Luau compound assignment (`a-= a` 242x, `d+= k`,
   `e*=-1`) and is otherwise Lua 5.1; `luau_shim.py` rewrites those 244 sites so
   stock Lua 5.1 can parse it.
2. **Exotic-alphabet payload.** A single string literal starting at offset 2414:
   `"..:::MoonSec::..` followed by ~67k characters drawn from 15 exotic
   whitespace code points (U+00A0, U+2000–U+200B, U+202F, U+205F). See
   `out/recon/decoder_notes.md` for the byte-level alphabet transform (the
   literal's UTF-8 **bytes**, 16 three-byte codes, digit pairs, base 16).
3. **Decoder closures** at offset ~69581: six closures sharing one rolling key
   produce 1/2/4-byte integers, bit fields, IEEE-754 doubles and length-prefixed
   key-rolled strings.
4. **Prototype reader** `Q()` at ~70781: builds the payload's prototype tree
   (`{entries, children, param-count, …}`), 65 prototypes / 2228 entries.
5. **Interpreter** `L(...)` at ~72181: a register VM with a flattened,
   opaque-predicate dispatcher ladder (`while … >= r do a-=a …`) over 242 label
   cases, each a *fused* sequence of per-instruction snippets separated by
   `d=d+o;e=n[d];`.
6. **Environment plumbing** in the tail: the `_msec({…}, {getfenv}, getfenv())`
   call resolves 8 globals + 6 stdlib fields (`string.sub/byte/char`,
   `table.concat/insert/unpack`, `math.ldexp`, `select`, `tonumber`,
   `setmetatable`, `getfenv`).

## Pipeline stages and their outputs

| stage | command | artifact |
|---|---|---|
| decode | `python deobfuscator/step1_dump.py` | `out/unpacked/protos.bin` |
| cross-check | `python deobfuscator/decode_blob.py` + `compare_dumps.py` | `out/unpacked/protos_independent.bin`, `out/recon/decoder_notes.md` |
| dispatcher | `python deobfuscator/dispatch.py` + `step3_opcodes.py` | `out/dispatch/cases.json`, `opcodes.json/.txt` |
| IR | `python deobfuscator/lift/build.py` (+ `verify_structure.py`, `chunk_stats.py`) | `out/ir/index.json`, `out/ir/proto_NN.ilu` |
| review | `python deobfuscator/review/check*.py` | `out/recon/ir_review.md` |
| source | `python deobfuscator/lift/driver.py` | `out/deobfuscated/lifted.lua` |
| behaviour | `python deobfuscator/verify/run_diff.py` | `out/verify/REPORT.md`, three trace logs |

Exploration scripts kept for provenance (superseded by the stages above):
`step2_shape.py`, `step4_primitives.py`, `step5_fusion_check.py`,
`step5b_chunking.py` (the exact chunk-partition proof), `step6_snippets.py`,
`scan_syntax.py`, `lift/list_shapes.py`, `lift/check_branch_forms.py`.

## Reading the artifacts

- `out/dispatch/opcodes.txt` — every label the payload uses, its use count and
  the verbatim handler body extracted from the dispatcher (opaque predicates and
  the binary-search ladder are gone; only the semantic bodies remain).
- `out/ir/proto_NN.ilu` — the payload as primitive ops:
  `index @entry_pc label OP operands…`, with branch targets already resolved to
  IR indices. `deobfuscator/lift/SEMANTICS.md` defines each op.
- `out/deobfuscated/` — lifted Lua source plus a coverage report.
- `out/verify/` — traces of the original VM and of a clean rebuilt VM running
  the same payload under the same stub environment, and the diff report.

## Toolchain notes

- Stock Lua 5.1 (`lua.exe`, `luac.exe`) is required for the instrumentation and
  for syntax-checking lifted source. The workspace path here is not ASCII, and
  Lua 5.1 cannot open such absolute paths, so all Lua invocations use relative
  paths with the workspace root as the working directory.
- The payload itself is **never** executed outside the sandboxed verification
  stage, and that sandbox exposes no file, process or network APIs.
