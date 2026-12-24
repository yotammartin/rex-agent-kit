-- Options: defaults.json merged with the user's options table, validated the way lib/kit_settings.py validates it
-- (the same rules; this side fails at config load, that side guards the published file).
local M = {}

local LISTS = { repo_roots = true, workspaces = true, new_menu_entries = true }
local KINDS = { claude = true, codex = true, gemini = true, copilot = true }
local PRICED = { claude = true, codex = true, gemini = true }
local PRICE_FIELDS = { input = true, output = true, cache_read = true, cache_write = true }
local FEATURES = { workspace_keeper = true, claude_hooks = true }

local function fail(path, message)
  error("rex-agent-kit: " .. path .. ": " .. message, 0)
end

local function read_file(path)
  local file = io.open(path, "r")
  if not file then return nil end
  local text = file:read("*a")
  file:close()
  return text
end

local function is_list(value)
  if type(value) ~= "table" then return false end
  local count = 0
  for _ in pairs(value) do count = count + 1 end
  for index = 1, count do
    if value[index] == nil then return false end
  end
  return true
end

local function strip_notes(value)
  if type(value) ~= "table" then return value end
  local stripped = {}
  for key, item in pairs(value) do
    if not (type(key) == "string" and key:sub(1, 1) == "_") then stripped[key] = strip_notes(item) end
  end
  return stripped
end

-- Maps merge by key; lists and scalars are replaced; `false` is a value like any other.
local function merge(base, over)
  if type(base) ~= "table" or type(over) ~= "table" or is_list(over) and next(over) ~= nil then return over end
  local merged = {}
  for key, value in pairs(base) do merged[key] = value end
  for key, value in pairs(over) do
    if LISTS[key] then merged[key] = value else merged[key] = merge(merged[key], value) end
  end
  return merged
end

local function check_map(path, value, allowed)
  if type(value) ~= "table" or (next(value) ~= nil and is_list(value)) then fail(path, "expected a table of named options") end
  for key in pairs(value) do
    if allowed and not allowed[key] then fail(path .. "." .. tostring(key), "unknown option") end
  end
end

local function check_number(path, value, low, high)
  if type(value) ~= "number" or value ~= value or value < low or value > high then
    fail(path, "expected a number from " .. low .. " to " .. high)
  end
end

