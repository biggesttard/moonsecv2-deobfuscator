-- Differential-run harness B: the CLEAN re-implementation over protos.lua.
--
-- Same sandbox, same step budget, same probe and the same log format as
-- run_original.lua.  Before the payload starts, the environment is brought to
-- the state the original leaves it in at payload entry:
--   * the sample's own first statement (_, Protected_by_MoonSecV2, Discord = ...)
--     is executed from out/verify/preamble.lua, the text cut out of the sample;
--   * `_msec`, which the loader binds to itself, is installed as the same kind
--     of inert stub the payload would get for any unknown name.
-- Neither step is logged: on the original side both happen before the first
-- dispatch.

local MAX_STEPS = tonumber(os.getenv("VERIFY_MAX_STEPS") or "") or 2000000
local MAX_LOG = tonumber(os.getenv("VERIFY_MAX_LOG") or "") or 400000
local SLICE = tonumber(os.getenv("VERIFY_SLICE") or "") or 20000
local STUB_TYPE = os.getenv("VERIFY_STUB_TYPE") or "table"
local LOG_PATH = os.getenv("VERIFY_LOG") or "out/verify/trace_clean.log"

local trace = dofile("deobfuscator/verify/lua/trace.lua")
local build_env = dofile("deobfuscator/verify/lua/stub_env.lua")
local clean = dofile("out/verify/clean_vm.lua")
local protos = dofile("out/verify/protos.lua")

local log = trace{
  path = LOG_PATH,
  max_steps = MAX_STEPS,
  max_log = MAX_LOG,
}

local env, store, stub_for, callbacks = build_env(log.bus, { stub_type = STUB_TYPE })

local pre = assert(loadfile("out/verify/preamble.lua"))
setfenv(pre, env)
pre()
store._msec = env._msec

clean.set_trace(log.dispatch)
local fn = clean.L(protos.root, {}, env)

local ok, err = pcall(fn)

local probes = 0
log.mark("phase2")
for _, cb in ipairs(callbacks) do
  probes = probes + 1
  log.slice(SLICE)
  local sok, serr = pcall(cb.f, stub_for("probeArg"))
  if not sok then log.bus.callback_error("probe:" .. cb.where, serr) end
end

log.finish(ok, err)

-- Diagnostics (stdout only, not part of the compared trace): map the first-seen
-- prototype ids back to tree paths.  The ids are assigned in execution order,
-- which is the same on the original side, so this labelling is valid for both.
do
  local by_table, all_paths = {}, {}
  local function walk(proto, path)
    by_table[proto[1]] = path
    all_paths[#all_paths + 1] = path
    for k, kid in pairs(proto[2] or {}) do
      walk(kid, path .. "[" .. tostring(k) .. "]")
    end
  end
  walk(protos.root, "[]")
  local entered = {}
  local tables = log.proto_tables()
  for id = 1, #tables do
    local path = by_table[tables[id]] or "?"
    entered[path] = true
    io.stderr:write(string.format("PROTO %2d %s\n", id, path))
  end
  local missing = {}
  for _, path in ipairs(all_paths) do
    if not entered[path] then missing[#missing + 1] = path end
  end
  table.sort(missing)
  io.stderr:write("NOT_ENTERED " .. tostring(#missing) .. " " .. table.concat(missing, " ") .. "\n")
end

local s = log.stats()
print(string.format(
  "clean:    steps=%d halted=%s logged=%d chunks=%d labels=%d protos=%d host_calls=%d "
  .. "reads=%d writes=%d cb_errors=%d probes=%d ok=%s hash=%s",
  s.steps, tostring(s.halted), s.lines, s.chunks, s.labels, s.protos, s.calls,
  s.read_names, s.write_names, s.cb_errors, probes, tostring(ok), s.hash))
if not ok then print("clean error: " .. tostring(err)) end
