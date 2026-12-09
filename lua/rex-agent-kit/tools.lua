-- Finding Rex and Python, running the kit's tools, and publishing settings. The resolution order for Rex and Python is
-- the one in lib/kit_env.py (Lua needs Python before it can ask that module).
local M = {}

local HOME = os.getenv("HOME")
local REX_APP = "Rex.app/Contents/Helpers/Rex Server.rex/Contents/MacOS/rex"

function M.install(K)
  local found = {}

  local function executable(path)
    local result = rex.exec({ "/bin/test", "-x", path }, { timeout = 5 })
    return result and result.ok
  end

  -- First existing candidate (cached), else `fallback` for the program lookup on PATH.
  local function resolve(name, candidates, fallback)
    if found[name] == nil then
      found[name] = fallback
      for _, candidate in ipairs(candidates) do
        if executable(candidate) then
          found[name] = candidate
          break
        end
      end
    end
    return found[name]
  end

  function K.rex_path()
    local override = os.getenv("REX_CLI")
    if override and override ~= "" then return override end
    return resolve("rex", { HOME .. "/.local/bin/rex", "/opt/homebrew/bin/rex", "/usr/local/bin/rex",
      "/Applications/" .. REX_APP, HOME .. "/Applications/" .. REX_APP }, "rex")
  end

  -- Not /usr/bin/python3: without the Xcode command line tools it is a stub that opens an installer prompt.
  function K.python_path()
    local override = os.getenv("REX_AGENT_KIT_PYTHON")
    if override and override ~= "" then return override end
    return resolve("python", { "/opt/homebrew/bin/python3", "/usr/local/bin/python3",
      "/Library/Developer/CommandLineTools/usr/bin/python3" }, "python3")
  end

  function K.rex_argv(args)
    local argv = { K.rex_path(), "--autostart=false" }
    for _, arg in ipairs(args) do table.insert(argv, arg) end
    return argv
  end

  function K.rex_cli(args, options)
    return rex.exec(K.rex_argv(args), options)
  end

  -- argv for one of the kit's bin/ scripts, run by the resolved Python.
  function K.tool_argv(name, args)
    local argv = { K.python_path(), K.root .. "/bin/" .. name }
    for _, arg in ipairs(args or {}) do table.insert(argv, arg) end
    return argv
  end

  function K.run(name, args, options)
    return rex.exec(K.tool_argv(name, args), options)
  end

  -- Publishes the active config's merged options as the settings snapshot the tools read. Nothing at config load:
  -- Rex has no after-reload hook, so this runs from `kit_publish_settings` (`rex-agent-kit publish`) and, once per
  -- distinct set of options, before any other kit action.
  local encoded = rex.json.encode(K.settings)
  local published

  function K.publish_settings()
    local result = rex.exec({ K.python_path(), K.root .. "/lib/kit_settings.py", "publish" },
      { stdin = encoded, timeout = 20 })
    if not (result and result.ok) then
      error("could not publish the kit's settings: " .. ((result and result.stderr) or "no result"), 0)
    end
    published = encoded
    return (result.stdout:gsub("%s+$", ""))
  end

  -- A failed publish stops the action: its tools would otherwise run on the previous or default settings.
  function K.publish_before_action()
    if published == encoded then return end
    local ok, err = pcall(K.publish_settings)
    if not ok then
      error(tostring(err) .. " (fix the state folder's permissions, then run `rex-agent-kit publish` or `rex do kit_publish_settings`)", 0)
    end
  end

  -- A kit action: registered as kit_<name>, publishing the settings first.
  function K.action(definition)
    local run = definition.run
    definition.name = "kit_" .. definition.name
    definition.run = function(ctx, args)
      K.publish_before_action()
      return run(ctx, args)
    end
    rex.action(definition)
  end
end

return M
