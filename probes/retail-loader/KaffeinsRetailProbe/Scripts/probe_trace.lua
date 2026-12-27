-- Kaffeins Patches: Original read-only JSONL trace logger & deterministic encoder/hasher
-- Target runtime: Isolated UE4SS lab environment (Lua 5.3 / 5.4 / LuaJIT compatible)
-- Never modifies game state; redacts local paths, SteamID64s, IPs, and secret key-value patterns.

local M = {}

M.SCHEMA_VERSION = "1.0"
M.SOURCE = "retail_probe"
M.SOURCE_LAYER = "ue4ss_readonly"
M.DEFAULT_MAX_BUFFER = 256
M.MAX_STRING_LENGTH = 180
M.MAX_JSON_DEPTH = 10

local SENSITIVE_KEY_PARTS = {
    "password", "passwd", "token", "secret", "auth", "cookie",
    "credential", "login", "machine", "email", "path", "dir",
    "dump", "stack", "env", "address", "raw", "xml", "header",
    "apikey", "api_key", "resume",
}

local function is_sensitive_key(key)
    local lower = string.lower(tostring(key or ""))
    for _, part in ipairs(SENSITIVE_KEY_PARTS) do
        if string.find(lower, part, 1, true) then
            return true
        end
    end
    return false
end

local function is_finite_number(n)
    return type(n) == "number" and n == n and n ~= math.huge and n ~= -math.huge
end

function M.sanitize_string(value, max_len)
    local limit = max_len or M.MAX_STRING_LENGTH
    local text = tostring(value == nil and "" or value)

    -- Replace non-printable control characters with spaces
    text = string.gsub(text, "[%z\1-\8\11\12\14-\31\127]", " ")
    text = string.gsub(text, "[\r\n\t]+", " ")

    -- Redact Windows drive paths (backslash and forward slash)
    text = string.gsub(text, "[A-Za-z]:\\[^\"'<>|,\r\n]+", "<path>")
    text = string.gsub(text, "[A-Za-z]:/[^\"'<>|,\r\n]+", "<path>")
    -- Redact UNC paths
    text = string.gsub(text, "\\\\[^\\/%s\"'<>|,]+\\[^\"'<>|,\r\n]+", "<path>")
    -- Redact common POSIX user/system paths
    text = string.gsub(text, "/Users/[^%s\"'<>|,]+", "<path>")
    text = string.gsub(text, "/home/[^%s\"'<>|,]+", "<path>")

    -- Redact SteamID64 values (7656119 + 10 digits)
    text = string.gsub(text, "7656119%d%d%d%d%d%d%d%d%d%d", "<steam-id>")

    -- Redact GUIDs and UE4CC crash directory IDs
    text = string.gsub(text, "%x%x%x%x%x%x%x%x%-%x%x%x%x%-%x%x%x%x%-%x%x%x%x%-%x%x%x%x%x%x%x%x%x%x%x%x", "<guid>")
    text = string.gsub(text, "[Uu][Ee]4[Cc][Cc]%-[%w_%-]+", "<crash-id>")

    -- Redact email addresses
    text = string.gsub(text, "[%w%._%+%-]+@[%w%.%-]+%.[A-Za-z][A-Za-z]+", "<email>")

    -- Redact IPv4 addresses
    text = string.gsub(text, "%d+%.%d+%.%d+%.%d+:%d+", "<ip>")
    text = string.gsub(text, "%d+%.%d+%.%d+%.%d+", "<ip>")

    -- Redact Bearer tokens
    text = string.gsub(text, "[Bb][Ee][Aa][Rr][Ee][Rr]%s+[%w%._~%+/=-]+", "Bearer <redacted>")

    -- Redact secret key=value / key:value fragments (including prefixed keys like resume_token=)
    text = string.gsub(text, "([%w_%-]*[Pp][Aa][Ss][Ss][Ww][Oo]?[Rr]?[Dd]?%s*[:=]%s*)([^%s,;\"']+)", "%1<redacted>")
    text = string.gsub(text, "([%w_%-]*[Tt][Oo][Kk][Ee][Nn]%s*[:=]%s*)([^%s,;\"']+)", "%1<redacted>")
    text = string.gsub(text, "([%w_%-]*[Ss][Ee][Cc][Rr][Ee][Tt]%s*[:=]%s*)([^%s,;\"']+)", "%1<redacted>")
    text = string.gsub(text, "([%w_%-]*[Aa][Uu][Tt][Hh]%s*[:=]%s*)([^%s,;\"']+)", "%1<redacted>")
    text = string.gsub(text, "([%w_%-]*[Ll][Oo][Gg][Ii][Nn]_?[Ii][Dd]%s*[:=]%s*)([^%s,;\"']+)", "%1<redacted>")
    text = string.gsub(text, "([%w_%-]*[Mm][Aa][Cc][Hh][Ii][Nn][Ee]_?[Ii][Dd]%s*[:=]%s*)([^%s,;\"']+)", "%1<redacted>")
    text = string.gsub(text, "([%w_%-]*[Aa][Pp][Ii]_?[Kk][Ee][Yy]%s*[:=]%s*)([^%s,;\"']+)", "%1<redacted>")
    text = string.gsub(text, "([Oo][Pp][Ee][Nn][Ss][Ss][Ll]_[Ii][Aa]32[Cc][Aa][Pp]%s*[:=]%s*)([^%s,;\"']+)", "%1<redacted>")

    if #text > limit then
        text = string.sub(text, 1, limit) .. "..."
    end
    return text
