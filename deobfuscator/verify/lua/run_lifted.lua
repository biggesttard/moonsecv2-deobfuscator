-- Differential-run harness C: the LIFTED source, in the same stub sandbox.
--
-- out/deobfuscated/lifted.lua (deobfuscator/lift/driver.py) is the whole
-- payload as one chunk: every prototype became a `local function f_<id>`, the
-- main chunk's body sits at the bottom, registers are locals and globals go
-- through `local _ENV = _G`.  There is no interpreter and therefore no dispatch
-- trace: only the *effects* can be compared with the original run -- global
-- reads and writes, host-surface calls (with argument shapes), contained
-- callback failures and the final result.
--
-- The chunk is loaded with `loadfile` (relative path: Lua 5.1 cannot open this
-- workspace's non-ASCII absolute path) and its environment is a fresh instance
-- of the same stub sandbox, with `_G` pointing at that environment so the
-- emitted `local _ENV = _G` resolves to the sandbox and not to the real globals.
--
-- The phase-2 coverage probe is *not* run here: it exists to reach closures the
-- VM never dispatches, and without a dispatch counter there is no budget slice
-- to contain a looping closure.  The comparison therefore cuts both streams at
-- the `P phase2` marker and compares phase 1, the payload's own execution.
-- A count hook bounds a runaway loop.

local MAX_LOG = tonumber(os.getenv("VERIFY_MAX_LOG") or "") or 400000
local STUB_TYPE = os.getenv("VERIFY_STUB_TYPE") or "table"
local INSN_BUDGET = tonumber(os.getenv("VERIFY_INSN_BUDGET") or "") or 200000000
local LOG_PATH = os.getenv("VERIFY_LOG") or "out/verify/trace_lifted.log"

local trace = dofile("deobfuscator/verify/lua/trace.lua")
local build_env = dofile("deobfuscator/verify/lua/stub_env.lua")

local log = trace{ path = LOG_PATH, max_steps = math.huge, max_log = MAX_LOG }

local env, store = build_env(log.bus, { stub_type = STUB_TYPE })

-- The payload's own first statement, executed exactly as on the other two sides.
local pre = assert(loadfile("out/verify/preamble.lua"))
setfenv(pre, env)
pre()
store._msec = env._msec
-- The lifted chunk's `local _ENV = _G` has to land on the sandbox.
store._G = env

log.arm()

debug.sethook(function() error("lifted run: instruction budget exceeded") end, "", INSN_BUDGET)
local chunk = assert(loadfile("out/deobfuscated/lifted.lua"))
setfenv(chunk, env)
local ok, err = pcall(chunk)
debug.sethook()

log.finish(ok, err)

local s = log.stats()
print(string.format(
  "lifted:   steps=%d halted=%s logged=%d chunks=%d labels=%d protos=%d host_calls=%d "
  .. "reads=%d writes=%d cb_errors=%d ok=%s hash=%s",
  s.steps, tostring(s.halted), s.lines, s.chunks, s.labels, s.protos, s.calls,
  s.read_names, s.write_names, s.cb_errors, tostring(ok), s.hash))
if not ok then print("lifted error: " .. tostring(err)) end
