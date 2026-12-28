-- Opening a file in a viewer tab, and Agent History.
local M = {}

local function age(millis)
  local seconds = os.time() - math.floor(millis / 1000)
  if seconds < 3600 then return math.max(1, math.floor(seconds / 60)) .. "m" end
  if seconds < 86400 then return math.floor(seconds / 3600) .. "h" end
  return math.floor(seconds / 86400) .. "d"
end

-- "PR api#12, web#7 · claude · ~/work": the pull requests the conversation created come first, so they show and filter.
local function subtitle(conversation, path)
  local where = conversation.kind .. " · " .. (path or "?")
  local prs = {}
  for _, pr in ipairs(conversation.prs or {}) do
    table.insert(prs, (pr.repo:match("[^/]+$")) .. "#" .. math.floor(pr.number))
  end
  if #prs == 0 then return where end
  return "PR " .. table.concat(prs, ", ") .. " · " .. where
end

local function resume_args(conversation)
  if conversation.kind == "codex" then return { "codex", "resume", conversation.id } end
  return { conversation.kind, "--resume", conversation.id }
end

function M.install(K)
  -- The clipboard (or `file`), when it is one absolute path to an existing file, opens in a viewer tab.
  K.action{
    name = "open_clipboard_file",
    title = "Open Clipboard File in a Viewer Tab",
    args = { file = "string?" },
    run = function(ctx, args)
      local path = args.file
      if path == nil then
        local clipboard = rex.exec({ "/usr/bin/pbpaste" })
        path = clipboard and clipboard.ok and clipboard.stdout:gsub("\r?\n$", "") or ""
      end
      if path:sub(1, 1) ~= "/" or path:find("[\n%z]") then
        error("the clipboard is not an absolute file path", 0)
      end
      local is_file = rex.exec({ "/bin/test", "-f", path })
      if not (is_file and is_file.ok) then error("not a file: " .. path, 0) end
      local lower = path:lower()
      local command
      if lower:match("%.md$") or lower:match("%.markdown$") then
        command = K.tool_argv("rex-md", { path })
      else
        command = { "less", path }
      end
      local folder = path:match("^(.*)/")
      return K.open_tab(ctx, command, folder ~= "" and folder or "/")
    end,
  }

  -- The open tab whose program has the conversation id in its arguments, or nil.
  local function block_running(conversation)
    local found = K.run("rex-find-conversation", { conversation }, { timeout = 20 })
    if not (found and found.ok) then
      error("rex-find-conversation failed: " .. ((found and found.stderr) or "no result"), 0)
    end
    if found.stdout:match("^%s*$") then return nil end
    return rex.json.decode(found.stdout)
  end

  -- Past Claude, Codex and Gemini conversations; the chosen one is focused if a tab runs it, else resumed.
  K.action{
    name = "agent_history",
    title = "Agent History…",
    category = "Agents",
    description = "Past Claude, Codex and Gemini conversations, found by tab name, folder or a pull request they created. "
      .. "Picking one focuses its tab, or resumes it in a new tab.",
    args = { pick = "string?" },
    run = function(ctx, args)
      local listing = K.run("rex-history", { "2000" }, { timeout = 25 })
      if not (listing and listing.ok) then error("rex-history failed: " .. ((listing and listing.stderr) or ""), 0) end
      local conversations = rex.json.decode(listing.stdout) or {}
      local by_id, items = {}, {}
      for _, conversation in ipairs(conversations) do
        local id = conversation.kind .. ":" .. conversation.id
        if not by_id[id] then
          by_id[id] = conversation
          table.insert(items, {
            id = id,
            title = conversation.title,
            subtitle = subtitle(conversation, K.short_path(conversation.cwd)),
            detail = age(conversation.updated),
            icon = #(conversation.prs or {}) > 0 and "branch" or "clock",
          })
        end
      end
      local choice, why = args.pick, nil
      if choice == nil then
        choice, why = rex.ui.pick{ title = "Agent history", placeholder = "Filter conversations", items = items }
      end
      if choice == nil then return K.unanswered(why) end
      local conversation = by_id[choice]
      if conversation == nil then error("no conversation " .. choice, 0) end
      local open = block_running(conversation.id)
      if open and open.window_id == nil then  -- a sub-agent in the background: open it as a tab
        local opened = K.run("rex-child", { "open", open.block_id }, { timeout = 20 })
        if not (opened and opened.ok) then error("rex-child open failed: " .. ((opened and opened.stderr) or ""), 0) end
        local tab = rex.json.decode(opened.stdout)
        if ctx.client_id then rex.client.queue("session.select", { session_id = tab.session_id, window_id = tab.window_id }) end
        return { opened = open.block_id }
      end
      if open then
        local focused = K.rex_cli({ "focus", "-s", open.session_id, open.block_id }, { timeout = 10 })
        if focused and focused.ok then
          if ctx.client_id and open.session_id ~= K.session_of(ctx) then
            rex.client.queue("session.select", { session_id = open.session_id, window_id = open.window_id })
          end
          return { focused = open.block_id }
        end
        if not focused or focused.code ~= 3 then
          error("rex focus failed: " .. ((focused and focused.stderr) or "no result"), 0)
        end
      end
      local cwd = conversation.cwd
      if not (cwd and rex.exec({ "/bin/test", "-d", cwd }).ok) then cwd = K.HOME end
      local tab = K.open_agent_tab(ctx, resume_args(conversation), cwd)
      if conversation.named then  -- Rex would show the agent's own title instead of the name the tab was given
        rex.session.set_window_label{ session_id = K.session_of(ctx), window_id = tab.window_id, label = conversation.title }
      end
      return tab
    end,
  }
end

return M
