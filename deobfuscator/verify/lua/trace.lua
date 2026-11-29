-- Trace recorder for the differential run.  Owned by the harness, never part of
-- the sandbox: it holds the file handle and is passed in as an upvalue, so the
-- payload has no way to reach it (the sandbox `getfenv` returns the sandbox
-- table for every argument, and `debug` is not provided at all).
--
-- One line per event, tab separated:
--   D <label> <pc>        a VM dispatch
--   W <name> <luatype>    a global write
--   C <name>              a call into the stubbed host surface (first N only)
--   X <where>             a sandbox callback raised (contained, first N only)
-- followed by a deterministic summary block.
--
-- Every dispatch also feeds a full-stream fingerprint and two histograms, which
-- are recorded for the *whole* run (not capped by the log limit):
--   * hash        : two independent polynomial hashes over (label, pc) pairs
--   * by_label    : dispatches per label
--   * by_event    : dispatches per distinct (label, pc) pair -- i.e. how many
--                   distinct instruction chunks were executed
-- Reads are not written inline (there are far too many); they are aggregated per
-- name with a count and the order index of the first read.  `order` counts every
-- logged event, so it is comparable between the two runs.

return function(opts)
  local f = assert(io.open(opts.path, "w"))
  local max_steps = opts.max_steps or 500000
  local max_log = opts.max_log or 400000
  local max_host_calls = opts.max_host_calls or 800
  local max_callback_errors = opts.max_callback_errors or 200

  local buf, nbuf = {}, 0
  local emitted, steps, order = 0, 0, 0
  local halted = false
  local armed = false
  local reads, nreads = {}, 0
  local writes, nwrites = {}, 0
  local calls = 0
  local call_shapes, nshapes = {}, 0
  local cb_errors, ncb = {}, 0
  local by_label, by_event = {}, {}
  local nlabels, nevents = 0, 0
  local h1, h2 = 17, 31
  local proto_ids, nprotos = {}, 0
  local proto_by_id = {}
  local slice_stop, slice_halts = math.huge, 0

  -- Stable id per prototype (the interpreter's entry array `n`), assigned in
  -- first-encounter order: both runs reach the same prototypes in the same
  -- order, so the ids are comparable and the trace says which prototype a
  -- dispatch belongs to.
  local function proto_id(n)
    if type(n) ~= "table" then return 0 end
    local id = proto_ids[n]
    if id then return id end
    nprotos = nprotos + 1
    proto_ids[n] = nprotos
    proto_by_id[nprotos] = n
    return nprotos
  end

  -- Diagnostics only (not part of the compared log): the entry arrays in id
  -- order, so a harness can map ids back to prototype paths.
  local function proto_tables() return proto_by_id end

  local function flush()
    if nbuf > 0 then
      f:write(table.concat(buf, "\n"))
      f:write("\n")
      for i = 1, nbuf do buf[i] = nil end
      nbuf = 0
    end
  end

  local function emit(line)
    if emitted >= max_log then return end
    emitted = emitted + 1
    nbuf = nbuf + 1
    buf[nbuf] = line
    if nbuf >= 2048 then flush() end
  end

  -- `file:line: message` -> message, no pointer addresses and no local-variable
  -- names, so runs of *different* implementations (the lifted source names its
  -- temporaries r0, r1, ...) stay comparable even though they raise from
  -- different files and different code.
  local function normalise(msg)
    msg = tostring(msg)
    msg = msg:gsub("^[^\n]-%.lua:%d+:%s*", "")
    msg = msg:gsub("0x%x+", "0xADDR")
    msg = msg:gsub("local '[^']*'", "local '?'")
    return msg
  end

  local function shape(...)
    local n = select("#", ...)
    if n == 0 then return "-" end
    local parts = {}
    for i = 1, math.min(n, 4) do parts[i] = type((select(i, ...))) end
    return table.concat(parts, ",")
  end

  local log = {}

  log.dispatch = function(label, pc, n)
    steps = steps + 1
    if steps > max_steps then
      halted = true
      return true
    end
    if steps > slice_stop then
      slice_halts = slice_halts + 1
      return true
    end
    armed = true
    order = order + 1
    local pid = proto_id(n)
    if type(label) == "number" and type(pc) == "number" then
      h1 = (h1 * 1000003 + label + pid * 7919) % 4294967296
      h2 = (h2 * 1000033 + pc + pid * 104729) % 4294967296
      local lk = label
      local lv = by_label[lk]
      if lv then by_label[lk] = lv + 1 else by_label[lk] = 1; nlabels = nlabels + 1 end
      local ek = pid * 10000000 + label * 100000 + pc
      if by_event[ek] then
        by_event[ek] = by_event[ek] + 1
      else
        by_event[ek] = 1
        nevents = nevents + 1
      end
      if emitted < max_log then emit(string.format("D\t%d\t%d\t%d", pid, label, pc)) end
    else
      if emitted < max_log then
        emit("D\t" .. tostring(pid) .. "\t" .. tostring(label) .. "\t" .. tostring(pc))
      end
    end
    return false
  end

  log.bus = {}

  log.bus.read = function(name)
    if not armed then return end
    order = order + 1
    local key = tostring(name)
    local r = reads[key]
    if r then
      r.n = r.n + 1
    else
      reads[key] = { n = 1, first = order }
      nreads = nreads + 1
    end
  end

  log.bus.write = function(name, vtype)
    if not armed then return end
    order = order + 1
    local key = tostring(name)
    emit("W\t" .. key .. "\t" .. tostring(vtype))
    local w = writes[key]
    if w then
      w.n = w.n + 1
      w.last = vtype
    else
      writes[key] = { n = 1, first = order, last = vtype }
      nwrites = nwrites + 1
    end
  end

  log.bus.call = function(name, ...)
    if not armed then return end
    order = order + 1
    calls = calls + 1
    local sh = shape(...)
    local key = tostring(name) .. "\t" .. sh
    local c = call_shapes[key]
    if c then call_shapes[key] = c + 1 else call_shapes[key] = 1; nshapes = nshapes + 1 end
    if calls <= max_host_calls then emit("C\t" .. key) end
  end

  -- Phase marker: lets a comparison cut the stream at a known point (the
  -- dispatch-based runs have a phase-2 coverage probe; the lifted source does
  -- not run it, so its effects are compared against phase 1).
  log.mark = function(name)
    order = order + 1
    emit("P\t" .. tostring(name))
  end

  -- The dispatch-based runs arm the log automatically at the first dispatch; a
  -- run without dispatches (the lifted source) arms it explicitly.
  log.arm = function() armed = true end

  log.bus.callback_error = function(where, msg)
    if not armed then return end
    order = order + 1
    local key = tostring(where)
    ncb = ncb + 1
    if ncb <= max_callback_errors then emit("X\t" .. key) end
    local e = cb_errors[key]
    if e == nil then
      cb_errors[key] = { n = 1, msg = normalise(msg) }
    else
      e.n = e.n + 1
    end
  end

  local function sorted_keys(t)
    local out = {}
    for k in pairs(t) do out[#out + 1] = k end
    table.sort(out, function(a, b) return tostring(a) < tostring(b) end)
    return out
  end

  -- Budget slice for one phase-2 callback invocation: the next `n` dispatches.
  -- A callback that runs past its slice halts (the VM returns), so one looping
  -- closure cannot starve the rest of the probe.
  log.slice = function(n) slice_stop = steps + n end

  log.finish = function(ok, err)
    flush()
    f:write("# --- summary ---\n")
    f:write("# steps=", tostring(steps), " halted=", tostring(halted),
            " slice_halts=", tostring(slice_halts),
            " logged_lines=", tostring(emitted), "\n")
    f:write("# stream_hash=", string.format("%.0f.%.0f", h1, h2),
            " distinct_chunks=", tostring(nevents),
            " distinct_labels=", tostring(nlabels),
            " prototypes=", tostring(nprotos), "\n")
    if ok then
      f:write("# result=returned\n")
    else
      f:write("# result=error: ", normalise(err), "\n")
    end
    f:write("# host_calls=", tostring(calls), " callback_errors=", tostring(ncb), "\n")
    f:write("# host_call_shapes: ", tostring(nshapes), " distinct\n")
    for _, key in ipairs(sorted_keys(call_shapes)) do
      f:write("K\t", key, "\t", tostring(call_shapes[key]), "\n")
    end
    f:write("# global_reads: ", tostring(nreads), " names\n")
    for _, name in ipairs(sorted_keys(reads)) do
      local r = reads[name]
      f:write("R\t", name, "\t", tostring(r.n), "\t", tostring(r.first), "\n")
    end
    f:write("# global_writes: ", tostring(nwrites), " names\n")
    for _, name in ipairs(sorted_keys(writes)) do
      local w = writes[name]
      f:write("S\t", name, "\t", tostring(w.n), "\t", tostring(w.first),
              "\t", w.last, "\n")
    end
    f:write("# callback_errors\n")
    for _, name in ipairs(sorted_keys(cb_errors)) do
      local e = cb_errors[name]
      f:write("E\t", name, "\t", tostring(e.n), "\t", e.msg, "\n")
    end
    f:write("# dispatches per label\n")
    for _, label in ipairs(sorted_keys(by_label)) do
      f:write("L\t", tostring(label), "\t", tostring(by_label[label]), "\n")
    end
    f:close()
  end

  log.stats = function()
    return { steps = steps, halted = halted, lines = emitted, calls = calls,
             read_names = nreads, write_names = nwrites, chunks = nevents,
             labels = nlabels, protos = nprotos, cb_errors = ncb,
             hash = string.format("%.0f.%.0f", h1, h2) }
  end

  log.proto_tables = proto_tables

  return log
end
