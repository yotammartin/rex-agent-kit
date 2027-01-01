-- Helpers the action modules share: where the focused pane is, which workspace a session belongs to, opening a tab.
local M = {}

function M.install(K)
  K.HOME = os.getenv("HOME")
  K.TERMINAL = "com.superlogical.terminal"
  K.SHELL = "com.superlogical.terminal.shell"

  function K.short_path(path)
    local home = K.HOME
    if path and (path == home or path:sub(1, #home + 1) == home .. "/") then return "~" .. path:sub(#home + 1) end
    return path
  end

  function K.focused_folder(ctx)
    if ctx.block_id then
      local process = rex.block.call(K.TERMINAL, "process", { block_id = ctx.block_id })
      local running = process and (process.foreground or process.child)
      if running and running.cwd then return running.cwd end
    end
    return K.HOME
  end

  function K.session_of(ctx)
    if ctx.session_id then return ctx.session_id end
    if ctx.block_id then
      local described = rex.session.describe_block{ block_id = ctx.block_id }
      return described and described.session_id
    end
  end

  -- The workspace a session belongs to (bin/rex-workspaces): a Rex session tied to one folder, kept open. New agent
  -- tabs start in its folder rather than in the focused pane's.
  function K.workspace_folder(ctx)
    local session = K.session_of(ctx)
    if session == nil then return nil end
    local found = K.run("rex-workspaces", { "folder", session }, { timeout = 10 })
    if found and found.ok then return (found.stdout:gsub("\n$", "")) end
    if not found or found.code ~= 1 or found.stderr ~= "" then
      error("could not read the workspace folder: " .. ((found and found.stderr) or "no result"), 0)
    end
  end

  -- The Mac app's sidebar mode, from its preferences: "priority" or "session" when Activity is showing, else nil.
  local function activity_view()
    local shows = rex.exec({ "/usr/bin/defaults", "read", "com.superlogical.rex", "Workspace.sidebarShowsActivity" }, { timeout = 5 })
    if not (shows and shows.ok and shows.stdout:match("^1")) then return nil end
    local grouping = rex.exec({ "/usr/bin/defaults", "read", "com.superlogical.rex", "Workspace.activityGrouping" }, { timeout = 5 })
    local value = grouping and grouping.ok and grouping.stdout:gsub("%s+$", "")
    if value == "session" then return "session" end
    return "priority"
  end

  function K.open_tab(ctx, command, cwd)
    local window, err = rex.session.new_window{
      layout = rex.layout.block{ flavor = K.SHELL, options = { command = command, cwd = cwd } },
    }
    if err ~= nil then error(err, 0) end
    if ctx.client_id then
      -- Give the client a chance to process window_created before selecting the new tab. Without -s, Rex looks for the
      -- tab in its default session only.
      local published = K.rex_cli({ "window", "inspect", "-s", K.session_of(ctx), window.window_id, "--json" }, { timeout = 10 })
      if not (published and published.ok) then
        error("could not inspect the new tab: " .. ((published and published.stderr) or "no result"), 0)
      end
      local activity = activity_view()
      rex.client.queue("session.select", { session_id = K.session_of(ctx), window_id = window.window_id })
      -- session.select leaves the Activity sidebar; go back to it when it was showing. Queued right behind the select,
      -- the app drops it when the action ran from a key, so it goes as a separate client action shortly after.
      if activity then
        rex.exec({ "/bin/sh", "-c", '(sleep 0.5; "$3" --autostart=false do -C "$1" "$2") >/dev/null 2>&1 &', "restore",
          ctx.client_id, "client.sidebar.activity.by_" .. activity, K.rex_path() }, { timeout = 5 })
      end
    end
    return { window_id = window.window_id, block_id = window.block_ids[1] }
  end

  -- A picker closed by the person is fine; one nobody could see (no app connected, busy) is an error.
  function K.unanswered(why)
    if why == "cancelled" then return end
    if why == "unsupported" then error("This Rex client could not show the picker. Open the action in the Rex app.", 0) end
    error("no answer from the picker: " .. tostring(why), 0)
  end

  -- The palette's icons are a fixed set (no images), so each agent gets the nearest one; its name leads the subtitle.
  K.AGENT_KINDS = {
    claude = { name = "Claude Code", icon = "star" },
    codex = { name = "Codex", icon = "code" },
    gemini = { name = "Gemini", icon = "globe" },
    copilot = { name = "Copilot", icon = "terminal" },
  }
end

return M
