-- Every binding the kit makes, in one table. `name` is what setup({ keys = { <name> = "cmd+k" | false } }) overrides;
-- `key` is the default (false: unbound until the user gives one); `action` is a kit action (registered as
-- kit_<action>) or, when it contains a ".", a Rex built-in. The user's own bindings made after setup() win over these.
local M = {}

M.bindings = {
  { name = "new_claude", key = "shift+cmd+c", action = "new_claude" },
  { name = "new_codex", key = "shift+cmd+x", action = "new_codex" },
  { name = "new_gemini", key = "shift+cmd+g", action = "new_gemini" },
  { name = "new_copilot", key = "shift+cmd+k", action = "new_copilot" },
  { name = "new_workspace", key = false, action = "new_workspace" },
  { name = "new_menu", key = "cmd+n", action = "new_menu" },
  { name = "set_tab_group", key = "cmd+g", action = "set_tab_group" },
  { name = "open_clipboard_file", key = "shift+cmd+o", action = "open_clipboard_file" },
  { name = "agent_history", key = "shift+cmd+h", action = "agent_history" },
  { name = "my_subagents", key = "shift+cmd+a", action = "my_subagents" },
  { name = "show_subagents_panel", key = "alt+cmd+a", action = "show_subagents_panel" },
  { name = "close_or_hide_subagent", key = "cmd+w", action = "close_or_hide_subagent" },
  { name = "confirm_stop_subagent", key = false, action = "confirm_stop_subagent" },
  { name = "copy_reference", key = "alt+cmd+c", action = "copy_reference" },
  { name = "agent_next", key = "cmd+]", action = "agent_next" },
  { name = "agent_previous", key = "cmd+[", action = "agent_previous" },
  { name = "undo", key = "cmd+z", action = "send_text", args = { text = "\31" } },                  -- ^_: undo in readline, Claude Code and Codex
  { name = "delete_word", key = "alt+backspace", action = "send_text", args = { text = "\23" } },   -- ^W: delete the word before the cursor
  { name = "model_picker", key = "alt+p", action = "send_text", args = { text = "\27p" } },         -- ESC p: Claude Code's model picker (Option+P otherwise types π)
  { name = "history_back", key = "shift+cmd+left", action = "client.navigate.back" },
  { name = "history_forward", key = "shift+cmd+right", action = "client.navigate.forward" },
  { name = "history_back_alt", key = "shift+cmd+[Comma]", action = "client.navigate.back" },
  { name = "history_forward_alt", key = "shift+cmd+[Period]", action = "client.navigate.forward" },
  { name = "session_previous", key = "alt+cmd+[", action = "session.previous" },
  { name = "session_next", key = "alt+cmd+]", action = "session.next" },
  { name = "close_pane", key = "shift+cmd+w", action = "pane.close" },
  { name = "toggle_sidebar", key = "cmd+b", action = "client.sidebar.toggle" },
  { name = "tab_move_backward", key = "alt+cmd+up", action = "client.tab.move.backward" },
  { name = "tab_move_forward", key = "alt+cmd+down", action = "client.tab.move.forward" },
  { name = "tab_move_to_previous_session", key = "alt+cmd+left", action = "client.tab.move_to_previous_session" },
  { name = "tab_move_to_next_session", key = "alt+cmd+right", action = "client.tab.move_to_next_session" },
  { name = "rename_tab", key = "f2", action = "client.tab.rename" },
  { name = "rename_session", key = "shift+f2", action = "session.rename" },
}

-- ctrl+1..9: go to the Nth session.
for index = 1, 9 do
  table.insert(M.bindings, { name = "goto_session_" .. index, key = "ctrl+[Digit" .. index .. "]",
    action = "session_goto", args = { index = index } })
end

function M.names()
  local names = {}
  for _, binding in ipairs(M.bindings) do names[binding.name] = true end
  return names
end

-- `overrides`: { [name] = key string | false }, from the keys option. Rex lets the later binding of a key win, so the
-- defaults nobody overrode go first and the explicit overrides after them: a remap onto another binding's default key
-- takes the key from it.
function M.apply(overrides)
  local function bind(binding, key)
    local action = binding.action:find(".", 1, true) and binding.action or ("kit_" .. binding.action)
    if binding.args then rex.bind(key, action, binding.args) else rex.bind(key, action) end
  end
  for _, binding in ipairs(M.bindings) do
    if overrides[binding.name] == nil and binding.key then bind(binding, binding.key) end
  end
  for _, binding in ipairs(M.bindings) do
    local key = overrides[binding.name]
    if key then bind(binding, key) end
  end
end

return M
