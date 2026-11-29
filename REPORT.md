# MoonSec V2 sample — recovery report

Input: `samples/sample.lua`, 242574 bytes / 139022 chars (UTF-8),
SHA-256 `DBD81AC99DE8BDE87904217AE65CCB41094E9006393115828298FD7BA5AC4704`.
The file is never modified; every stage works on it read-only or on regenerable
copies under `work/`.

Goal of this work: not "make the file look readable", but establish what the
protected script actually executes, remove the obfuscation layers that can be
removed deterministically, and state clearly what is verified and what is not.

Reproduce everything with:

```
python deobfuscator/deobfuscate.py            # decode -> dispatcher -> IR -> source
python deobfuscator/deobfuscate.py --verify   # + behavioural differential check
```

## 1. What the sample turned out to be

A MoonSec V2-protected **Roblox client-side script** (an exploit hub UI for the
game *Timber*, place `6897226634`) — that identification comes from the payload's
own string constants (`"Timber - 6897226634"`, `MrJackTable`,
`IrisNotificationMrJack`, `game.ReplicatedStorage.Communication`, `FireServer`
actions `Upgrade` / `PermUpgrade` / `HitTree` / `CollectGem` / `Rebirth`,
`writefile("MrJack Settings/" .. client.UserId .. ".json")`). See
[payload overview](out/recon/payload_overview.md) and
[constant inventory](out/disassembly/constants.txt).

## 2. Layers, in the order they must be removed

| # | Layer | Evidence | Where it is documented |
|---|---|---|---|
| 1 | Luau source, not Lua 5.1 | 244 compound assignments: `a-= a` ×242, `d+= k`, `e*=-1`; `luac -p` rejects the raw file, accepts the shimmed one | `deobfuscator/luau_shim.py` |
| 2 | Obfuscated identifier alphabet | 15 exotic whitespace code points (U+00A0, U+2000–U+200B, U+202F, U+205F) used only inside string literals | [charset](out/recon/charset.txt), [mapped view](out/recon/mapped.lua) |
| 3 | Encoded payload literal | one literal at char offset 2414: `"..:::MoonSec::..` + 67166 chars; its **UTF-8 bytes** (169780) are 16 three-byte codes; the 169716-byte body tiles as 6×28286; digit pairs base 16 give a 28286-byte stream (sha256 `ee9eb0d7…`) | [decoder notes](out/recon/decoder_notes.md) |
| 4 | Six record decoders with a rolling key | 1/2/4-byte integers, 1-based bit fields, `math.ldexp` doubles, length-prefixed key-rolled strings | same |
| 5 | Prototype record format | 65 prototypes / 2228 entries; entry = `{label, operands…}`, 138 distinct labels | `out/unpacked/protos.bin` |
| 6 | Flattened dispatcher + opaque predicates | the interpreter is `while true do e=n[d]; r=e[1]; <242-arm binary-search ladder with `a-=a` opaque guards>`; every arm is a *fused* sequence of per-instruction snippets separated by `d=d+o;e=n[d];` | `out/dispatch/opcodes.txt`, `deobfuscator/dispatch.py` |
| 7 | Environment indirection | the tail `_msec({…}, {getfenv}, getfenv())` resolves 8 globals and 6 stdlib fields through `\ddd`-escaped names and dead selectors | [payload overview](out/recon/payload_overview.md) |

## 3. What was removed or lifted (with counts)

- **Payload decoded** — 65 prototypes, 2228 entries, 138 labels. Decoded twice by
  independent implementations: the instrumented loader (`step1_dump.py`, which
  swaps the loader's final `return L(Q(),{},R())()` for a dump so the payload never
  runs) and a from-scratch Python decoder written only from the loader's source
  text (`decode_blob.py`). The structural diff reports **65/65 prototypes and
  2228/2228 entries identical**, 0 differing entries.
- **Dispatcher resolved** — the ladder is parsed from tokens into 243 case bodies
  covering every label value 0..255 (one case is a 14-value fallback that the
  payload never uses); 138 labels are actually used. The binary-search tree,
  the `a-=a` opaque guards and the constant-identity checks are gone from the
  result; `out/dispatch/opcodes.txt` contains only the semantic handler bodies.
- **Fusion model established and validated** — an entry with a label heads a
  *chunk*: its handler is a concatenation of per-instruction snippets, and the
  following entries are operand carriers (their label field is 0 and is never
  dispatched). The chunk walk partitions **all 65 prototypes exactly**
  (2228 entries → 1162 chunks), `CLOSURE` consuming `1+upvalue-count` entries.
  `out/dispatch/label_usage.txt` reports true dispatch frequency per label
  (e.g. label 0 appears on 886 entries but is dispatched 7 times; its other 879
  occurrences are operand carriers).
