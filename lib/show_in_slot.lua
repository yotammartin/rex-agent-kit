-- rex-child show's layout step, in one server round trip: put a child below its parent's sub-agents panel.
-- Args: s (session), block (the child), owner (the panel's parent), panel, current (the child shown there now, or ""),
-- ratio (the panel's share of its column). Returns { status = "shown" | "already" | "no_panel", window = <owner's tab>,
-- settle = true when a new split was made }. With settle=1 (and s, block, panel, ratio) it only fixes the split's size.
local a = rex.args
local view, err = rex.call("session.view", { session_id = a.s })
if view == nil then error(err, 0) end

local window_of = {}
for _, window in ipairs(view.windows or {}) do
  for _, layer in ipairs(window.layers or {}) do
    for _, block in ipairs(layer.blocks or {}) do window_of[block.block_id] = window.window_id end
  end
end

local function call(method, params)
  params.session_id = a.s
  local result, failure = rex.call(method, params)
  if result == nil then error(method .. ": " .. tostring(failure), 0) end
  return result
end

-- The ratio of the vertical split with `before` directly above `after`, or -1.
local function split_ratio(before, after)
  local found = -1
  local function walk(node)
    if node == nil or node.split == nil then return end
    local split = node.split
    if split.direction == "vertical" and split.before.block_id == before and split.after.block_id == after then
      found = split.ratio
    end
    walk(split.before)
    walk(split.after)
  end
  local now = rex.call("session.view", { session_id = a.s }) or { windows = {} }
  for _, window in ipairs(now.windows or {}) do
    for _, layer in ipairs(window.layers or {}) do walk(layer.layout) end
  end
  return found
end

if a.settle == 1 then
  -- An app showing the tab sets a new split to half and half once it lays out the new pane, some 25-50 ms after the
  -- move: set the border again after that. Run detached (settle=1) by rex-child show, which has returned by then.
  local corrected = false
  for _ = 1, 20 do
    if math.abs(split_ratio(a.panel, a.block) - a.ratio) > 0.02 then
      call("session.resize_pane", { direction = "vertical", before_block_id = a.panel, after_block_id = a.block,
        ratio = a.ratio })
      corrected = true
    elseif corrected then
      break
    end
    rex.sleep(0.025)
  end
  return { status = corrected and "resized" or "held" }
end

local window = window_of[a.owner]
if window == nil or window_of[a.panel] ~= window then return { status = "no_panel" } end
if window_of[a.block] == window and a.current == a.block then return { status = "already", window = window } end

if a.current ~= "" and a.current ~= a.block and window_of[a.current] == window then
  -- Into the old child's place, then the old one out: the panel keeps its height, nothing else moves.
  call("session.move_block", { block_id = a.block, anchor_block_id = a.current, direction = "vertical" })
  call("session.detach_block", { block_id = a.current })
  return { status = "shown", window = window }
end
call("session.move_block", { block_id = a.block, anchor_block_id = a.panel, direction = "vertical", side = "after",
  ratio = a.ratio })
return { status = "shown", window = window, settle = true }
