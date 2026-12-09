-- New agent tabs, workspaces and the New menu.
local M = {}

function M.install(K)
  local AGENTS = {
    { name = "new_claude", title = "New Claude Code Tab", kind = "claude" },
    { name = "new_codex", title = "New Codex Tab", kind = "codex" },
    { name = "new_gemini", title = "New Gemini Tab", kind = "gemini" },
    { name = "new_copilot", title = "New Copilot Tab", kind = "copilot" },
  }

  -- A missing agent executable is reported here, before any tab exists.
  function K.open_agent_tab(ctx, args, cwd)
    local found = K.run("rex-agent", { "--which", args[1] }, { timeout = 10 })
    if not (found and found.ok) then
      local reason = ((found and found.stderr) or "rex-agent failed"):gsub("%s+$", "")
      error(reason, 0)
    end
    local command = K.tool_argv("rex-agent", args)
    return K.open_tab(ctx, command, cwd or K.workspace_folder(ctx) or K.focused_folder(ctx))
  end

  for _, agent in ipairs(AGENTS) do
    K.action{
      name = agent.name,
      title = agent.title,
      category = "Agents",
      description = "Runs `rex-agent " .. agent.kind .. "` in a new tab in the workspace's folder (else the focused pane's).",
      run = function(ctx) return K.open_agent_tab(ctx, { agent.kind }) end,
    }
  end

  -- The `new_menu_entries` option: a tab running the entry's own command in the workspace's folder. The program is
  -- not checked here (the tab shows the shell's error); a leading ~/ is the user's home.
  local function open_entry_tab(ctx, entry)
    local command = {}
    for _, part in ipairs(entry.command) do table.insert(command, part) end
    command[1] = command[1]:gsub("^~/", K.HOME .. "/")
    return K.open_tab(ctx, command, K.workspace_folder(ctx) or K.focused_folder(ctx))
  end

  -- New Workspace…: a known repo (git repos one or two levels under the configured repo_roots) or a typed path becomes
  -- a workspace session (an open one for that folder is reused), and the app switches to it.
  local function new_workspace(ctx, folder)
    if folder == nil then
      local listing = K.run("rex-workspaces", { "repos", "--json" }, { timeout = 20 })
      if not (listing and listing.ok) then error("rex-workspaces repos failed", 0) end
      local items = {}
      for _, path in ipairs(rex.json.decode(listing.stdout) or {}) do
        table.insert(items, { id = path, title = path:match("([^/]+)$"), subtitle = K.short_path(path), icon = "folder" })
      end
      local why
      if #items == 0 then
        folder, why = rex.ui.input{ title = "New workspace", placeholder = "Folder path (set repo_roots to pick from your repos)" }
      else
        folder, why = rex.ui.pick{ title = "New workspace", placeholder = "Pick a repo or type a folder path",
          items = items, allow_other = true }
      end
      if folder == nil then return K.unanswered(why) end
      if type(folder) == "table" then folder = folder.text end
    end
    if not folder or folder == "" then error("give a workspace folder", 0) end
    if folder:sub(1, 1) ~= "/" and folder:sub(1, 1) ~= "~" then
      folder = K.focused_folder(ctx) .. "/" .. folder
    end
    local added = K.run("rex-workspaces", { "add", "--json", "--", folder }, { timeout = 20 })
    if not (added and added.ok) then
      local reason = (added and added.stderr or "rex-workspaces add failed"):gsub("%s+$", "")
      error(reason, 0)
    end
    local workspace = rex.json.decode(added.stdout)
    if ctx.client_id then
      local view = K.rex_cli({ "session", "inspect", workspace.session, "--json" }, { timeout = 10 })
      if not (view and view.ok) then error("could not inspect the new workspace: " .. ((view and view.stderr) or ""), 0) end
      local session = rex.json.decode(view.stdout)
      rex.client.queue("session.select", { session_id = workspace.session, window_id = session.active_window_id })
    end
    return workspace
  end

  K.action{
    name = "new_workspace",
    title = "New Workspace…",
    category = "Agents",
    description = "Opens a workspace: a session tied to a folder, kept open, where new agent tabs start in that folder.",
    args = { folder = "string?" },
    run = function(ctx, args) return new_workspace(ctx, args.folder) end,
  }

  -- The New menu: a new terminal, an agent, a session or a workspace.
  K.action{
    name = "new_menu",
    title = "New Terminal, Agent, Session or Workspace…",
    category = "Agents",
    run = function(ctx)
      local items = { { id = "terminal", title = "Terminal", icon = "terminal" } }
      for _, agent in ipairs(AGENTS) do
        table.insert(items, { id = agent.name, title = agent.title:gsub("^New ", ""):gsub(" Tab", ""), icon = "code" })
      end
      for index, entry in ipairs(K.settings.new_menu_entries) do
        table.insert(items, { id = "entry:" .. index, title = entry.title, icon = "code" })
      end
      table.insert(items, { id = "session", title = "Session", icon = "plus" })
      table.insert(items, { id = "workspace", title = "Workspace…", icon = "folder" })
      local choice, why = rex.ui.pick{ title = "New", items = items }
      if choice == nil then return K.unanswered(why) end
      if choice == "terminal" then
        return K.open_tab(ctx, nil, K.focused_folder(ctx))
      elseif choice == "session" then
        rex.client.queue("session.new")
        return
      elseif choice == "workspace" then
        return new_workspace(ctx)
      end
      local entry = tonumber(choice:match("^entry:(%d+)$"))
      if entry then return open_entry_tab(ctx, K.settings.new_menu_entries[entry]) end
      for _, agent in ipairs(AGENTS) do
        if agent.name == choice then return K.open_agent_tab(ctx, { agent.kind }) end
      end
    end,
  }
end

return M
