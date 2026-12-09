-- The sub-agents panel's refresh in one server round trip: for each of rex.args.blocks that is still open, its
-- session, window (absent while detached), OSC 7501 status records and terminal title. Returns
-- { blocks = { [block_id] = { session, window, records, title, status_failed } } }; a block missing from it is gone.
local wanted = {}
for _, block in ipairs(rex.args.blocks or {}) do wanted[block] = true end

local found = {}
local sessions = rex.call("session.list", {}) or {}
for _, session in ipairs(sessions.sessions or {}) do
  local listed = rex.call("session.list_blocks", { session_id = session.session_id }) or {}
  for _, block in ipairs(listed.blocks or {}) do
    if wanted[block.block_id] then
      local function method(name)
        return rex.call("block.method", { session_id = session.session_id, block_id = block.block_id, method = name })
      end
      local status = method("program_status")
      local title = method("title")
      found[block.block_id] = {
        session = session.session_id,
        window = block.window_id,
        records = status and status.records or nil,
        status_failed = status == nil,
        title = title and title.title or "",
      }
    end
  end
end
return { blocks = found }