- **Primitive IR built** — 2041 primitive ops over 1162 chunks,
  `out/ir/index.json` plus readable `out/ir/proto_NN.ilu`. Coverage: 0 unmatched
  snippets, 0 unresolved branch targets in either direction, 6 snippets kept
  verbatim (`RAW`, MoonSec's inert write-back into the instruction record).
  Semantics contract: [SEMANTICS.md](deobfuscator/lift/SEMANTICS.md).
- **Control flow checked** — `verify_structure.py`: 1865 of 2041 ops reachable
  from the prototype entry; all 176 unreachable ops are dead branch records
  (168 `JMP`, 4 `RETURN`, 2 `BOOL`, 2 `RETURN_MULTI`), i.e. exactly the entries a
  conditional arm skips over plus unreachable tails. No dangling or out-of-range
  target.
- **Source lifted** — `out/deobfuscated/lifted.lua`: **836 lines of ASCII Lua for
  2041 IR ops (0.21 statements per op), with no comments at all**, one main chunk
  plus the payload's 64 nested functions (63 of them inlined at their single call
  site, so UI callbacks appear where they are used). Control flow
  is fully recovered — **65 of 65 prototypes structured, 0 pc machines** — and
  values are folded, so a seven-statement register transcription such as
  `r1 = math.abs; r2 = string.split(r0, "_"); r1 = r1(r2[2])` becomes
  `r1 = math.abs(string.split(r0, "_")[2])`. Single-assignment registers are named
  after what they are first assigned (`abs`, `split`, …), multi-assignment slots
  keep `r<k>`, globals are bare names (`math.abs`, not `_ENV.math.abs`: 0 `_ENV.`
  uses left), and `luac -p` passes. Accounting: 2041 = statements + structured
  branches + folds + pruned dead records, 0 unaccounted. See
  [out/deobfuscated/REPORT.md](out/deobfuscated/REPORT.md).
