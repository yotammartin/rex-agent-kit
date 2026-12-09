-- rex-agent-kit: multi-agent workspaces for the Rex terminal. Loaded from the user's init.lua by a marked block:
--   require("rex-agent-kit").setup()          options from ~/.config/rex/rex-agent-kit.lua, when it exists
--   require("rex-agent-kit").setup({ ... })   or the options given here
-- setup() validates and merges the options over defaults.json, registers the kit's actions (all kit_*) and bindings,
-- and writes nothing while the config loads.
local M = {}

local MODULES = { "common", "agents", "tabs", "history", "subagents", "navigation" }

-- The kit's root: this file is <root>/lua/rex-agent-kit/init.lua.
local function kit_root()
  local source = debug.getinfo(1, "S").source:gsub("^@", "")
  local root = source:match("^(.*)/lua/rex%-agent%-kit/init%.lua$")
  if not root then error("rex-agent-kit: cannot find the kit's root from " .. source, 0) end
  return root
end

function M.setup(options)
  local root = kit_root()
  for name in pairs(package.loaded) do
    if name:match("^rex%-agent%-kit%.") then package.loaded[name] = nil end
  end
  local keys = require("rex-agent-kit.keys")
  local settings = require("rex-agent-kit.settings")
  options = options or settings.read_options_file() or {}
  local K = { root = root }
  K.settings = settings.effective(root, options, keys.names())

  require("rex-agent-kit.tools").install(K)
  for _, name in ipairs(MODULES) do require("rex-agent-kit." .. name).install(K) end
  rex.action{
    name = "kit_publish_settings",
    title = "Publish the Kit's Settings",
    category = "Agents",
    description = "Writes the active config's kit options where the kit's tools read them. Run after `rex config reload`.",
    run = function() return { settings = K.publish_settings() } end,
  }
  keys.apply(K.settings.keys)
  return K
end

return M
