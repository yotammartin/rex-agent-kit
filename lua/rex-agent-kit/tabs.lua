-- Tab groups inside a session (bin/rex-tab-groups): a color dot and a name before the tab's title, so they show in
-- the tab list and in Activity. Rex has no tab color or per-tab subtitle, so the title carries the group.
local M = {}

local GROUP_COLORS = {
  { "🟢", "Green" }, { "🔵", "Blue" }, { "🟣", "Purple" }, { "🟠", "Orange" },
  { "🔴", "Red" }, { "🟡", "Yellow" }, { "🟤", "Brown" }, { "⚫", "Black" },
}

function M.install(K)
  local function tab_groups(args)
    local result = K.run("rex-tab-groups", args, { timeout = 10 })
    if not (result and result.ok) then
      error("rex-tab-groups " .. args[1] .. " failed: " .. ((result and result.stderr) or "no result"), 0)
    end
    return (result.stdout:gsub("\n$", ""))
  end

  local function pick_group_color()
    local items = {}
    for _, color in ipairs(GROUP_COLORS) do table.insert(items, { id = color[1], title = color[1] .. "  " .. color[2] }) end
    local choice, why = rex.ui.pick{ title = "Group color", items = items }
    if choice == nil then K.unanswered(why) end
    return choice
  end

  -- The tab's title without a group: its own label, else (auto) the program's title that Rex shows.
  local function tab_base_title(session_id, window_id, block_id)
    local inspected = K.rex_cli({ "window", "inspect", "-s", session_id, window_id, "--json" }, { timeout = 10 })
    if not (inspected and inspected.ok) then error("could not inspect the tab: " .. ((inspected and inspected.stderr) or ""), 0) end
    local label = (rex.json.decode(inspected.stdout) or {}).label or ""
    if label ~= "" and not label:match("^Window %x+$") then return label, false end
    local title = rex.block.call(K.TERMINAL, "title", { block_id = block_id })
    return (title and title.title ~= "" and title.title) or "Terminal", true
  end

  local function set_tab_group(ctx)
    if not ctx.block_id then error("focus a tab first", 0) end
    local inspected = K.rex_cli({ "block", "inspect", ctx.block_id, "--json" }, { timeout = 10 })
    if not (inspected and inspected.ok) then error("could not inspect the tab: " .. ((inspected and inspected.stderr) or ""), 0) end
    local described = rex.json.decode(inspected.stdout)
    local session, window = described.session_id, described.block.window_id
    local record = rex.json.decode(tab_groups({ "get", window })) or {}
    local groups = rex.json.decode(tab_groups({ "list", session })) or {}
    local items = {}
    for index, group in ipairs(groups) do
      table.insert(items, { id = "group:" .. index, title = group.color .. "  " .. group.name })
    end
    table.insert(items, { id = "new", title = "New group…", icon = "plus" })
    if record.name then table.insert(items, { id = "remove", title = "Remove from " .. record.color .. " " .. record.name }) end
    local choice, why = rex.ui.pick{ title = "Tab group", placeholder = "Pick a group or type a new one", items = items,
      allow_other = true }
    if choice == nil then return K.unanswered(why) end

    if choice == "remove" then
      tab_groups({ "unassign", window })
      local label = record.auto and "" or record.base
      rex.session.set_window_label{ session_id = session, window_id = window, label = label }
      return { window_id = window, group = nil }
    end

    local name, color
    if type(choice) == "table" then
      name = choice.text
    elseif choice == "new" then
      local typed, input_why = rex.ui.input{ title = "New tab group", placeholder = "Group name, e.g. eval" }
      if typed == nil then return K.unanswered(input_why) end
      name = typed
    else
      local group = groups[tonumber(choice:match("^group:(%d+)$"))]
      name, color = group.name, group.color
    end
    name = (name or ""):gsub("^%s+", ""):gsub("%s+$", "")
    if name == "" then error("give a group name", 0) end
    if color == nil then
      for _, group in ipairs(groups) do if group.name == name then color = group.color end end
    end
    color = color or pick_group_color()
    if color == nil then return end

    local base, auto = record.base, record.auto
    if base == nil then base, auto = tab_base_title(session, window, ctx.block_id) end
    local label = tab_groups({ "assign", session, window, name, color, base, auto and "1" or "0" })
    rex.session.set_window_label{ session_id = session, window_id = window, label = label }
    return { window_id = window, group = name, label = label }
  end

  K.action{
    name = "set_tab_group",
    title = "Set Tab Group…",
    category = "Tabs",
    description = "Puts the focused tab in a group inside its session: a color dot and the group's name before its title.",
    run = set_tab_group,
  }
end

return M
