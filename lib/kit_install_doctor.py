"""rex-agent-kit doctor: each check is {check, status: ok|info|warn|problem, detail, fix}."""
import json
import os
import shutil

import kit_env
import kit_settings
from kit_install_env import END, MARKDOWN_BUNDLE_ID, START, Journal, default_handler, loaded_job, run
from kit_install_features import PLANNERS, find_rex, is_rex, link_names, loader_block, qlmarkdown


def check(name, status, detail, fix=None):
    return {"check": name, "status": status, "detail": detail, "fix": fix}


def rex_checks(env):
    resolved = find_rex()
    if resolved is None:
        try:
            kit_env.rex_binary()
        except kit_env.MissingExecutable as error:
            return [check("rex", "problem", str(error), "install Rex (https://www.superlogical.com/rex) and link its CLI "
                          "into ~/.local/bin, or set $REX_CLI")]
    if not is_rex(resolved):
        return [check("rex", "problem", f"{resolved} is not Rex's CLI (Homebrew's `rex` is an unrelated tool)",
                      "put Rex's CLI at ~/.local/bin/rex or set $REX_CLI, or `brew uninstall rex`")]
    first = shutil.which("rex")
    if first and first != resolved and not is_rex(first):
        return [check("rex", "warn", f"the kit uses {resolved}, but `rex` in your shell is {first}, which is not Rex's CLI",
                      f"put {os.path.dirname(resolved)} before {os.path.dirname(first)} on PATH")]
    rex = [resolved, "--autostart=false"]
    out = [check("rex", "ok", resolved)]
    clients = run([*rex, "client", "ls", "--json"])
    try:
        apps = [c for c in json.loads(clients.stdout)["clients"] if c.get("info", {}).get("kind") == "app"]
    except (AttributeError, ValueError, KeyError, TypeError):
        apps = None
    if not apps:
        out.append(check("remote-control", "warn", "the Rex app is not connected" if apps is not None else
                         "no Rex server is running", "open Rex.app, then turn on Remote Control in its settings"))
    else:
        # Remote Control can't be read without driving the app (any client action shows something in it, and a failed
        # one shows a toast), so doctor only reports that the app is connected and offers actions.
        inspected = run([*rex, "client", "inspect", apps[0].get("client_id", ""), "--json"])
        try:
            offered = len(json.loads(inspected.stdout)["actions"])
        except (AttributeError, ValueError, KeyError, TypeError):
            offered = 0
        if offered:
            out.append(check("remote-control", "info", f"the Rex app is connected and offers {offered} actions; whether "
                             "Remote Control is on is not checked", "if switching to an agent's tab does nothing, turn on "
                             "Remote Control in the Rex app's settings"))
        else:
            out.append(check("remote-control", "warn", "the Rex app is connected but offers no actions",
                             "turn on Remote Control in the Rex app's settings"))
    return out


def init_checks(env, check_config):
    path, out = env.init_path, []
    if not path.exists():
        out.append(check("loader-block", "info", f"{path} does not exist", "run `rex-agent-kit install --only=init`"))
        return out
    text = path.read_text()
    block = loader_block(env.root)
    if block in text and text.count(START) == 1:
        out.append(check("loader-block", "ok", f"present in {path}"))
    elif START in text or END in text:
        out.append(check("loader-block", "problem", f"the kit's marker lines in {path} are duplicated or edited",
                         "restore the block exactly as `rex-agent-kit install --plan` shows it, or delete it and rerun "
                         "`rex-agent-kit install --only=init`"))
    else:
        out.append(check("loader-block", "info", f"{path} does not load the kit", "run `rex-agent-kit install --only=init`"))
    rex = find_rex()
    if not check_config:
        out.append(check("config-check", "info", "not run: it evaluates your init.lua and whatever it does on load",
                         "`rex-agent-kit doctor --check-config` to run `rex config check`"))
    elif is_rex(rex):
        result = run([rex, "--autostart=false", "config", "check", str(path)])
        if result and result.returncode == 0:
            out.append(check("config-check", "ok", f"`rex config check` accepts {path}"))
        else:
            tail = [line for line in ((result.stdout + result.stderr) if result else "").splitlines() if line.strip()]
            out.append(check("config-check", "problem", "; ".join(tail[-3:]) or "`rex config check` did not run",
                             f"fix the error in {path}, then `rex config reload`"))
    problem = kit_settings.check()
    if problem:
        out.append(check("settings", "problem", f"settings.json is unusable: {problem[0]}", problem[1]))
    elif not (env.state / "settings.json").exists():
        out.append(check("settings", "warn" if START in text else "info", "settings not published yet; tools use the "
                         "shipped defaults", "`rex config reload`, then `rex-agent-kit publish`"))
    else:
        out.append(check("settings", "ok", f"published at {env.state / 'settings.json'}"))
    return out


def cli_checks(env):
    names, mine = link_names(env), []
    for name in names:
        link = env.bin_dir / name
        mine.append(link.is_symlink() and link.resolve() == (env.root / "bin" / name).resolve())
    if not any(mine):
        return [check("cli", "info", "no kit commands linked into ~/.local/bin", "optional: "
                      "`rex-agent-kit install --only=cli`")]
    problems = []
    if not all(mine):
        problems.append("missing or foreign links: " + ", ".join(n for n, m in zip(names, mine) if not m))
    if str(env.bin_dir) not in os.environ.get("PATH", "").split(":"):
        return [check("cli", "warn", f"{env.bin_dir} is not on PATH", f"add `export PATH=\"{env.bin_dir}:$PATH\"` to your "
                      "shell profile")]
    shadowed = [n for n, m in zip(names, mine) if m and shutil.which(n) != str(env.bin_dir / n)]
    if shadowed:
        problems.append("another command shadows: " + ", ".join(shadowed))
    return [check("cli", "warn", "; ".join(problems), "rerun `rex-agent-kit install --only=cli` or fix PATH order")
            if problems else check("cli", "ok", f"{len(names)} commands linked and first on PATH")]