end

local function json_escape(str)
    local out = {}
    for i = 1, #str do
        local byte = string.byte(str, i)
        if byte == 34 then
            out[#out + 1] = '\\"'
        elseif byte == 92 then
            out[#out + 1] = "\\\\"
        elseif byte == 8 then
            out[#out + 1] = "\\b"
        elseif byte == 12 then
            out[#out + 1] = "\\f"
        elseif byte == 10 then
            out[#out + 1] = "\\n"
        elseif byte == 13 then
            out[#out + 1] = "\\r"
        elseif byte == 9 then
            out[#out + 1] = "\\t"
        elseif byte < 32 or byte == 127 then
            out[#out + 1] = string.format("\\u%04x", byte)
        else
            out[#out + 1] = string.char(byte)
        end
    end
    return '"' .. table.concat(out) .. '"'
end

local function is_dense_array(tbl)
    local count = 0
    local max_idx = 0
    for k, _ in pairs(tbl) do
        if type(k) ~= "number" or k < 1 or math.floor(k) ~= k then
            return false, 0
        end
        count = count + 1
        if k > max_idx then
            max_idx = k
        end
    end
    if count == 0 then
        return false, 0
    end
    return count == max_idx, count
end

local function encode_value(val, depth, seen)
    local t = type(val)
    if val == nil then
        return "null"
    elseif t == "boolean" then
        return val and "true" or "false"
    elseif t == "number" then
        if not is_finite_number(val) then
            return "null"
        end
        if math.floor(val) == val and val >= -9007199254740992 and val <= 9007199254740992 then
            return string.format("%.0f", val)
        end
        return string.format("%.6g", val)
    elseif t == "string" then
        return json_escape(val)
    elseif t == "table" then
        if depth > M.MAX_JSON_DEPTH then
            return '"<max_depth>"'
        end
        if seen[val] then
            return '"<cycle>"'
        end
        seen[val] = true
        local is_arr, arr_len = is_dense_array(val)
        local result
        if is_arr then
            local parts = {}
            for i = 1, arr_len do
                parts[i] = encode_value(val[i], depth + 1, seen)
            end
            result = "[" .. table.concat(parts, ",") .. "]"
        else
            local keys = {}
            for k, _ in pairs(val) do
                if type(k) == "string" or type(k) == "number" then
                    keys[#keys + 1] = k
                end
            end
            table.sort(keys, function(a, b)
                return tostring(a) < tostring(b)
            end)
            local parts = {}
            for _, k in ipairs(keys) do
                local v = val[k]
                if v ~= nil then
                    parts[#parts + 1] = json_escape(tostring(k)) .. ":" .. encode_value(v, depth + 1, seen)
                end
            end
            result = "{" .. table.concat(parts, ",") .. "}"
        end
        seen[val] = nil
        return result
    end
    return json_escape(tostring(val))
end

function M.json_encode(value)
    return encode_value(value, 0, {})
end

-- Portable 72-bit hex digest (three 24-bit prime lanes; every intermediate product stays
-- strictly below 2^31 - 1 so results are bit-for-bit identical across 32-bit int, 64-bit int,
-- and IEEE-754 double Lua runtimes: Lua 5.1/LuaJIT, Lua 5.3 fengari, and Lua 5.4 UE4SS).
function M.hash_string(str)
    local text = tostring(str or "")
    local h1 = 1357913
    local h2 = 2468027
    local h3 = 9753101
    for i = 1, #text do
        local b = string.byte(text, i)
        h1 = (h1 * 97 + b + (i % 65521)) % 16777213
        h2 = (h2 * 109 + b * 3 + (h1 % 257)) % 16777199
        h3 = (h3 * 113 + b * 5 + (h2 % 251)) % 16777183
    end
    return string.format("%06x%06x%06x", math.floor(h1), math.floor(h2), math.floor(h3))
end

function M.hash_table(tbl)
    return M.hash_string(M.json_encode(tbl))
end

local function safe_os_time()
    if type(os) == "table" and type(os.time) == "function" then
        local ok, value = pcall(os.time)
        if ok and is_finite_number(value) then
            return math.floor(value)
        end
    end
    return 0
end

local function safe_os_clock()
    if type(os) == "table" and type(os.clock) == "function" then
        local ok, value = pcall(os.clock)
        if ok and is_finite_number(value) then
            return value
        end
    end
    return 0
end

local function sanitize_field_value(value, depth)
    local t = type(value)
    if t == "string" then
        return M.sanitize_string(value)
    elseif t == "boolean" then
        return value
    elseif t == "number" then
        if is_finite_number(value) then
            return value
        end
        return nil
    elseif t == "table" and depth < 4 then
        local out = {}
        local is_arr, arr_len = is_dense_array(value)
        if is_arr then
            for i = 1, arr_len do
                out[i] = sanitize_field_value(value[i], depth + 1)
            end
        else
            for k, v in pairs(value) do
                if not is_sensitive_key(k) then
                    local clean_v = sanitize_field_value(v, depth + 1)
                    if clean_v ~= nil then
                        out[tostring(k)] = clean_v
                    end
                end
            end
        end
        return out
    end
    return nil
end

function M.new(options)
    local opts = type(options) == "table" and options or {}
    local tracer = {
        schema_version = M.SCHEMA_VERSION,
        session_id = M.sanitize_string(opts.session_id or "lab-session", 48),
        lobby_id = opts.lobby_id and M.sanitize_string(opts.lobby_id, 48) or nil,
        act = M.sanitize_string(opts.act or "unknown", 32),
        boundary_id = M.sanitize_string(opts.boundary_id or "none", 32),
        transition_id = M.sanitize_string(opts.transition_id or "none", 48),
        epoch = is_finite_number(opts.epoch) and math.floor(opts.epoch) or 0,
        role = M.sanitize_string(opts.role or "unknown", 24),
        player_id = M.sanitize_string(opts.player_id or "local", 32),
        seq = 0,
        max_buffer = (type(opts.max_buffer) == "number" and opts.max_buffer >= 1)
            and math.floor(opts.max_buffer) or M.DEFAULT_MAX_BUFFER,
        buffer = {},
        start_clock = safe_os_clock(),
        emit_fn = type(opts.emit_fn) == "function" and opts.emit_fn or print,
    }

    function tracer:set_context(ctx)
        if type(ctx) ~= "table" then
            return
        end
        if ctx.session_id ~= nil then
            self.session_id = M.sanitize_string(ctx.session_id, 48)
        end
        if ctx.lobby_id ~= nil then
            self.lobby_id = M.sanitize_string(ctx.lobby_id, 48)
        end
        if ctx.act ~= nil then
            self.act = M.sanitize_string(ctx.act, 32)
        end
        if ctx.boundary_id ~= nil then
            self.boundary_id = M.sanitize_string(ctx.boundary_id, 32)
        end
        if ctx.transition_id ~= nil then
            self.transition_id = M.sanitize_string(ctx.transition_id, 48)
        end
        if is_finite_number(ctx.epoch) then
            self.epoch = math.floor(ctx.epoch)
        end
        if ctx.role ~= nil then
            self.role = M.sanitize_string(ctx.role, 24)
        end
        if ctx.player_id ~= nil then
            self.player_id = M.sanitize_string(ctx.player_id, 32)
        end
    end

    function tracer:emit(event_type, fields)
        self.seq = self.seq + 1
        local elapsed_ms = math.floor(math.max(0, (safe_os_clock() - self.start_clock) * 1000))
        local record = {
            event_id = string.format("probe-evt-%05d", self.seq),
            seq = self.seq,
            session_id = self.session_id,
            lobby_id = self.lobby_id,
            act = self.act,
            boundary_id = self.boundary_id,
            transition_id = self.transition_id,
            epoch = self.epoch,
            role = self.role,
            player_id = self.player_id,
            event_type = M.sanitize_string(event_type or "probe_event", 64),
            source = M.SOURCE,
            source_layer = M.SOURCE_LAYER,
            timestamp = safe_os_time(),
            elapsed_ms = elapsed_ms,
        }

        if type(fields) == "table" then
            for k, v in pairs(fields) do
                local key = tostring(k)
                if not is_sensitive_key(key) then
                    local clean_v = sanitize_field_value(v, 0)
                    if clean_v ~= nil then
                        record[key] = clean_v
                    end
                end
            end
        end

        self.buffer[#self.buffer + 1] = record
        while #self.buffer > self.max_buffer do
            table.remove(self.buffer, 1)
        end

        local json_line = M.json_encode(record)
        pcall(self.emit_fn, "[KaffeinsRetailProbe][JSONL] " .. json_line .. "\n")
        return record, json_line
    end

    function tracer:get_events()
        local copy = {}
        for i = 1, #self.buffer do
            copy[i] = self.buffer[i]
        end
        return copy
    end

    function tracer:clear()
        self.buffer = {}
    end

    return tracer
end

return M
