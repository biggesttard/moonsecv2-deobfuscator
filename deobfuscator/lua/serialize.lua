-- Tagged binary serializer for the decoded MoonSec payload.
-- Format (all lengths little-endian uint32):
--   'z'                      nil
--   'b' <0|1>                boolean
--   'n' <len> <%.17g text>   number (17 significant digits round-trips IEEE754)
--   's' <len> <bytes>        string
--   'T' <count> (<k> <v>)*   table, first visit
--   'R' <id>                 table already emitted under this id
--   'o' <len> <bytes>        other value, bytes = type name
local fh = assert(io.open(os.getenv("MSEC_DUMP_OUT") or "out/unpacked/protos.bin", "wb"))

local refs, next_ref = {}, 0

local function u32(n)
  return string.char(n % 256, math.floor(n / 256) % 256,
    math.floor(n / 65536) % 256, math.floor(n / 16777216) % 256)
end

local function num(n)
  local text = string.format("%.17g", n)
  return "n" .. u32(#text) .. text
end

local function enc(v)
  local t = type(v)
  if v == nil then return "z" end
  if t == "boolean" then return v and "b\1" or "b\0" end
  if t == "number" then return num(v) end
  if t == "string" then return "s" .. u32(#v) .. v end
  if t == "table" then
    if refs[v] then return "R" .. u32(refs[v]) end
    local id = next_ref
    next_ref = id + 1
    refs[v] = id
    local parts, count = {}, 0
    for k, val in pairs(v) do
      count = count + 1
      parts[count] = enc(k) .. enc(val)
    end
    return "T" .. u32(count) .. table.concat(parts)
  end
  local name = tostring(t)
  return "o" .. u32(#name) .. name
end

function __MSEC_DUMP(root, extra)
  fh:write(enc({ root = root, extra = extra }))
  fh:close()
  io.stderr:write("dumped\n")
end