local function validate(options, defaults, binding_names)
  local top = {}
  for key in pairs(defaults) do top[key] = true end
  check_map("options", options, top)
  for _, key in ipairs({ "repo_roots", "workspaces" }) do
    local value = options[key]
    if value ~= nil then
      if not is_list(value) then fail(key, "expected a list of folders") end
      for _, item in ipairs(value) do
        if type(item) ~= "string" or item == "" then fail(key, "expected a list of non-empty strings") end
      end
    end
  end
  if options.new_menu_entries ~= nil then
    local entries = options.new_menu_entries
    if not is_list(entries) then fail("new_menu_entries", "expected a list of { title = ..., command = { ... } } tables") end
    for index, entry in ipairs(entries) do
      local path = "new_menu_entries[" .. index .. "]"
      check_map(path, entry, { title = true, command = true })
      if type(entry.title) ~= "string" or entry.title:match("^%s*$") then fail(path .. ".title", "expected a non-empty string") end
      local command = entry.command
      local valid = is_list(command) and next(command) ~= nil
      for _, part in ipairs(valid and command or {}) do
        if type(part) ~= "string" or part == "" then valid = false end
      end
      if not valid then fail(path .. ".command", "expected a non-empty list of non-empty strings (program first)") end
    end
  end
  if options.agents ~= nil then
    check_map("agents", options.agents, KINDS)
    for kind, fields in pairs(options.agents) do
      check_map("agents." .. kind, fields, { model = true, effort = true, settings_file = kind == "gemini" or nil })
      for field, value in pairs(fields) do
        if type(value) ~= "string" then fail("agents." .. kind .. "." .. field, "expected a string (empty keeps the agent's own default)") end
      end
    end
  end
  if options.prices ~= nil then
    check_map("prices", options.prices, PRICED)
    for kind, models in pairs(options.prices) do
      check_map("prices." .. kind, models)
      for model, rates in pairs(models) do
        check_map("prices." .. kind .. "." .. model, rates, PRICE_FIELDS)
        for field, value in pairs(rates) do check_number("prices." .. kind .. "." .. model .. "." .. field, value, 0, 10000) end
      end
    end
  end
  if options.panel ~= nil then
    check_map("panel", options.panel, { width = true })
    if options.panel.width ~= nil then check_number("panel.width", options.panel.width, 0.1, 0.6) end
  end
  if options.features ~= nil then
    check_map("features", options.features, FEATURES)
    for feature, value in pairs(options.features) do
      if type(value) ~= "boolean" then fail("features." .. feature, "expected true or false") end
    end
  end
  if options.credentials ~= nil then
    check_map("credentials", options.credentials, { keychain = true, env = true, env_file = true })
    local env_file = options.credentials.env_file
    if env_file ~= nil and (type(env_file) ~= "string"
        or env_file ~= "" and env_file:sub(1, 1) ~= "/" and env_file:sub(1, 2) ~= "~/") then
      fail("credentials.env_file", "expected a path starting with / or ~/, or empty")
    end
    if options.credentials.keychain ~= nil then
      check_map("credentials.keychain", options.credentials.keychain, KINDS)
      for kind, item in pairs(options.credentials.keychain) do
        if type(item) ~= "string" then fail("credentials.keychain." .. kind, "expected a Keychain item name") end
      end
    end
    if options.credentials.env ~= nil then
      check_map("credentials.env", options.credentials.env)
      for variable, item in pairs(options.credentials.env) do
        local path = "credentials.env." .. tostring(variable)
        if type(variable) ~= "string" or not variable:match("^[%a_][%w_]*$") then
          fail(path, "expected an environment variable name (letters, digits, _)")
        end
        if type(item) ~= "string" or item == "" then fail(path, "expected a Keychain item name") end
      end
    end
  end
  if options.keys ~= nil then
    check_map("keys", options.keys, binding_names)
    for name, key in pairs(options.keys) do
      if key ~= false and not (type(key) == "string" and key ~= "") then
        fail("keys." .. name, "expected a key string, or false to disable")
      end
    end
  end
end

-- Same rule as lib/kit_install_env.py: the folder holding $REX_CONFIG (`.` for a bare file name), else
-- $XDG_CONFIG_HOME/rex, else ~/.config/rex. An empty variable counts as unset.
local function options_path()
  local config = os.getenv("REX_CONFIG")
  local folder
  if config and config ~= "" then
    folder = config:match("^(.*)/[^/]*$")
    if folder == nil then folder = "." elseif folder == "" then folder = "/" end
  else
    local xdg = os.getenv("XDG_CONFIG_HOME")
    folder = ((xdg and xdg ~= "") and xdg or (os.getenv("HOME") .. "/.config")) .. "/rex"
  end
  return folder .. "/rex-agent-kit.lua"
end

-- The table the options file returns, or nil when there is no file.
function M.read_options_file()
  local path = options_path()
  local text = read_file(path)
  if text == nil then return nil end
  local env = setmetatable({}, { __index = _G })
  local chunk, err
  if loadstring then
    chunk, err = loadstring(text, "@" .. path)
    if chunk then setfenv(chunk, env) end
  else
    chunk, err = load(text, "@" .. path, "t", env)
  end
  if not chunk then fail(path, tostring(err)) end
  local ok, options = pcall(chunk)
  if not ok then fail(path, tostring(options)) end
  if type(options) ~= "table" then fail(path, "the file must return a table of options") end
  return options
end

function M.effective(root, options, binding_names)
  local text = read_file(root .. "/defaults.json")
  if not text then fail(root .. "/defaults.json", "missing: is the kit complete?") end
  local defaults = strip_notes(rex.json.decode(text))
  validate(options, defaults, binding_names)
  local merged = merge(defaults, options)
  local encodes, why = pcall(rex.json.encode, merged)
  if not encodes then fail("options", "cannot be encoded for publishing: " .. tostring(why)) end
  return merged
end

return M
