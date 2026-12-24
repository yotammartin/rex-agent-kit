# AGENTS.md

For a coding agent that installs rex-agent-kit for a user, or runs inside a Rex terminal where it is installed. The
kit adds multi-agent workspaces to the Rex terminal (macOS only). The README describes it for people.

## Installing it

The rule: change nothing the user didn't approve. The installer is built for that; use it, never hand edits.

1. Check the basics: macOS, the Rex app, and `rex` on PATH being Rex's CLI (Homebrew's `rex` is an unrelated tool).
   If it isn't, say so and stop; `rex-agent-kit doctor` names the fix.
2. Clone, if the user has no checkout: `git clone https://github.com/yotammartin/rex-agent-kit ~/.local/share/rex-agent-kit`.
3. Run `~/.local/share/rex-agent-kit/bin/rex-agent-kit install --plan`. It writes nothing and prints a JSON array of
   `{feature, action, path, detail, status, done, next}`. `status` is `will-change`, `already-done`, `satisfied-by-user`,
   `needs-reload` or `conflict`; a `conflict` says in `next` what the user must resolve.
4. Show the user the plan in plain words and ask which features they want. The features, each of which touches
   something outside the clone:
   - `init`: a marked block in `~/.config/rex/init.lua`, and the options file `~/.config/rex/rex-agent-kit.lua`.
   - `cli`: links `bin/rex-*` into `~/.local/bin`.
   - `skill`: Rex's Claude skill, into `~/.claude/skills/rex`.
   - `claude-hooks`: SessionStart and Stop hooks in `~/.claude/settings.json`.
   - `workspace-keeper`: a LaunchAgent that keeps workspaces open.
   - `markdown-viewer`: `~/Applications/Rex Markdown.app`, made the default app for Markdown files (the previous
     default is restored by `uninstall`). It changes a system default, so ask before including it.

   `init` is what loads the kit; the others are optional. Don't assume yes for any of them.
5. Apply only their choice: `rex-agent-kit install --yes --only=<their features>` (comma-separated, no spaces). It
   refuses `--yes` without `--only`, and changes nothing when the plan has a conflict. Re-running is safe.
6. Options go in `~/.config/rex/rex-agent-kit.lua` (a Lua file returning a table; the README lists every option). Ask
   the user for `repo_roots` and `workspaces` rather than guessing, and edit only what they tell you. Ask too which
   model and effort each installed agent should start with (`agents.<kind>`): suggest `opus`/`medium` for Claude and
   the agent's own default for the others. The kit sets none unasked.
7. Run `rex config reload`, then `rex-agent-kit publish`, then `rex-agent-kit doctor`. Report every `warn` and
   `problem` with its fix. Remote Control must be on in the Rex app for actions that drive the app; the user turns
   that on, and it is not yours to toggle.

Never edit `~/.config/rex/init.lua` by hand for the kit: the installer inserts the loader block, `uninstall` removes
exactly it, and edits inside it make both refuse. Never turn on an agent's auto-approval mode for the user. Use
`rex-agent-kit uninstall --plan` to preview a removal.

## Using it from a Rex terminal (`$REX_BLOCK` is set)

Run children for bounded tasks whose result you need; each is a full agent session with its own context.

- **Spawn:** `rex-spawn <name> <agent> [flags] "<task>"` from the folder the child should work in. `<agent>` is
  `claude`, `codex`, `gemini` or `copilot`. It prints the child's block ID and returns at once. Give a model and effort
  explicitly when the task needs a specific one, e.g. `rex-spawn fixer claude --model opus --effort high "<task>"` or
  `rex-spawn reviewer codex -m gpt-6.2-sol -c model_reasoning_effort=high "<task>"`. State the outcome, constraints
  and what done looks like once; say not to commit or push if that's yours to do. Don't tell the child how to
  report back.
- **Watch:** right after spawning, run `rex-watch`: in a background monitor if you have one, else `rex-watch --once`,
  which exits after the first batch of changes and remembers it. One line per change: `blocked` (it needs someone: a
  prompt, a modal, an error), `working … resumed`, `done` (its turn ended), `gone`, then `all N children stopped`.
  Waiting on children one by one misses the others. Add `--wait-shells` when a child's job is a long background
  watch, so its idle-with-shells turn end doesn't count as stopped. `rex-watch` never answers a prompt: on `blocked`, read the child
  (`rex capture -b <block> --trim | tail -n 200`) and tell the user, or ask them, unless they told you what to answer.
- **Wait on one:** `rex-wait [--next] <child> [seconds]`. Use `--next` after messaging a child that already finished a
  turn. Exits 0 on done, idle or blocked, 1 on timeout, 3 when gone.
- **Message** (not Copilot children): `rex-send <child> "<message>"` pastes and submits it only when nobody is typing in the child, and gives
  up after 3 minutes without sending (exit 1). Tell the user if it gave up; don't force it. Send only what the
  receiver must act on, batched in one message, and put long content in a file and send the path.
- **List:** `rex-children` (a tree; `--json` for fields, `--direct` for one level). `<child>` accepts a block ID, a
  label or a reference like `fixer [3c62d1]`. `rex-ref [block]` prints yours.
- **Context size:** `rex-context <child>` prints one line, e.g. `fixer [3c62d1] gemini · Gemini 4 Neon (High) · context
  312k / 1.0M (30%) · as of 21:42` (`--json` for fields). Claude, Codex and Gemini agents started by `rex-agent` or
  the kit's tabs.
- **Stop:** `rex-child stop <child>` ends it for good. A child outlives its parent's tab. With the workspace keeper on, the
  user is asked whether to stop the orphaned ones; otherwise they stay running (`rex-children --orphans`).

Children are hidden: they run in no tab until the user opens one from the sub-agents panel. More recipes:
[docs/agent-workflows.md](docs/agent-workflows.md).

## Working on the kit

Tests: `python3 -m unittest discover -s tests`. Defaults live only in `defaults.json`; Lua reads it with `io.open` and
`rex.json.decode`, Python through `lib/kit_settings.py`. Tools read settings only through that module.