- **Names** — registers are `v0, v1, …` (the VM's slot index), loop variables are
  `key14`/`val14`, single-assignment registers and parameters get the name of what
  they first hold or are stored into (`Berries`, `AuraFarm`, `arg`), and globals are
  bare (`math.abs`, not `_ENV.math.abs`: 0 `_ENV.` uses left).

- **Independent IR review** (`deobfuscator/review/`, report
  [ir_review.md](out/recon/ir_review.md)): chunk tiling, call arity, 626 branch
  targets, 64 closure descriptors, 746 string operands / 242 distinct constants,
  44/44 op-frequency expectations — all consistent. It found two encoding
  ambiguities (constant-first comparisons at 9 sites, `MUL` with a right-hand
  constant); neither corrupts the emitted source, and every op now carries its
  decoding snippet in `src` so the ambiguity is resolvable rather than silent.
  It also raised the distinct-global count to **40** (the 11 extras are reads the
  earlier from-entry listing could only bound from below).

## 4. Layer chain, concretely

```text
samples/sample.lua                          Luau source, 139022 chars
  luau_shim.py       244 compound assignments rewritten
    └── work/sample_lua51.lua               Lua 5.1 parseable, same semantics
  step1_dump.py      loader tail patched: decode, never execute
    └── out/unpacked/protos.bin             65 prototypes / 2228 entries
  decode_blob.py     independent decoder (from source text only)
    └── out/unpacked/protos_independent.bin  identical structure (verified)
  dispatch.py        token-level parse of the flattened ladder
    └── out/dispatch/cases.json             243 case bodies -> label values
  step3_opcodes.py   join with entry usage, resolve field slots
    └── out/dispatch/opcodes.json/.txt      label -> verbatim handler body
  lift/build.py      chunk walk + snippet shape table + pc resolution
    └── out/ir/index.json, out/ir/proto_NN.ilu   2041 primitive ops
  lift/driver.py  CFG + region recovery + emitter
    └── out/deobfuscated/lifted.lua   structured Lua source
  verify/run_diff.py original vs rebuilt clean VM vs lifted source, one sandbox
    └── out/verify/REPORT.md                behavioural comparison (3 ways)
```

## 5. Validation — what actually ran

| Check | Result |
|---|---|
| Independent re-decode of the payload vs. loader dump | 65/65 prototypes, 2228/2228 entries identical (`deobfuscator/compare_dumps.py`) |
| Chunk walk partitions every prototype | 65/65 exact (`deobfuscator/step5b_chunking.py`) |
| Snippet coverage by the shape table | 2041/2041 ops classified, 0 unmatched (`deobfuscator/lift/build.py`) |
| Branch targets land on chunk heads | 0 bad targets, 0 bad fall-throughs, both branch directions |
| Reachability / dead code | 1865 reachable, 176 dead records, no structural problems (`deobfuscator/lift/verify_structure.py`) |
| Ground truth of the decoder's layer chain | 30/30 prelude constants re-evaluated in Lua 5.1 (`decode_blob.py --verify-constants`) |
| Reproducibility | both decoders produce byte-identical output across reruns (`protos.bin` sha256 `4b76032d…d190`, `protos_independent.bin` sha256 `fdd40f8a…8185`; they differ only in the loader's diagnostics field) |
| True dispatch frequency per label | `out/dispatch/label_usage.txt` (1162 dispatches over 136 labels; e.g. label 0: 886 entries, 7 dispatches) |
| Lifted source parses | `luac -p out/deobfuscated/lifted.lua` → PASS (exit 0) |
| Readability metrics | `deobfuscator/lift/metrics.py`: 836 lines, 428 statements for 2041 IR ops, 0 `_ENV.` uses, 0 pc-machine regions |
| Recovered control flow == IR control flow | `deobfuscator/lift/check_regions.py`: for every prototype the emitted statement tree accepts **exactly** the CFG's block-sequence paths (block sequences enumerated up to 10 blocks, every condition treated as free) — 65/65 identical, 0 mismatched. This is a stronger structural check than the effect trace: it covers paths the sandbox never drives |
| No accidental globals | `deobfuscator/lift/check_no_globals.py` → every assignment targets a name its function declares (this check caught a real rename bug during the work) |
| Behavioural equivalence: original VM vs rebuilt clean VM | **byte-identical event traces** — 1058 dispatches, 1181 events, 429 distinct chunks, 46/65 prototypes, 81/138 labels, 119 host calls, identical global reads/writes and final result (`out/verify/REPORT.md`) |
| Behavioural equivalence: original vs lifted source | **the payload's own execution stream is identical**: 30 effect events (global writes, host-surface calls, contained callback errors) in the same order with the same argument shapes, and the same final result. This check found and drove the fix of three real lift defects (an arm clobbering a register with `false`, a guard testing a shadowed register that wrote `nil` through an upvalue, and one-operand `SELF` calls receiving a phantom argument) |

Caveat on the last row, stated precisely: the harness runs two phases — phase 1
is the payload's own execution, phase 2 is a coverage probe that invokes each of
the 46 registered closures once. The lifted source cannot run phase 2 (there is no
dispatch budget to contain a looping closure), so the two sides are compared on
phase 1, where the effect streams match event for event. The *global read
counts* are therefore not comparable across the two sides (the original's read
histogram covers both phases, the lifted one only phase 1); that is a limitation
of the comparison, not a demonstrated difference.

The first four checks are *independent*: the decoder cross-check does not reuse
the loader, the chunk partition is an exact arithmetic property, and the branch
targets come from the payload's own data, not from the analysis code.

## 6. What remains unknown or unverified

- **The lifted source is a reconstruction, not the author's file.** It is derived
  from a register machine after devirtualisation; register names, expression
  shapes and variable scoping are recovered, not original.
- **No runtime of the original script was available.** The payload targets Roblox
  plus an executor (`writefile`, `readfile`, `loadstring`, `game:HttpGet`); the
  behavioural check therefore runs both the original VM and the rebuilt VM inside
  one stub environment and compares traces. That proves the devirtualised payload
  behaves like the protected one *in that environment*, not that it behaves like
  the script inside Roblox.
- **`LooP` / `ForLooP` are read and called but never written by the payload**
  (11 + 2 references): they must be injected by whatever environment the script
  was written for. In the stub environment these calls hit the permissive stub.
- **Two remote `loadstring(game:HttpGet(...))` fetches and an error-prompt rewrite
  with a `kick` path** exist in the payload but were never fetched or executed.
- **Six `RAW` ops** (MoonSec's instruction-record write-back) are preserved
  verbatim rather than modelled; they are inert, and the structural check keeps
  them visible instead of dropping them.

## 7. Artifacts

```
samples/sample.lua                   the immutable input
deobfuscator/                        the tool (see deobfuscator/README.md)
out/recon/                           readable views, charset, decoder notes, payload overview
out/unpacked/                        decoded payload (loader + independent decode)
out/dispatch/                        dispatcher cases, label -> handler table, chunk statistics
out/ir/                              primitive-op IR per prototype + semantics-facing listings
out/deobfuscated/                    lifted Lua source + coverage report
out/verify/                          traces and the behavioural comparison
out/disassembly/                     entry listing and constant inventory
work/                                regenerable intermediates (shimmed sample, patched loader)
```
