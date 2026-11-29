-- Differential-run harness A: the ORIGINAL protected loader, payload executed.
--
-- Phase 1 runs work/verify_sample_traced.lua (work/sample_lua51.lua plus one
-- injected trace hook at the dispatch loop head) inside the stub sandbox from
-- stub_env.lua, so the payload executes from its own entry point.
--
-- Phase 2 is a coverage probe: every closure the payload handed to the sandbox
-- (Connect, task.spawn, LooP, the UI library's toggle/page callbacks) is invoked
-- once, each with its own dispatch budget slice, so the event-driven code that a
-- single run never reaches is exercised too.  It is the same probe on both
-- sides, with the same closures in the same registration order.
--
-- The file handle, the step budget and the whole host surface stay in this
-- chunk; the sandbox gets nothing but the `log.dispatch` closure as an upvalue
-- of the traced chunk (not as a global, so the payload cannot see it).
--
-- Lua 5.1 cannot open this workspace's non-ASCII path, so every path here is
-- relative and the process is started with the workspace root as its cwd.

local MAX_STEPS = tonumber(os.getenv("VERIFY_MAX_STEPS") or "") or 2000000
local MAX_LOG = tonumber(os.getenv("VERIFY_MAX_LOG") or "") or 400000
local SLICE = tonumber(os.getenv("VERIFY_SLICE") or "") or 20000
local STUB_TYPE = os.getenv("VERIFY_STUB_TYPE") or "table"
local LOG_PATH = os.getenv("VERIFY_LOG") or "out/verify/trace_original.log"

local trace = dofile("deobfuscator/verify/lua/trace.lua")
local build_env = dofile("deobfuscator/verify/lua/stub_env.lua")

local log = trace{
  path = LOG_PATH,
  max_steps = MAX_STEPS,
  max_log = MAX_LOG,
}

local env, store, stub_for, callbacks = build_env(log.bus, { stub_type = STUB_TYPE })

local chunk = assert(loadfile("work/verify_sample_traced.lua"))
setfenv(chunk, env)

local ok, err = pcall(chunk, log.dispatch)

local probes, probed = 0, 0
log.mark("phase2")
for _, cb in ipairs(callbacks) do
  probes = probes + 1
  log.slice(SLICE)
  probed = probed + 1
  local sok, serr = pcall(cb.f, stub_for("probeArg"))
  if not sok then log.bus.callback_error("probe:" .. cb.where, serr) end
end

log.finish(ok, err)

local s = log.stats()
print(string.format(
  "original: steps=%d halted=%s logged=%d chunks=%d labels=%d protos=%d host_calls=%d "
  .. "reads=%d writes=%d cb_errors=%d probes=%d ok=%s hash=%s",
  s.steps, tostring(s.halted), s.lines, s.chunks, s.labels, s.protos, s.calls,
  s.read_names, s.write_names, s.cb_errors, probes, tostring(ok), s.hash))
if not ok then print("original error: " .. tostring(err)) end
