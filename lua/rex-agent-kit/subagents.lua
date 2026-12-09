-- Sub-agents: the list of a focused agent's children (the same list as the panel on the right of its pane), showing and
-- hiding them, the stop questions the workspace keeper asks, and Copy Agent Reference.
local M = {}

function M.install(K)
  -- ⌘⇧A: the focused agent's sub-agents (the same list as the panel on the right of its pane), with their live
  -- status; the chosen one opens as its own tab (bin/rex-child open). Works from a child's tab and from the panel.
  -- With none, a one-row notice that closes itself after a few seconds (Rex has no toast for config actions).
  -- `block` lists another parent's; `pick` (a child block ID) skips the picker.
  K.action{
    name = "my_subagents",
    title = "My Sub-agents…",
    category = "Agents",
    description = "The focused agent's sub-agents, with their status. Picking one opens it as its own tab.",
    args = { pick = "string?", block = "string?" },
    run = function(ctx, args)
      local parent = args.block or ctx.block_id
      local rows = {}
      if parent ~= nil then
        local listing = K.run("rex-children", { "--json", "--tab", parent }, { timeout = 20 })
        if not (listing and listing.ok) then error("rex-children failed: " .. ((listing and listing.stderr) or ""), 0) end
        rows = rex.json.decode(listing.stdout) or {}
      end
      -- Sub-agents whose parent closed, from any tab: each can be opened or stopped.
      local orphan_listing = K.run("rex-children", { "--json", "--orphans" }, { timeout = 20 })
      local orphans = (orphan_listing and orphan_listing.ok and rex.json.decode(orphan_listing.stdout)) or {}
      if #rows == 0 and #orphans == 0 then
        if args.pick == nil then
          local _, why = rex.ui.pick{ title = "Sub-agents", timeout = 3,
            items = { { id = "none", title = "No sub-agents in this tab", icon = "person" } } }
          if why and why ~= "timeout" then K.unanswered(why) end
        end
        return { listed = 0 }
      end
      local by_block, items = {}, {}
      local function add(row, orphan)
        if by_block[row.block] ~= nil then return end  -- listed once, even if both listings name it
        by_block[row.block] = row
        local kind = K.AGENT_KINDS[row.kind] or { name = row.kind, icon = "terminal" }
        local state = row.state
        if row.kind_detail then state = state .. " · " .. row.kind_detail end
        local title = row.title
        if title == nil or title == "" then title = row.label end
        if (row.depth or 0) > 0 then title = string.rep("  ", row.depth - 1) .. "└ " .. title end
        local subtitle = kind.name .. " · " .. row.label .. " · " .. (K.short_path(row.cwd) or "?")
        if orphan then subtitle = "Orphaned, of " .. row.orphan_of .. " · " .. subtitle end
        table.insert(items, { id = row.block, title = title, subtitle = subtitle, detail = state, icon = kind.icon })
      end
      for _, row in ipairs(rows) do add(row, false) end
      for _, row in ipairs(orphans) do
        row.orphan = true
        add(row, true)
      end
      local choice, why = args.pick, nil
      if choice == nil then
        choice, why = rex.ui.pick{ title = "Sub-agents", placeholder = "Filter sub-agents (orphaned last)", items = items }
      end
      if choice == nil then return K.unanswered(why) end
      local row = by_block[choice]
      if row == nil then error("no sub-agent " .. choice, 0) end
      if row.orphan and args.pick == nil then
        local action, why2 = rex.ui.pick{ title = row.label .. " (orphaned, of " .. row.orphan_of .. ")", items = {
          { id = "open", title = "Open " .. row.label, subtitle = "Show it as its own tab", icon = "terminal" },
          { id = "stop", title = "Stop " .. row.label, subtitle = "Ends the agent for good", icon = "clock" },
        } }
        if action == nil then return K.unanswered(why2) end
        if action == "stop" then
          local stopped = K.run("rex-child", { "stop", row.block }, { timeout = 20 })
          if not (stopped and stopped.ok) then error("rex-child stop failed: " .. ((stopped and stopped.stderr) or ""), 0) end
          return { stopped = row.block }
        end
      end
      local opened = K.run("rex-child", { "open", row.block }, { timeout = 20 })
      if not (opened and opened.ok) then error("rex-child open failed: " .. ((opened and opened.stderr) or ""), 0) end
      local tab = rex.json.decode(opened.stdout)
      if ctx.client_id then
        rex.client.queue("session.select", { session_id = tab.session_id, window_id = tab.window_id })
      end
      return { opened = row.block, label = row.label, listed = #items }
    end,
  }

  -- ⌥⌘A: bring back the focused agent's sub-agents panel after it was closed.
  K.action{
    name = "show_subagents_panel",
    title = "Show Sub-agents Panel",
    category = "Agents",
    description = "Reopen the sub-agents panel on the right of the focused agent's pane.",
    run = function(ctx)
      if ctx.block_id == nil then error("no focused pane", 0) end
      local owner = K.run("rex-child", { "main", ctx.block_id }, { timeout = 10 })
      if not (owner and owner.ok) then
        rex.ui.pick{ title = "Sub-agents", timeout = 3,
          items = { { id = "none", title = "This agent has no sub-agents", icon = "person" } } }
        return { shown = false }
      end
      local block = owner.stdout:gsub("%s+$", "")
      local done = K.run("rex-child", { "panel", block }, { timeout = 20 })
      if not (done and done.ok) then error("rex-child panel failed: " .. ((done and done.stderr) or ""), 0) end
      return { shown = true, parent = block }
    end,
  }

  -- ⌘W: on a sub-agent's tab or its pane below the sub-agents panel, put the agent back in the background (it keeps running and stays in its parent's panel)
  -- and go back to the parent's tab; anywhere else, Rex's usual Close (the focused pane, else the tab). The tab's ×
  -- button and ⌘⇧W can't be rebound: with the workspace keeper on (opt-in), its guard (`rex-child guard`) undoes those
  -- closes on a sub-agent's tab, hides the agent, and runs kit_confirm_stop_subagent below. Without the keeper they
  -- end the agent.
  K.action{
    name = "close_or_hide_subagent",
    title = "Close, or Hide a Sub-agent's Tab",
    category = "Agents",
    run = function(ctx)
      if ctx.block_id then
        local hidden = K.run("rex-child", { "hide", ctx.block_id }, { timeout = 20 })
        if hidden and hidden.ok then return { hidden = ctx.block_id } end
        if hidden and hidden.code ~= 1 then error("rex-child hide failed: " .. (hidden.stderr or ""), 0) end
      end
      rex.client.queue("client.close")
    end,
  }

  -- Asked by the workspace keeper (`rex-child check-orphans`) when an agent that has sub-agents closes: stop them all, or
  -- keep them running (then listed as Orphaned in ⌘⇧A). Without an answer within a minute they keep running.
  K.action{
    name = "confirm_stop_orphans",
    title = "Stop a Closed Agent's Sub-agents…",
    category = "Agents",
    args = { parent = "string", name = "string", count = "number" },
    run = function(ctx, args)
      local noun = args.count == 1 and "sub-agent" or "sub-agents"
      local choice, why = rex.ui.pick{ title = "Stop " .. args.count .. " " .. noun .. " of " .. args.name .. "?",
        timeout = 60, items = {
          { id = "stop", title = "Stop all", subtitle = "Ends every sub-agent it left running", icon = "terminal" },
          { id = "keep", title = "Keep running", subtitle = "Listed as Orphaned in My Sub-agents (⌘⇧A)", icon = "clock" },
        } }
      if choice ~= "stop" then
        if why and why ~= "timeout" and why ~= "cancelled" then K.unanswered(why) end
        return { kept = args.parent }
      end
      local stopped = K.run("rex-child", { "stop-tree", args.parent }, { timeout = 30 })
      if not (stopped and stopped.ok) then error("rex-child stop-tree failed: " .. ((stopped and stopped.stderr) or ""), 0) end
      return { stopped = args.parent }
    end,
  }

  -- Asks whether to stop a sub-agent. Without an answer (cancel, or a minute passing) it keeps running.
  K.action{
    name = "confirm_stop_subagent",
    title = "Stop a Sub-agent…",
    category = "Agents",
    description = "Pick a sub-agent of the focused agent and confirm stopping it for good.",
    args = { block = "string?", name = "string?" },
    run = function(ctx, args)
      local block, name = args.block, args.name
      if block == nil then
        local parent = ctx.block_id
        if parent == nil then error("no focused pane", 0) end
        local listing = K.run("rex-children", { "--json", "--tab", parent }, { timeout = 20 })
        if not (listing and listing.ok) then error("rex-children failed: " .. ((listing and listing.stderr) or ""), 0) end
        local items, labels = {}, {}
        for _, row in ipairs(rex.json.decode(listing.stdout) or {}) do
          if labels[row.block] ~= nil then goto continue end
          labels[row.block] = row.label
          table.insert(items, { id = row.block, title = row.label, detail = row.state,
            icon = (K.AGENT_KINDS[row.kind] or { icon = "terminal" }).icon })
          ::continue::
        end
        if #items == 0 then return { listed = 0 } end
        local why
        block, why = rex.ui.pick{ title = "Stop which sub-agent?", items = items }
        if block == nil then return K.unanswered(why) end
        name = labels[block]
      end
      local title = "Stop " .. (name or block) .. "?"
      if args.block then title = (name or block) .. " is still running, hidden. Stop it?" end
      name = name or block
      local choice, why = rex.ui.pick{ title = title, timeout = 60,
        items = {
          { id = "keep", title = "Keep it running", subtitle = "It stays in the sub-agents panel", icon = "clock" },
          { id = "stop", title = "Stop " .. name, subtitle = "Ends the agent for good", icon = "terminal" },
        } }
      if choice ~= "stop" then
        if why and why ~= "timeout" and why ~= "cancelled" then K.unanswered(why) end
        return { kept = block }
      end
      local stopped = K.run("rex-child", { "stop", block }, { timeout = 20 })
      if not (stopped and stopped.ok) then error("rex-child stop failed: " .. ((stopped and stopped.stderr) or ""), 0) end
      return { stopped = block }
    end,
  }

  -- ⌥⌘C: copy the focused agent's reference, "<tab name> [<short block ID>]", to paste into a message for an
  -- orchestrator; rex-send, rex-wait and rex-children accept it. `block` copies another block's.
  K.action{
    name = "copy_reference",
    title = "Copy Agent Reference",
    category = "Agents",
    description = "Copies \"<tab name> [<short block ID>]\" for the focused pane, for rex-send and rex-wait.",
    args = { block = "string?" },
    run = function(ctx, args)
      local block = args.block or ctx.block_id
      if block == nil then error("no focused pane", 0) end
      local ref = K.run("rex-ref", { block }, { timeout = 10 })
      if not (ref and ref.ok) then error("rex-ref failed: " .. ((ref and ref.stderr) or ""), 0) end
      local text = ref.stdout:gsub("%s+$", "")
      local copied = rex.exec({ "/usr/bin/pbcopy" }, { stdin = text })
      if not (copied and copied.ok) then error("pbcopy failed", 0) end
      return { copied = text }
    end,
  }
end

return M
