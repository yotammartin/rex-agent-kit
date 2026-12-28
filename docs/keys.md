# Keys

Every binding the kit makes, from the table in `lua/rex-agent-kit/keys.lua`. Override a binding in
`~/.config/rex/rex-agent-kit.lua` with `keys = { <name> = "cmd+shift+k" }`, or `<name> = false` to unbind it. Your own
`rex.bind` calls after the kit's loader block also win. Actions named `kit_*` run from the command palette or
`rex do kit_<name>` too; the names in the last column without `kit_` are Rex's built-in actions.

| Name | Default | Action | What it does |
|---|---|---|---|
| `new_claude` | `shift+cmd+c` | `kit_new_claude` | New tab running `rex-agent claude` in the workspace's folder (else the focused pane's). |
| `new_codex` | `shift+cmd+x` | `kit_new_codex` | Same for Codex. |
| `new_gemini` | `shift+cmd+g` | `kit_new_gemini` | Same for Gemini (`agy`). |
| `new_copilot` | `shift+cmd+k` | `kit_new_copilot` | Same for the GitHub Copilot CLI. |
| `new_workspace` | unbound | `kit_new_workspace` | Pick a git repo under `repo_roots`, or type a folder, and open it as a workspace. |
| `new_menu` | `cmd+n` | `kit_new_menu` | Pick: terminal, an agent (plus any `new_menu_entries`), session or workspace. |
| `set_tab_group` | `cmd+g` | `kit_set_tab_group` | Put the focused tab in a group inside its session: a color dot and the group's name before its title. |
| `open_clipboard_file` | `shift+cmd+o` | `kit_open_clipboard_file` | Open the file whose absolute path is on the clipboard in a viewer tab: Markdown in `rex-md`, anything else in `less`. Takes `file=/abs/path`. |
| `agent_history` | `shift+cmd+h` | `kit_agent_history` | Pick a past Claude, Codex or Gemini conversation, by tab name, folder or the number of a pull request it created: focuses the pane already running it, else resumes it in a new tab. |
| `my_subagents` | `shift+cmd+a` | `kit_my_subagents` | The focused agent's sub-agents with live status; picking one opens it as its own tab. Orphaned ones (parent closed, kept running) are listed below, each with Open or Stop. |
| `show_subagents_panel` | `alt+cmd+a` | `kit_show_subagents_panel` | Reopen the sub-agents panel after it was closed. |
| `close_or_hide_subagent` | `cmd+w` | `kit_close_or_hide_subagent` | On a sub-agent's tab, or its pane below the panel: hide it again (it keeps running) and return to the parent. Elsewhere, Rex's usual close. |
| `confirm_stop_subagent` | unbound | `kit_confirm_stop_subagent` | Pick a sub-agent of the focused agent and confirm stopping it for good. |
| `copy_reference` | `alt+cmd+c` | `kit_copy_reference` | Copy `<tab name> [<short block ID>]` for the focused pane, for `rex-send` and `rex-wait`. |
| `agent_next`, `agent_previous` | `cmd+]`, `cmd+[` | `kit_agent_next`, `kit_agent_previous` | Focus the next or previous pane in the session that reports an agent status. |
| `undo` | `cmd+z` | `kit_send_text` | Sends `^_` (undo in readline, Claude Code and Codex). |
| `delete_word` | `alt+backspace` | `kit_send_text` | Sends `^W`. |
| `model_picker` | `alt+p` | `kit_send_text` | Sends `ESC p`, Claude Code's model picker. |
| `history_back`, `history_forward` | `shift+cmd+left`, `shift+cmd+right` | `client.navigate.back`, `.forward` | Back and forward through focus history. |
| `history_back_alt`, `history_forward_alt` | `shift+cmd+[Comma]`, `shift+cmd+[Period]` | same | The same, on ⌘⇧, and ⌘⇧. |
| `session_previous`, `session_next` | `alt+cmd+[`, `alt+cmd+]` | `session.previous`, `session.next` | Previous and next session. |
| `close_pane` | `shift+cmd+w` | `pane.close` | Close the focused pane. |
| `toggle_sidebar` | `cmd+b` | `client.sidebar.toggle` | Toggle the sidebar. |
| `tab_move_backward`, `tab_move_forward` | `alt+cmd+up`, `alt+cmd+down` | `client.tab.move.backward`, `.forward` | Move the tab up or down. |
| `tab_move_to_previous_session`, `tab_move_to_next_session` | `alt+cmd+left`, `alt+cmd+right` | `client.tab.move_to_previous_session`, `client.tab.move_to_next_session` | Move the tab to the previous or next session. |
| `rename_tab`, `rename_session` | `f2`, `shift+f2` | `client.tab.rename`, `session.rename` | Rename the tab or session. |
| `goto_session_1` to `goto_session_9` | `ctrl+[Digit1]` to `ctrl+[Digit9]` | `kit_session_goto` | Go to the Nth session in `rex ls` order. Needs a connected app. |

The sub-agents panel has its own keys while it is focused: ↑/↓ (or j/k) and Enter or a click to show a child below the
panel, `h` or Esc to hide it, `t` to open it as a tab, `x` then `y` to stop it.
