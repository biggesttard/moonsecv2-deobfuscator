-- Sandbox environment for the MoonSec V2 payload differential run.
--
-- `build(bus, opts)` returns `env, store, stub_for`:
--   env    the global table the payload sees (and the table `getfenv` returns)
--   store  the backing map, for the harness to install pre-run state without
--          logging it (the sample's own preamble runs through `env` instead)
--   stubs  per-name stub factory, for diagnostics only
--
-- CONTAINMENT (nothing here can reach the host):
--   * no io, os, dofile, loadfile, package, debug, collectgarbage, getmetatable,
--     setfenv; no real file, process or network access anywhere;
--   * `getfenv` ignores its argument and returns the sandbox, so `getfenv(0)`
--     and `getfenv(harness_function)` cannot escape;
--   * `loadstring`/`load` only compile, and the resulting chunk's environment is
--     forced to the sandbox before the function is returned;
--   * `writefile`/`readfile`/... use an in-memory table, `game:HttpGet` returns
--     a fixed string of Lua source, JSON encode/decode is a local round trip.
--
-- SHAPE MODEL (why it is "plausible Roblox"): a nil-only environment makes this
-- payload abort inside its own error path after a handful of dispatches, which
-- verifies almost nothing.  The model answers the surface the payload actually
-- uses: services and instances are objects whose methods return harmless
-- values, attribute reads are `true`, vector/CFrame/Color3 constructors return
-- numeric-field objects that support the arithmetic the script performs, and
-- callbacks registered with Connect/spawn/LooP are invoked once (depth limited,
-- errors contained the way a real scheduler contains them) so scheduled code is
-- reached too.  Everything is deterministic: fixed numbers, fixed strings, a
-- local LCG for math.random, no clocks and no entropy.
--
-- `opts.stub_type` selects what `type()` reports for a *fallback* stub: "table"
-- (the literal reading of "the stub is a table") by default, "function" if a run
-- wants every callable stub to look like a function.

local MODEL_SRC = "return {MrJack = 'MrJackIsCool', Notify = function() end}"   -- game:HttpGet(...) hands the payload this

return function(bus, opts)
  opts = opts or {}
  local stub_type = opts.stub_type or "table"
  local rt_type, rt_tostring = type, tostring
  local rawget, rawset, setmetatable = rawget, rawset, setmetatable
  local ipairs, pairs, error = ipairs, pairs, error

  ------------------------------------------------------------------ stubs ---
  local STUBS = {}
  local IS_STUB = {}

  local function stub_for(name)
    local s = STUBS[name]
    if s then return s end
    s = setmetatable({}, {
      __index = function(t, k) return s end,
      __call = function(t, ...) bus.call(tostring(name), ...); return s end,
      __tostring = function() return "<stub:" .. tostring(name) .. ">" end,
    })
    STUBS[name] = s
    IS_STUB[s] = true
    return s
  end

  local function type_of(v)
    if IS_STUB[v] then return stub_type end
    return rt_type(v)
  end

  ------------------------------------------------------- callback bounding ---
  -- Connect/spawn/LooP invoke their callback once so the scheduled code is
  -- covered.  Nesting is capped, and a callback's error is contained (a real
  -- scheduler does not propagate it to the code that registered it) and
  -- reported on the trace as an `X` event so both runs stay comparable.
  local call_depth = 0
  local callbacks = {}                 -- registered closures, for the phase-2 probe

  local function collect(where, f)
    if rt_type(f) == "function" then
      callbacks[#callbacks + 1] = { where = where, f = f }
    end
  end

  -- Any closure handed to the fake host surface (directly, or as a value of a
  -- table argument such as a UI toggle's `Callback`) is remembered for the
  -- phase-2 probe, so event-driven code is exercised too.
  local function scan_args(where, ...)
    for i = 1, select("#", ...) do
      local a = select(i, ...)
      local t = rt_type(a)
      if t == "function" then
        collect(where, a)
      elseif t == "table" then
        for _, v in pairs(a) do
          if rt_type(v) == "function" then collect(where, v) end
        end
      end
    end
  end

  local function call_once(what, f, ...)
    if rt_type(f) ~= "function" then return end
    collect(what, f)
    if call_depth >= 8 then return end
    call_depth = call_depth + 1
    local ok, err = pcall(f, ...)
    call_depth = call_depth - 1
    if not ok then bus.callback_error(what, err) end
  end

  ---------------------------------------------------------- vector shapes ---
  local sq = function(x) return x * x end
  local new_vec, new_cf, new_color

  local VEC
  VEC = {
    __index = function(v, k)
      local x, y, z = rawget(v, "X"), rawget(v, "Y"), rawget(v, "Z")
      if k == "Magnitude" then return math.sqrt(sq(x) + sq(y) + sq(z)) end
      if k == "Unit" then
        local m = math.sqrt(sq(x) + sq(y) + sq(z))
        if m == 0 then return new_vec(0, 0, 0) end
        return new_vec(x / m, y / m, z / m)
      end
      return nil
    end,
    __add = function(a, b) return new_vec(a.X + b.X, a.Y + b.Y, a.Z + b.Z) end,
    __sub = function(a, b) return new_vec(a.X - b.X, a.Y - b.Y, a.Z - b.Z) end,
    __mul = function(a, b)
      if rt_type(b) == "number" then return new_vec(a.X * b, a.Y * b, a.Z * b) end
      if rt_type(a) == "number" then return new_vec(b.X * a, b.Y * a, b.Z * a) end
      return new_vec(a.X * b.X, a.Y * b.Y, a.Z * b.Z)
    end,
    __div = function(a, b) return new_vec(a.X / b, a.Y / b, a.Z / b) end,
    __tostring = function(v)
      return string.format("%.3f, %.3f, %.3f", rawget(v, "X"), rawget(v, "Y"), rawget(v, "Z"))
    end,
  }

  function new_vec(x, y, z)
    return setmetatable({ X = x or 0, Y = y or 0, Z = z or 0 }, VEC)
  end

  local CF
  CF = {
    __index = function(c, k)
      if k == "Position" or k == "p" then return new_vec(c.__x, c.__y, c.__z) end
      if k == "lookVector" then return new_vec(0, 0, -1) end
      if k == "Rotation" then return new_vec(0, 0, 0) end
      if k == "CFrame" then return c end
      return nil
    end,
    __mul = function(a, b)
      if rt_type(b) == "number" then return new_cf(a.__x * b, a.__y * b, a.__z * b) end
      if rawget(b, "__x") then return new_cf(a.__x + b.__x, a.__y + b.__y, a.__z + b.__z) end
      return a
    end,
    __add = function(a, b) return new_cf(a.__x + b.X, a.__y + b.Y, a.__z + b.Z) end,
    __sub = function(a, b) return new_cf(a.__x - b.X, a.__y - b.Y, a.__z - b.Z) end,
    __tostring = function(c)
      return string.format("cframe(%.3f, %.3f, %.3f)", c.__x, c.__y, c.__z)
    end,
  }

  function new_cf(x, y, z)
    return setmetatable({ __x = x or 0, __y = y or 0, __z = z or 0 }, CF)
  end

  local COL = {
    __index = function(c, k)
      if k == "R" then return c.__r end
      if k == "G" then return c.__g end
      if k == "B" then return c.__b end
      return nil
    end,
    __tostring = function(c)
      return string.format("color(%.3f, %.3f, %.3f)", c.__r, c.__g, c.__b)
    end,
  }

  function new_color(r, g, b)
    return setmetatable({ __r = r or 0, __g = g or 0, __b = b or 0 }, COL)
  end

  ---------------------------------------------------------- object shape ---
  -- Instance internals live in a side table so `pairs(obj)` stays empty, like a
  -- real userdata, and so a property the payload writes is the only visible key.
  local INFO = setmetatable({}, { __mode = "k" })

  local NUMERIC = {
    UserId = 1000001, Health = 100, MaxHealth = 100, WalkSpeed = 16, JumpPower = 50,
    Transparency = 0, Value = 1, Coins = 1000, Amount = 1, Cost = 100,
    RebirthCost = 1000, Level = 1, Tier = 1, Count = 1, Speed = 16,
    Age = 1, LayoutOrder = 1, ZIndex = 1, Rotation = 0, TextTransparency = 0,
    BackgroundTransparency = 0, TextSize = 14, Thickness = 1, TimePosition = 0,
    PlaybackSpeed = 1, Volume = 1, Brightness = 1, Weight = 1, Damage = 1,
    Multiplier = 1, Price = 100, Wood = 1, Logs = 1, Berries = 1, Gems = 1,
  }
  local STRINGS = {
    Text = "text", Title = "title", Description = "", Content = "",
  }

  local json_encode, json_decode
  local METHODS = {}
  local OBJ = {}

  local function method(name, fn)
    return function(self, ...)
      bus.call(name, ...)
      scan_args(name, ...)
      return fn(self, ...)
    end
  end

  local function new_obj(kind, name, level)
    local o = {}
    INFO[o] = { kind = kind or "Instance", name = name or kind or "object", level = level or 0 }
    return setmetatable(o, OBJ)
  end

  local function children_of(o)
    local info = INFO[o]
    if info.children == nil then
      if (info.level or 0) < 1 then
        info.children = {
          new_obj(info.kind, info.name .. ".child1", 1),
          new_obj(info.kind, info.name .. ".child2", 1),
        }
      else
        info.children = {}
      end
    end
    return info.children
  end

  local function child_of(o, k)
    local info = INFO[o]
    info.prop = info.prop or {}
    local key = tostring(k)
    local c = info.prop[key]
    if c == nil then
      c = new_obj(key, info.name .. "." .. key, (info.level or 0) + 1)
      info.prop[key] = c
    end
    return c
  end

  METHODS.FireServer = method("FireServer", function(self, ...) return nil end)
  METHODS.InvokeServer = method("InvokeServer", function(self, ...) return nil end)
  METHODS.Fire = method("Fire", function(self, ...) return nil end)
  METHODS.Invoke = method("Invoke", function(self, ...) return nil end)
  METHODS.GetAttribute = method("GetAttribute", function(self, k) return true end)
  METHODS.SetAttribute = method("SetAttribute", function(self, k, v) return nil end)
  METHODS.GetAttributes = method("GetAttributes", function(self) return {} end)
  METHODS.GetChildren = method("GetChildren", function(self) return children_of(self) end)
  METHODS.GetDescendants = method("GetDescendants", function(self) return children_of(self) end)
  METHODS.FindFirstChild = method("FindFirstChild", function(self, n) return child_of(self, n) end)
  METHODS.WaitForChild = method("WaitForChild", function(self, n) return child_of(self, n) end)
  METHODS.FindFirstChildOfClass = method("FindFirstChildOfClass",
    function(self, n) return child_of(self, n) end)
  METHODS.FindFirstAncestor = method("FindFirstAncestor", function(self, n) return child_of(self, n) end)
  METHODS.IsA = method("IsA", function(self, cls) return true end)
  METHODS.IsDescendantOf = method("IsDescendantOf", function(self, other) return true end)
  METHODS.Destroy = method("Destroy", function(self) return nil end)
  METHODS.Remove = method("Remove", function(self) return nil end)
  METHODS.ClearAllChildren = method("ClearAllChildren", function(self) return nil end)
  METHODS.Clone = method("Clone", function(self)
    local info = INFO[self]
    return new_obj(info.kind, info.name .. ".clone", 1)
  end)
  METHODS.clone = METHODS.Clone
  METHODS.GetPropertyChangedSignal = method("GetPropertyChangedSignal",
    function(self, k) return child_of(self, k) end)
  METHODS.GetService = method("GetService", function(self, n) return new_obj("Service", tostring(n), 1) end)
  METHODS.GetPlayers = method("GetPlayers", function(self)
    return { new_obj("Player", "Player1", 1), new_obj("Player", "Player2", 1) }
  end)
  METHODS.HttpGet = method("HttpGet", function(self, url) return MODEL_SRC end)
  METHODS.HttpGetAsync = METHODS.HttpGet
  METHODS.GetAsync = METHODS.HttpGet
  METHODS.JSONEncode = method("JSONEncode", function(self, v) return json_encode(v) end)
  METHODS.JSONDecode = method("JSONDecode", function(self, s) return json_decode(s) end)
  METHODS.Connect = method("Connect", function(self, f)
    -- Roblox passes event arguments to a connected callback; the payload's
    -- `.ChildAdded` handlers index theirs, so hand them the first dummy child.
    local kids = children_of(self)
    call_once("Connect", f, kids[1] or new_obj("Instance", "eventTarget", 1))
    return new_obj("Connection", "connection", 1)
  end)
  METHODS.connect = METHODS.Connect
  METHODS.Disconnect = method("Disconnect", function(self) return nil end)
  METHODS.disconnect = METHODS.Disconnect
  METHODS.Play = method("Play", function(self) return nil end)
  METHODS.Stop = method("Stop", function(self) return nil end)

  OBJ.__index = function(o, k)
    local m = METHODS[k]
    if m then return m end
    local info = INFO[o]
    if info == nil then return nil end
    local n = NUMERIC[k]
    if n then return n end
    if k == "Name" then return info.name end
    if k == "ClassName" then return info.kind end
    local s = STRINGS[k]
    if s then return s end
    local prop = info.prop and info.prop[k]
    if prop ~= nil then return prop end
    return child_of(o, k)
  end
  OBJ.__newindex = function(o, k, v) rawset(o, k, v) end
  OBJ.__tostring = function(o)
    local info = INFO[o]
    return "<" .. (info and info.kind or "?") .. ":" .. (info and info.name or "?") .. ">"
  end
  OBJ.__call = function(o, ...)
    scan_args("call", ...)
    local info = INFO[o]
    return new_obj(info and info.kind or "Instance", info and info.name or "object", 1)
  end

  ------------------------------------------------------------ determinism ---
  local seed = 12345
  local function lcg()
    seed = (seed * 1103515 + 12345) % 2147483648
    return seed / 2147483648
  end

  ------------------------------------------------------------------ json ---
  function json_encode(v)
    local t = rt_type(v)
    if t == "nil" then return "null" end
    if t == "boolean" then return v and "true" or "false" end
    if t == "number" then return string.format("%.14g", v) end
    if t == "string" then
      return '"' .. v:gsub('[%c"\\]', function(c) return string.format("\\%03d", c:byte()) end) .. '"'
    end
    if t == "table" then
      local keys = {}
      for k in pairs(v) do keys[#keys + 1] = k end
      table.sort(keys, function(a, b) return rt_tostring(a) < rt_tostring(b) end)
      local parts = {}
      for _, k in ipairs(keys) do
        parts[#parts + 1] = '"' .. rt_tostring(k) .. '":' .. json_encode(v[k])
      end
      return "{" .. table.concat(parts, ",") .. "}"
    end
    return "null"
  end

  function json_decode(s)
    local out = {}
    if rt_type(s) ~= "string" then return out end
    for k, v in s:gmatch('"([^"]*)"%s*:%s*"([^"]*)"') do out[k] = v end
    for k, v in s:gmatch('"([^"]*)"%s*:%s*(%-?%d+%.?%d*)') do out[k] = tonumber(v) end
    for k in s:gmatch('"([^"]*)"%s*:%s*true') do out[k] = true end
    for k in s:gmatch('"([^"]*)"%s*:%s*false') do out[k] = false end
    return out
  end

  --------------------------------------------------------- in-memory fs ---
  local files = {}
  local clipboard = ""

  ---------------------------------------------------------- standard lib ---
  local function copy(t)
    local c = {}
    for k, v in pairs(t) do c[k] = v end
    return c
  end

  local str = copy(string)
  str.split = function(s, sep)                     -- Luau only, stock 5.1 lacks it
    s = rt_tostring(s)
    if sep == nil then sep = "," end
    local out, i = {}, 1
    while true do
      local a, b = string.find(s, sep, i, true)
      if not a then break end
      out[#out + 1] = string.sub(s, i, a - 1)
      i = b + 1
    end
    out[#out + 1] = string.sub(s, i)
    return out
  end

  local mth = copy(math)
  mth.clamp = function(x, lo, hi)                  -- Luau only
    if x < lo then return lo elseif x > hi then return hi else return x end
  end
  mth.random = function(a, b)                      -- deterministic, same on both runs
    if a == nil then return lcg() end
    if b == nil then return math.floor(lcg() * a) + 1 end
    return math.floor(lcg() * (b - a + 1)) + a
  end
  mth.randomseed = function(x) seed = (tonumber(x) or 0) % 2147483648 end

  ------------------------------------------------------------------- env ---
  local env

  local function getfenv_guarded(f)
    return env            -- every argument, including 0, resolves to the sandbox
  end

  local function loadstring_guarded(src, name)
    local f, err = loadstring(src, name)
    if not f then return nil, err end
    setfenv(f, env)       -- the compiled chunk runs sandboxed
    return f
  end

  local UI = {}
  do
    -- A UI method returns a UI object (never nil) and remembers any callback it
    -- was handed, so the phase-2 probe can invoke the toggle/page callbacks that
    -- the real script would only run when the user clicks something.
    local function ret(name)
      return function(...)
        scan_args("UI." .. name, ...)
        return new_obj("UIObject", name, 1)
      end
    end
    for _, n in ipairs({
      "addPage", "addSection", "addToggle", "addButton", "addSlider", "addTextbox",
      "addDropdown", "addColorPicker", "addKeybind", "AddPage", "AddSection",
      "AddToggle", "AddButton", "AddColorPicker", "AddKeybind", "CreateWindow",
      "Notification", "Notify", "Show", "Hide", "Destroy", "selectPage", "SelectPage",
      "setTheme", "SetTheme", "updateColorPicker", "UpdateColorPicker", "toggle",
      "Toggle", "new", "New", "Create", "Init", "InitLibrary", "Flag", "GetFlag",
    }) do
      UI[n] = ret(n)
    end
    -- The UI library object is surfaced to the payload as a constructor table
    -- (`UI.new(name)`, then `:addPage`, `:addToggle`, ...); any method name it
    -- does not know is answered by a generic constructor, like a stub.
    setmetatable(UI, { __index = function(t, k) return ret(tostring(k)) end })
    -- The payload's own guard (main chunk, pc 41-44) asks the UI library object it
    -- got back for `MrJack`: if the marker is absent it assumes the library was
    -- not the author's build and returns `loadstring(game:HttpGet(<url>))()`
    -- instead of running the GUI code below.  This is the marker the real
    -- "MrJack" Venyx build carries.
    UI.MrJack = "MrJackIsCool"
  end

  local provided = {
    assert = assert,
    error = error,
    ipairs = ipairs,
    next = next,
    pairs = pairs,
    pcall = pcall,
    xpcall = xpcall,
    rawequal = rawequal,
    rawget = rawget,
    rawset = rawset,
    select = select,
    setmetatable = setmetatable,
    tonumber = tonumber,
    tostring = rt_tostring,
    type = type_of,
    unpack = unpack,
    getfenv = getfenv_guarded,
    loadstring = loadstring_guarded,
    load = loadstring_guarded,
    _VERSION = _VERSION,
    string = str,
    table = table,
    math = mth,
    coroutine = coroutine,
    game = new_obj("DataModel", "game", 0),
    workspace = new_obj("Workspace", "workspace", 0),
    client = new_obj("Player", "client", 0),
    Instance = {
      new = function(cls)
        cls = rt_tostring(cls or "Instance")
        return new_obj(cls, cls, 0)
      end,
    },
    Vector2 = { new = function(x, y) return new_vec(x, y, 0) end },
    Vector3 = { new = function(x, y, z) return new_vec(x, y, z) end },
    CFrame = {
      new = function(x, y, z)
        if rt_type(x) == "table" and rawget(x, "X") ~= nil then return new_cf(x.X, x.Y, x.Z) end
        return new_cf(x, y, z)
      end,
      fromEulerAnglesXYZ = function() return new_cf(0, 0, 0) end,
    },
    Color3 = {
      new = function(r, g, b) return new_color(r, g, b) end,
      fromRGB = function(r, g, b)
        return new_color((r or 0) / 255, (g or 0) / 255, (b or 0) / 255)
      end,
      fromHSV = function() return new_color(1, 1, 1) end,
    },
    Enum = setmetatable({}, {
      __index = function(t, group)
        return setmetatable({}, {
          __index = function(_, item) return new_obj("EnumItem", group .. "." .. item, 1) end,
        })
      end,
    }),
    typeof = function(v) return "Instance" end,
    task = {
      spawn = function(f, ...) call_once("task.spawn", f, ...) return new_obj("Thread", "thread", 1) end,
      defer = function(f, ...) call_once("task.defer", f, ...) return new_obj("Thread", "thread", 1) end,
      delay = function(t, f, ...) call_once("task.delay", f, ...) return new_obj("Thread", "thread", 1) end,
      wait = function(t) return t or 0 end,
      cancel = function() return nil end,
    },
    spawn = function(f, ...) call_once("spawn", f, ...) return new_obj("Thread", "thread", 1) end,
    delay = function(t, f, ...) call_once("delay", f, ...) return new_obj("Thread", "thread", 1) end,
    wait = function(t) return t or 0 end,
    time = function() return 0 end,
    tick = function() return 0 end,
    elapsedTime = function() return 0 end,
    writefile = function(p, d) files[rt_tostring(p)] = rt_tostring(d) return nil end,
    appendfile = function(p, d)
      p = rt_tostring(p)
      files[p] = (files[p] or "") .. rt_tostring(d)
    end,
    readfile = function(p) return files[rt_tostring(p)] or "" end,
    isfile = function(p) return files[rt_tostring(p)] ~= nil end,
    isfolder = function(p) return true end,
    makefolder = function(p) return nil end,
    delfile = function(p) files[rt_tostring(p)] = nil return nil end,
    listfiles = function(p) return {} end,
    setclipboard = function(s) clipboard = rt_tostring(s) return nil end,
    getclipboard = function() return clipboard end,
    MrJackTable = { VenyxLibrary = function() return UI end },
    -- `IrisNotificationMrJack` / `IrisNotificationUserMrJack` are *not* provided:
    -- the payload only reads them (proto_00 pc 29/566/569/576, proto_01 pc 1) and
    -- treats them as a module table with methods such as
    -- `ClearAllNotifications`, so they fall through to the per-name stub, which
    -- is callable, indexable and truthy.
    LooP = function(f, ...) call_once("LooP", f, ...) return nil end,
    ForLooP = function(f, ...) call_once("ForLooP", f, ...) return nil end,
  }

  local store = {}
  for k, v in pairs(provided) do store[k] = v end

  env = setmetatable({}, {
    __index = function(t, k)
      bus.read(k)
      local v = store[k]
      if v == nil then return stub_for(k) end
      return v
    end,
    __newindex = function(t, k, v)
      bus.write(k, rt_type(v))
      rawset(store, k, v)
    end,
  })

  return env, store, stub_for, callbacks
end
