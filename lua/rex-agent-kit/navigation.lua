-- Moving between agents and sessions, and keys that send exact bytes to the focused terminal.
local M = {}

function M.install(K)
  -- The next or previous pane running an agent (a program that reports its status) in this session.
  local function agent_blocks()
    local view = rex.session.view{} or { windows = {} }
    local blocks = {}
    for _, window in ipairs(view.windows) do
      for _, layer in ipairs(window.layers or {}) do
        for _, block in ipairs(layer.blocks or {}) do
          if block.creator_name == K.TERMINAL then
            local status = rex.block.call(K.TERMINAL, "program_status", { block_id = block.block_id })
            if status and status.records and #status.records > 0 then table.insert(blocks, block.block_id) end
          end
        end
      end
    end
    return blocks
  end

  local function focus_agent(ctx, step)
    local blocks = agent_blocks()
    if #blocks == 0 then return end
    local at = 0
    for i, block in ipairs(blocks) do
      if block == ctx.block_id then at = i end
    end
    if at == 0 and step < 0 then at = 1 end
    local target = blocks[(at - 1 + step) % #blocks + 1]
    local _, err = rex.session.focus_block{ block_id = target }
    if err ~= nil then error(err, 0) end
    return { block_id = target }
  end

  K.action{ name = "agent_next", title = "Next Agent", category = "Agents",
    run = function(ctx) return focus_agent(ctx, 1) end }
  K.action{ name = "agent_previous", title = "Previous Agent", category = "Agents",
    run = function(ctx) return focus_agent(ctx, -1) end }

  K.action{
    name = "session_goto",
    title = "Go to Session by Number",
    args = { index = "integer" },
    run = function(ctx, args)
      local sessions = rex.call("session.list") or { sessions = {} }
      local session = sessions.sessions[args.index]
      if session == nil then return end
      rex.client.queue("session.select", { session_id = session.session_id })
    end,
  }

  K.action{
    name = "send_text",
    title = "Send Text to Terminal",
    args = { text = "string" },
    run = function(ctx, args)
      local _, err = rex.block.call(K.TERMINAL, "write", { block_id = ctx.block_id, data = args.text })
      if err ~= nil then error(err, 0) end
    end,
  }
end

return M
