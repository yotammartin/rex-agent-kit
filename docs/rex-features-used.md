# What the kit uses from Rex

The kit is a user of Rex's public surface and restates none of it. Rex's documentation, for each item below, is at
https://www.superlogical.com/rex/docs.

- **`init.lua` and the Lua API.** The loader block `require`s the kit from `~/.config/rex/init.lua`. The kit calls
  `rex.action`, `rex.bind`, `rex.exec`, `rex.json`, `rex.ui.pick` and `rex.ui.input`, `rex.session`, `rex.block`,
  `rex.layout`, `rex.client.queue` and `rex.log`. `rex config check` validates the config; `rex config reload` applies
  an edit; `rex do <action>` and `rex actions` run and list actions.
- **Sessions, windows and blocks.** Workspaces are sessions; agent tabs are windows. A child agent is a detached block
  (`session.new_block` through `rex api call`) that sits in no window until it is shown; `rex block`, `rex window`,
  `rex session`, `rex run`, `rex split`, `rex focus` and `rex capture` manage and read them. `session.undo_close`
  backs the keeper's close guards.
- **Program status.** An agent reports `idle`, `working`, `done`, `blocked` or `error` over OSC 7501; the kit reads it
  with `rex block call -b <block> program_status` and the event stream, for `rex-wait`, `rex-watch` and the panel.
- **The Rex app, through Remote Control.** Selecting a tab or focusing a pane for the person, via client actions such as
  `session.select`. Without Remote Control on, those actions have no effect.
- **The terminal's graphics.** The panel draws agent icons with the kitty graphics protocol, from the glyphs in
  Rex.app's resource bundle, and falls back to text glyphs.
- **`rex skill setup`.** The `skill` feature stages Rex's own Claude skill in a scratch profile and copies only
  `skills/rex` to `~/.claude/skills/rex`.
- **Environment.** `$REX_BLOCK`, `$REX_SESSION` and `$REX_SERVER`, and an optional `$REX_CLI` to name the CLI.