def keeper_checks(env):
    state, have = loaded_job(env), env.plist.exists()
    if state is None:
        return [check("keeper", "info", "launchctl not found (the keeper is macOS only)")]
    if state == "ours" and have:
        return [check("keeper", "ok", "workspace keeper loaded")]
    if state == "foreign" or (state == "ours" and not have):
        return [check("keeper", "problem", "a job with the keeper's label is loaded that this kit did not install",
                      f"launchctl bootout gui/{os.getuid()}/dev.rex-agent-kit.workspaces, then rerun the install")]
    if have:
        return [check("keeper", "warn", "plist is written but the job is not loaded (needs the GUI login session)",
                      "log in to the Mac's desktop and run `rex-agent-kit install --only=workspace-keeper --yes`")]
    return [check("keeper", "info", "not installed", "optional: `rex-agent-kit install --only=workspace-keeper`")]


def feature_checks(env, journal):
    out = []
    items = PLANNERS["claude-hooks"](env, journal)
    status = {i.status for i in items}
    if "conflict" in status:
        out.append(check("claude-hooks", "warn", "; ".join(i.next for i in items if i.next), "see `rex-agent-kit install --plan`"))
    elif status <= {"already-done", "satisfied-by-user"}:
        out.append(check("claude-hooks", "ok", "SessionStart and Stop handlers present"))
    else:
        out.append(check("claude-hooks", "info", "not installed", "optional: `rex-agent-kit install --only=claude-hooks`"))
    skill = env.claude_dir / "skills/rex"
    out.append(check("skill", "ok", str(skill)) if os.path.lexists(skill) else
               check("skill", "info", "Rex's Claude skill is not installed", "optional: `rex-agent-kit install --only=skill`"))
    return out


def markdown_viewer_checks(env, journal):
    if not journal.owned(f"markdown-viewer:{env.markdown_app}", env):
        return [check("markdown-viewer", "info", "not installed", "optional: `rex-agent-kit install --only=markdown-viewer`")]
    out = []
    current = default_handler(env)
    if current is None:
        out.append(check("markdown-viewer", "warn", "the default Markdown app could not be read (the kit's handler helper "
                         "is not built)", "`rex-agent-kit uninstall` rebuilds it and gives Markdown back to your previous app"))
    elif current == MARKDOWN_BUNDLE_ID:
        out.append(check("markdown-viewer", "ok", f"{env.markdown_app} is the default app for Markdown"))
    else:
        out.append(check("markdown-viewer", "warn", f"{env.markdown_app} is installed but "
                         + (f"{current} is" if current else "another app is") + " the default app for Markdown",
                         "choose Rex Markdown for .md files in Finder's Get Info, or run `rex-agent-kit uninstall` and install again"))
    if qlmarkdown(env) is None:
        out.append(check("qlmarkdown", "warn", "QLMarkdown is not installed, or its converter is not executable; a ⌘-clicked "
                         "Markdown path opens in glow (or less) instead of the rendered preview",
                         "`brew install --cask qlmarkdown`, or get it from https://github.com/sbarex/QLMarkdown"))
    elif not shutil.which("swiftc"):
        out.append(check("qlmarkdown", "warn", "QLMarkdown is installed but swiftc is not, so the preview can't be built",
                         "install Xcode's command line tools (`xcode-select --install`)"))
    else:
        out.append(check("qlmarkdown", "ok", str(qlmarkdown(env))))
    return out


def agent_checks(env):
    report = kit_env.check()
    out = []
    for kind in kit_env.AGENT_COMMANDS:
        path = report.get(kind)
        out.append(check(kind, "ok", path) if path else check(kind, "info", f"{kind} agent not found",
                   report["problems"][kind]))
    env_file = kit_settings.load()["credentials"]["env_file"]
    if env_file:
        out.append(check("env-file", "ok", env_file) if os.path.isfile(os.path.expanduser(env_file)) else
                   check("env-file", "problem", f"credentials.env_file {env_file} does not exist; agents won't start",
                         "create the file, or clear the option and `rex config reload`"))
    glow = shutil.which("glow")
    out.append(check("glow", "ok", glow) if glow else
               check("glow", "info", "glow not on PATH; markdown opens in less", "optional: `brew install glow`"))
    if report["icons"] is None:
        out.append(check("panel-icons", "info", "panel agent icons unavailable; text glyphs are used",
                         report["problems"]["icons"]))
    return out


def journal_checks(env, journal):
    pending = [e["key"] for e in journal.entries if e["status"] == "pending"]
    if pending:
        return [check("journal", "warn", f"{len(pending)} interrupted change(s): {', '.join(pending)}",
                      "rerun the same `rex-agent-kit install` to finish them")]
    return []


def cmd_doctor(args, env):
    journal = Journal(env)
    results = [*rex_checks(env), *init_checks(env, args.check_config), *feature_checks(env, journal), *cli_checks(env),
               *keeper_checks(env), *markdown_viewer_checks(env, journal), *agent_checks(env), *journal_checks(env, journal)]
    if args.json:
        print(json.dumps(results, indent=2))
    else:
        for r in results:
            print(f"[{r['status']}] {r['check']}: {r['detail']}")
            if r["fix"] and r["status"] != "ok":
                print(f"        fix: {r['fix']}")
    return 1 if any(r["status"] == "problem" for r in results) else 0
