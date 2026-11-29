# MoonSec V2 payload IR — semantics contract

Derived from the obfuscated loader's own handler code (see `out/dispatch/opcodes.txt`
for the verbatim snippets and `out/ir/*.ilu` for the resulting listings). Terms:

- `l` — register array of the current prototype (integer indices, 0-based).
- `e` — the instruction record being executed (fields 1=dispatch label, 2..4=operands).
- `d` — program counter, an index into the prototype's *entry* array (`n`).
- `C` — the environment table (globals). `S` — the prototype's upvalue array.
- `A` — the prototype's child list; `L(child, upvalues, env)` builds a closure.
- `top` — the highest used register (the VM keeps it in `j`).

## Chunked entries

A prototype's entry array is chunked: an entry whose field 1 selects a fused
handler, followed by the operand-only entries that handler consumes (their field
1 is 0 and is never dispatched). The dispatcher increments the pc by one after
each arm, so a stored branch target `T` resumes at entry `T+1`; a taken/not-taken
arm that does `d=d+k` skips exactly one entry, i.e. resumes at `chunk_start+span+1`.

## Ops

| IR op | Original snippet | Meaning |
|---|---|---|
| `MOVE A B` | `l[A]=l[B]` | register copy |
| `LOADK A K` | `l[A]=e[3]` | load an inline constant (string/number/bool) |
| `BOOL A K` | `l[A]=(e[3]~=0)` | load a boolean from a number |
| `BOOL_SKIP A K` | `l[A]=(e[3]~=0);d=d+k` | load boolean and skip the next entry (comparison result form) |
| `NEWTABLE A` | `l[A]={}` | fresh table |
| `GETFIELD A B K` | `l[A]=l[B][e[4]]` | table index with a constant key |
| `GETIDX A B C` | `l[A]=l[B][l[C]]` | table index with a register key |
| `SETFIELD A K C` | `l[A][e[3]]=l[C]` | store with a constant key |
| `SETFIELDK A K K` | `l[A][e[3]]=e[4]` | store a constant value under a constant key |
| `SETIDX A B C` | `l[A][l[B]]=l[C]` | store with a register key |
| `SETIDXK A B K` | `l[A][l[B]]=e[4]` | store a constant under a register key |
| `GETGLOBAL A K` | `l[A]=C[e[3]]` | global read (name is the constant) |
| `SETGLOBAL K A` | `C[e[3]]=l[A]` | global write |
| `GETUPVAL A N` | `l[A]=S[e[3]]` | upvalue read |
| `SETUPVAL N A` | `S[e[3]]=l[A]` | upvalue write |
| `SELF A B K` | `l[A+1]=l[B]; l[A]=l[B][e[4]]` | method call setup |
| `CALL A TOP RET` | `l[A]=l[A](unpack(l,A+1,TOP))` | call; `RET`=1 keeps one result in `l[A]`, 0 discards, -1 leaves all results on the register stack |
| `CALLTOP A RET` | `...unpack(l,A+1,top)` | call whose argument list ends at the current `top` |
| `CALLFIXED A LAST` | results spilled into `l[A..LAST]` | call with an explicit result window |
| `TAILCALL A TOP` | `return l[A](...)` | tail call |
| `RETURN N A…` | `return …` | return values; `N`=0 returns nothing, `RETURN_MULTI A` returns `unpack(l,A,top)` |
| `JMP T` | `d=e[3]` | unconditional jump |
| `BF_*` / `BT_*` | `if … then d=d+o else d=e[3]` (or mirrored) | conditional branch. `BF_x` jumps when the condition is **false**, `BT_x` when **true**. Args: operands, then taken target, then fall-through target. |
| `CLOSURE A P` + `upvalues` | `l[A]=L(child,…)` | build a closure over child prototype `P`; each descriptor is `("REG", reg)` or `("UPVAL", idx)` |
| `CLOSEUPVAL A` | upvalue-close loop | close open upvalues at register >= A |
| `CLOSE A B` | `for e=A,B do l[e]=nil end` | clear a register range |
| `CONCAT A B C` | `l[A]=l[B]..l[B+1]..…l[C]` | string concatenation over a register range |
| `FORLOOP A T` | `l[A]=l[A]+step; if cond then d=… ` | numeric-for step/test, jumps to the loop body while the loop continues |
| `TFORCALL A T C` | iterator call + first-result test | generic-for call; jumps to `T` while the iterator yields a value |
| `ADD/SUB/MUL/DIV/MOD/POW(_K) A B C` | `l[A]=l[B] op l[C]` | arithmetic; `_K` variants take the right operand from a constant, `MULK` takes the left |
| `NOT A B`, `LEN A B` | `l[A]=(not l[B])`, `l[A]=#l[B]` | unary ops |
| `RAW` | — | snippet kept verbatim (MoonSec's inert write-back into the instruction record); must be preserved, not silently dropped |

## Behavioural notes

- Boolean tests test Lua truthiness (`nil`/`false` are false), not `~= 0`.
- Comparison branches use the payload's own comparison of a register against a
  register or an inline constant; the original falls through on the *false* arm
  for `BF_*` and on the *true* arm for `BT_*` — the IR records both targets.
- `CALL` with `RET=-1` leaves results in `l[A..top]`; the following ops consume
  them (this is how multi-value returns are passed around).
- Registers are not typed; the same slot may hold nil, a number, a string, a
  table, or a closure at different program points.

## Encoding quirks (check `src` when in doubt)

Every op in `out/ir/index.json` carries `src`, the canonical snippet it was
decoded from, so any consumer can resolve the cases below without guessing. An
independent review (`out/recon/ir_review.md`) found these forms ambiguous in the
op name alone:

- **Comparison operand order.** The `_K` comparison ops bind a register and a
  constant, but the payload has both orders: `if(l[A] < K)` and `if(K < l[A])`.
  The latter appears at 9 sites (e.g. proto 12 op 113/119, proto 4 op 12,
  proto 15 op 199/206, proto 35 op 11, proto 40 op 23, proto 57 op 15,
  proto 63 op 28) and its args are `[constant, register, taken, fall]`. Read `src`
  to tell them apart; the constant/register slots are otherwise indistinguishable
  when both happen to be valid slots for the other role.
- **`MUL` vs `MULK`.** `MULK` is the constant-first form (`l[A] = K * l[B]`);
  `MUL` with a constant in the third slot is the right-hand-constant form
  (`l[A] = l[B] * K`, e.g. proto 25 ops 5/15/25).
- **`RETURN` has two shapes.** `[0]` returns nothing; `[register, 1]` returns one
  value (`do return l[e[2]]end`). `RETURN_MULTI A` returns `unpack(l, A, top)`.
- **Extra operands.** `CLOSURE` also carries the upvalue count (field 4),
  `FORLOOP` and `TFORCALL` carry their trailing field, and `CALLFIXED`'s result
  window is field 4, not field 3.
- **`CALL` window placeholder.** Handlers that take their argument list from a
  register range record the window field; the `()`/`(l[A+1])`/`to top` forms
  carry a `0` placeholder for it. `CALLTOP` means "arguments end at the current
  top register".
- `BOOL_SKIP` always skips one entry (`skip: 1`), so its successor is `i+2`.
