# rex-agent-kit

![rex-agent-kit: multi-agent workspaces for the Rex terminal](docs/assets/banner.png)

Multi-agent workspaces for the [Rex](https://www.superlogical.com/rex) terminal: Claude Code, Codex, Gemini and Copilot
tabs, child agents with a live panel, and the keys to move between them.


https://github.com/user-attachments/assets/9ce3e710-755e-4a09-b727-0f3ae4efeaf8


Not affiliated with or endorsed by Superlogical; Rex is a trademark of its owner.

## What you get

- **Workspaces.** A workspace is a Rex session tied to one folder. New agent tabs open in that folder. "New
  Workspace…" (⌘N, then Workspace…) offers git repos found under your `repo_roots`, or takes a typed path. With the
  optional workspace keeper, a workspace whose last tab closes is recreated in place.
- **New agent tabs.** ⌘⇧C Claude Code, ⌘⇧X Codex, ⌘⇧G Gemini (Antigravity CLI, `agy`), ⌘⇧K GitHub Copilot CLI. Each
  starts with the model and effort from your options, or its own default. Each agent keeps its own account, config and approval
  mode: the kit never answers a prompt or turns on an auto mode.
- **Child agents.** An agent runs `rex-spawn <name> <agent> "<task>"` and gets a hidden child: it runs in the
  parent's session but in no tab. Children can spawn children. `rex-watch` reports when any of them needs you or
  finishes; `rex-wait`, `rex-send` and `rex-children` wait on, message and list them.
- **The sub-agents panel.** A narrow pane on the right of the parent lists its children (nested ones indented): the
  agent's icon, name, folder, a status badge (working, needs you, done, idle), model and effort, an estimated cost,
  and a footer total. Click a row, or move with ↑/↓ and Enter, to show that child in a pane below the panel;
  `h` or Esc hides it, `t` opens it as its own tab, `x` then `y` stops it. Hidden children keep running.
- **Keys.** ⌘⇧A lists a parent's sub-agents, ⌘⇧H searches past Claude, Codex and Gemini conversations and resumes
  one, ⌘⇧O opens the file path on the clipboard, ⌥⌘C copies an agent's reference for `rex-send`. Every binding
  and its override name: [docs/keys.md](docs/keys.md).
- **Markdown preview (optional).** ⌘-click a `.md` path in a Rex terminal and it opens in a new pane beside the
  focused one, rendered by [QLMarkdown](https://github.com/sbarex/QLMarkdown) (without it, in `glow` or `less`). In a
  tab with the sub-agents panel the pane opens at the bottom of the panel's column. Esc asks before closing it. A
  Markdown file opened while another app is in front goes to the app that was the default before.
- **Claude hooks (optional).** Record Claude's conversation for Agent History and `rex-context`, and report a Claude
  turn that left a background shell running as idle instead of working.

## Requirements

- macOS, with the Rex app and its CLI. Homebrew's `rex` is an unrelated tool. Link Rex's CLI where the installer
  finds it:
  `ln -s "/Applications/Rex.app/Contents/Helpers/Rex Server.rex/Contents/MacOS/rex" ~/.local/bin/rex`
- Remote Control turned on in the Rex app, for the actions that drive the app (switching to a child's tab, focusing a
  conversation picked in Agent History).
- Python 3.9 or newer. `swift` (Xcode's command line tools) draws the panel's icons from Rex.app's glyphs; without it
  the panel uses text glyphs. `glow` is optional: Markdown files open in `less` without it.
- For the Markdown preview: QLMarkdown (`brew install --cask qlmarkdown`; without it the preview is `glow`/`less`), `swiftc`
  to build the viewer, and Accessibility access for the viewer, which macOS asks for the first time one opens.
- Whichever agents you use, installed and signed in: `claude`, `codex`, `agy`, `copilot`.

## Install

```sh
git clone https://github.com/yotammartin/rex-agent-kit ~/.local/share/rex-agent-kit
~/.local/share/rex-agent-kit/bin/rex-agent-kit install
```

The installer prints what it would change and asks y/N per feature before it writes anything outside the clone.

| Feature | What it changes |
|---|---|
| `init` | Inserts a marked block into `~/.config/rex/init.lua` (before the first non-comment line, so your own bindings win) and creates `~/.config/rex/rex-agent-kit.lua`, the options file, when it is missing. |
| `cli` | Links `bin/rex-*` into `~/.local/bin`. Never replaces a file or link that isn't the kit's own; it reports the conflict. |
| `skill` | Copies Rex's own Claude skill to `~/.claude/skills/rex`, when absent. |
| `claude-hooks` | Adds a SessionStart and a Stop hook to `~/.claude/settings.json`; they do nothing outside a Rex terminal. |
| `workspace-keeper` | A LaunchAgent, `dev.rex-agent-kit.workspaces`, that runs `rex-workspaces watch`. |
| `markdown-viewer` | Builds `~/Applications/Rex Markdown.app` and makes it the default app for Markdown files; the previous default is recorded, used for Markdown opened outside Rex, and restored by `uninstall`. |

Then `rex config reload`, and `~/.local/share/rex-agent-kit/bin/rex-agent-kit doctor`.

Without prompts: `rex-agent-kit install --plan` prints the changes as JSON and writes nothing;
`rex-agent-kit install --yes --only=init,cli` applies exactly the named features. Re-running is safe.

### With your agent

Tell your coding agent: "Install rex-agent-kit from https://github.com/yotammartin/rex-agent-kit; follow its
AGENTS.md." [AGENTS.md](AGENTS.md) has it run `--plan`, show you the plan, and apply only the features you choose.

## Configuration

Edit `~/.config/rex/rex-agent-kit.lua`; it returns a table, and every option in it is commented out. Defaults live in
[defaults.json](defaults.json). Your values merge over them; an unknown or mistyped option fails the config load with
its name. After editing: `rex config reload`, then `rex-agent-kit publish`, which writes the merged options where
the kit's tools read them (the kit's actions also do this on first use). Until then the tools use the defaults.

| Option | Default | Meaning |
|---|---|---|
| `repo_roots` | `{}` | Folders whose git repos, one or two levels down, "New Workspace…" offers. |
| `workspaces` | `{}` | Folders seeded as workspaces once, the first time `rex-workspaces ensure` or `watch` runs. After that `rex-workspaces add` and `rm` own the list. |
| `agents.gemini.settings_file` | `""` | Path (`~/` allowed) to a JSON file of agy settings, such as `agentMode` and `permissions`, passed to every Gemini launch (the tabs and `rex-spawn`) through `--settings`. The kit's status line, and the Gemini API provider when `GEMINI_API_KEY` is set, are laid over it. Empty passes none, so agy keeps your own permissions. |
| `new_menu_entries` | `{}` | Extra entries in the New menu (⌘N), after the agents: a list of `{ title = "…", command = { "~/bin/program", "arg" } }`. Picking one opens a tab running that command in the workspace's folder (else the focused pane's). The program isn't checked when the config loads, and a leading `~/` is your home. |
| `agents.<kind>.model`, `.effort` | `""` (the agent's own default) | Passed to the agent unless you pass your own flag or resume a conversation. The interactive installer asks for them when it creates the options file, suggesting `opus`/`medium` for Claude. |
| `prices.<claude\|codex\|gemini>.<model>.{input, output, cache_read, cache_write}` | a list-price table in `defaults.json` | The panel's cost estimates, in USD per 1M tokens; each rate from 0 to 10000. Estimates only. |
| `panel.width` | `0.28` | Fraction of the parent's pane the panel takes, from 0.1 to 0.6. |
| `credentials.keychain.<kind>` | `""` for each | Name of a macOS Keychain item to read into the agent's key variable (`ANTHROPIC_API_KEY`, `OPENAI_API_KEY`, `GEMINI_API_KEY`, `COPILOT_GITHUB_TOKEN`), only when that variable is unset. Empty reads nothing. |
| `credentials.env.<VARIABLE>` | `{}` | Keychain item to read into any other environment variable, for every agent, only when it is unset: `{ MY_MCP_TOKEN = "my-mcp-token" }`. Agents started by Rex don't run your shell profile, so a variable your profile exports (an MCP server's token) is otherwise missing. |
| `credentials.env_file` | `""` | A shell file (path from `/` or `~/`) of `export NAME=value` lines, read with `/bin/sh` for every agent; variables already set win. For tokens your shell profile would normally load, such as an MCP server's. The agent doesn't start if the file is missing. |
| `keys.<name>` | `{}` | `"cmd+shift+k"` remaps a binding, `false` unbinds it. Names: [docs/keys.md](docs/keys.md). |
| `features.workspace_keeper`, `features.claude_hooks` | `true` | Off switches for the keeper and the Claude hooks. Each only runs once installed with `rex-agent-kit install`; set `false` to pause it without uninstalling. |

Your own `rex.bind` calls after the loader block override the kit's.

## Commands

`rex-agent-kit install | uninstall | doctor`, and the tools below (on your `PATH` with the `cli` feature; the key
bindings call them by absolute path either way). `rex-spawn`, `rex-watch`, `rex-wait`, `rex-send`, `rex-children`,
`rex-child`, `rex-workspaces` and `rex-agent` print their usage with `--help`.

| Command | What it does |
|---|---|
| `rex-agent <claude\|codex\|gemini\|copilot> [args]` | Starts an agent with the configured model and effort. What the kit's tabs and `rex-spawn` run. |
| `rex-spawn <name> <agent> [args] "<task>"` | Starts a hidden child and prints its block ID. `<name>`: 1-32 of `a-z 0-9 - _`. |
| `rex-watch [--once] [parent]` | One line each time a child needs someone, resumes, finishes or exits; exits when all have stopped. |
| `rex-wait [--next] <child> [seconds]` | Blocks until one agent ends its turn, is blocked or exits. |
| `rex-send <child> <message>` | Submits a message, only when nobody is typing in the agent and it isn't blocked on a dialog. |
| `rex-children [--json] [--direct]`, `rex-ref`, `rex-context` | List children as a tree; print a block's reference; print an agent's context size. |
| `rex-child show\|open\|hide\|stop` | Show a child below the panel or in its own tab, hide it, stop it. |
| `rex-workspaces ls\|add\|rm\|repos\|ensure\|watch` | Manage workspaces. |
| `rex-history`, `rex-find-conversation`, `rex-md`, `rex-panel` | Behind Agent History, the file viewer and the panel. |
| `rex-tab-groups list\|get\|assign\|unassign\|apply` | Behind tab groups (⌘G). Other programs can use `apply <session> <window> <name> <color> <base>` to put a tab they opened in a group and set its label; the store is `~/.local/state/rex-agent-kit/tab-groups.json`, with each tab's join time as `at` (epoch ms). `--help` has the format. |

Recipes for agents: [docs/agent-workflows.md](docs/agent-workflows.md).

## Uninstall

`rex-agent-kit uninstall` (`--plan` to preview, `--yes` to skip the questions) reverses exactly what the installer
recorded: the loader block, the options file when unedited, the links, the skill, the hook entries, the LaunchAgent, the Markdown handler app and the default it replaced.
It leaves anything that changed since install, and says so. An edited `init.lua` keeps a `.bak-rex-agent-kit-<time>` copy next to
it, which you can delete. Claude's `settings.json` is never copied, since it can hold credentials. Then `rex config reload`, and delete the clone and `~/.local/state/rex-agent-kit` if you want them gone.

## Troubleshooting

Run `rex-agent-kit doctor` (`--json` too). Each check prints `ok`, `info`, `warn` or `problem` with a fix; it exits 1
only on a problem. It checks that `rex` is Rex's CLI, whether the Rex app is connected and offers actions, the
loader block, published settings, each feature, and which agents are on `PATH`. It never drives the app, so it can't tell
whether Remote Control is on: if switching to an agent's tab does nothing, check that setting. `doctor --check-config` also runs
`rex config check` on your `init.lua`; that is off by default because it evaluates your whole config.

- **"no `rex` on PATH" or "not Rex's CLI".** Link Rex's CLI as in Requirements, and put it before Homebrew's.
- **A key does nothing.** The kit's bindings come from `init.lua`; run `rex config reload`. A binding of yours made
  after the loader block wins. Actions that drive the app need Remote Control.
- **Settings look stale.** `rex-agent-kit publish`.
- **An agent tab fails to start.** The error names the executable. Tools look in `~/.local/bin`, `/opt/homebrew/bin` and
  `/usr/local/bin`, then `PATH`; `$REX_AGENT_KIT_AGENT_DIRS` (colon-separated) replaces that folder list.
- **After a Rex server restart.** Resume past conversations from ⌘⇧H.

## Limits

- macOS only.
- The kit never auto-approves anything. Each agent's own auto or approval mode is your choice, made in that agent.
- The `rex-*` tools talk to a local Rex server and refuse a remote `REX_SERVER`; use `rex -S <host>` directly for
  remote hosts.
- Cost figures are list-price estimates from token counts, for Claude, Codex and Gemini. Copilot tabs aren't recorded
  for Agent History or `rex-context`, and `rex-send` refuses Copilot children (type in their tab).
- What the kit uses from Rex: [docs/rex-features-used.md](docs/rex-features-used.md).

## License

[MIT](LICENSE).
