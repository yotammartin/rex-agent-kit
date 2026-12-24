"""The six installable features. Each planner only reads; the ops it returns make the one change it describes."""
import json
import os
from pathlib import Path
import plistlib
import re
import shlex
import shutil

import kit_env
from kit_install_env import END, LABEL, MARKDOWN_BUNDLE_ID, START, Fail, default_handler, atomic_write, event_handlers, handler_tool
from kit_install_env import keeper_arguments, loaded_job, missing_dirs, observe, read_raw, remove_dirs, run, secret_env_keys, sha, tree_hash

HOOK_EVENTS = (("SessionStart", "--session-start"), ("Stop", "--stop"))
LONG_COMMENT = re.compile(r"--\[(=*)\[")
LONG_STRING = re.compile(r"\[(=*)\[")
SETTLED = ("already-done", "satisfied-by-user")


class Item:
    def __init__(self, feature, action, path, detail, status, next=None, key=None, entry=None, prepare=None, op=None):
        self.feature, self.action, self.path, self.detail = feature, action, str(path), detail
        self.status, self.next, self.key, self.entry, self.prepare, self.op = status, next, key, entry, prepare, op

    def public(self):
        return {"feature": self.feature, "action": self.action, "path": self.path, "detail": self.detail,
                "status": self.status, "done": self.status in SETTLED, "next": self.next}


def conflict(feature, action, path, detail, next):
    return Item(feature, action, path, detail, "conflict", next)


def settled(owned):
    return "already-done" if owned else "satisfied-by-user"


def find_rex():
    """The Rex CLI by the kit's own resolution order (lib/kit_env.py), or None."""
    try:
        return kit_env.rex_binary()
    except kit_env.MissingExecutable:
        return None


def is_rex(path):
    """Homebrew ships an unrelated `rex` (a Perl task runner); Rex's CLI documents init.lua in `config --help`."""
    result = run([path, "config", "--help"]) if path else None
    return bool(result and result.returncode == 0 and "init.lua" in result.stdout)


# init

def lua_quote(text):
    return '"' + text.replace("\\", "\\\\").replace('"', '\\"') + '"'


def loader_block(root):
    return (f"{START} managed by `rex-agent-kit install`; `rex-agent-kit uninstall` removes this block\n"
            f"local REX_AGENT_KIT_ROOT = {lua_quote(str(root))}\n"
            'package.path = REX_AGENT_KIT_ROOT .. "/lua/?.lua;" .. REX_AGENT_KIT_ROOT .. "/lua/?/init.lua;" .. '
            "package.path\n"
            'require("rex-agent-kit").setup()\n'
            f"{END}\n")


def first_code_line(lines):
    """Index of the line to insert before: the first line with code on it, or the first line of the long comment
    that closes just before code on the same line."""
    closing, start = None, 0
    for index, line in enumerate(lines):
        rest = line
        if closing:
            end = rest.find(closing)
            if end < 0:
                continue
            rest, closing = rest[end + len(closing):], None
        elif index == 0 and rest.startswith("#!"):
            continue
        else:
            start = index
        while rest.strip().startswith("--"):
            rest = rest.strip()
            opener = LONG_COMMENT.match(rest)
            if not opener:
                rest = ""
                break
            closing = "]" + opener[1] + "]"
            end = rest.find(closing, opener.end())
            if end < 0:
                break
            rest, closing = rest[end + len(closing):], None
        if not closing and rest.strip():
            return start
    return len(lines)


def long_end(text, opener):
    end = text.find("]" + opener[1] + "]", opener.end())
    return len(text) if end < 0 else end + len(opener[1]) + 2


def lua_code(text):
    """text without comments, so a pattern match sees only live code (strings are kept as they are)."""
    out, i = [], 0
    while i < len(text):
        char = text[i]
        if text.startswith("--", i):
            opener = LONG_COMMENT.match(text, i)
            newline = text.find("\n", i)
            i = long_end(text, opener) if opener else len(text) if newline < 0 else newline
            out.append(" ")
        elif char in "\"'":
            j = i + 1
            while j < len(text) and text[j] not in (char, "\n"):
                j += 2 if text[j] == "\\" else 1
            out.append(text[i:j + 1])
            i = j + 1
        elif char == "[" and LONG_STRING.match(text, i):
            end = long_end(text, LONG_STRING.match(text, i))
            out.append(text[i:end])
            i = end
        else:
            out.append(char)
            i += 1
    return "".join(out)


def insertion(text, block):
    """(head, inserted, tail): the block goes before the first non-comment line, so later user bindings win."""
    lines = text.splitlines(keepends=True)
    split = first_code_line(lines)
    head, tail = "".join(lines[:split]), "".join(lines[split:])
    lead = "\n" if head and not head.endswith("\n") else ""
    if head.strip() and not (head + lead).endswith("\n\n"):
        lead += "\n"
    return head, lead + block + ("\n" if tail.strip() else ""), tail


def plan_init(env, journal):
    block, path = loader_block(env.root), env.init_path
    key = f"init:{path}"
    items = [plan_block(env, journal, block, path, key), plan_options(env, journal)]
    first = items[0]
    if first.status == "already-done" and not (env.state / "settings.json").exists():
        first.status, first.next = "needs-reload", "run `rex config reload` (or restart Rex), then `rex-agent-kit doctor`"
    return items


def plan_block(env, journal, block, path, key):
    detail = f"insert before the first non-comment line:\n{block}"
    if path.is_symlink():
        return conflict("init", "insert-block", path, detail,
                        f"{path} is a symlink; add the block above to {path.resolve()} yourself")
    text = read_raw(path) if path.exists() else ""
    starts = sum(line.startswith(START) for line in text.splitlines())
    ends = sum(line.startswith(END) for line in text.splitlines())
    if starts or ends:
        begin, finish = text.find(START), text.find(END)
        current = text[begin:text.find("\n", finish) + 1] if starts == ends == 1 and begin < finish else None
        if current == block:
            return Item("init", "insert-block", path, "loader block present", settled(journal.owned(key, env)), key=key)
        return conflict("init", "insert-block", path, detail, "the kit's marker lines in init.lua are duplicated or "
                        "edited; restore the block exactly as shown or delete it, then rerun")
    if re.search(r"""require\s*\(?\s*["']rex-agent-kit["']""", lua_code(text)):
        return Item("init", "insert-block", path, "loaded by your own init.lua", "satisfied-by-user", key=key)
    if re.search(r"[;?\r\n]", str(env.root)):
        return conflict("init", "insert-block", path, detail, f"the kit's folder {env.root} has a ';', '?' or line "
                        "break in its path, which Lua's package.path cannot hold; move the kit to another folder")
    head, inserted, tail = insertion(text, block)
    entry = {"key": key, "feature": "init", "kind": "block", "path": str(path), "block": block, "inserted": inserted,
             "created": not path.exists(), "before": sha(text.encode()) if path.exists() else None,
             "created_dirs": missing_dirs(path.parent)}

    def op():
        if (sha(path.read_bytes()) if path.exists() else None) != entry["before"]:
            raise Fail(f"{path} changed during the install; rerun")
        path.parent.mkdir(parents=True, exist_ok=True)
        env.backup(path)
        atomic_write(path, (head + inserted + tail).encode())

    return Item("init", "insert-block", path, detail, "will-change", key=key, entry=entry, op=op)


def options_text(template, agent_choices):
    """The options file: the template, with an `agents` table for the choices that aren't the agent's own default."""
    rows = []
    for kind, fields in agent_choices.items():
        values = ", ".join(f'{name} = "{value}"' for name, value in fields.items() if value)
        if values:
            rows.append(f"    {kind} = {{ {values} }},\n")
    if not rows:
        return template
    return template.replace("return {\n", "return {\n  agents = {\n" + "".join(rows) + "  },\n", 1)


def plan_options(env, journal):
    path, key = env.options_path, f"init:{env.options_path}"
    if path.exists() or path.is_symlink():
        return Item("init", "create-file", path, "options file present", settled(journal.owned(key, env)), key=key)
    data = options_text((env.root / "templates/rex-agent-kit.lua").read_text(encoding="utf-8"),
                        env.agent_choices).encode()
    entry = {"key": key, "feature": "init", "kind": "file", "path": str(path), "before": None, "after": sha(data),
             "keep_edited": True, "created_dirs": missing_dirs(path.parent)}

    def op():
        path.parent.mkdir(parents=True, exist_ok=True)
        atomic_write(path, data)

    detail = "every option, commented out" + (", except your agents' model and effort" if env.agent_choices else "")
    return Item("init", "create-file", path, detail, "will-change", key=key, entry=entry, op=op)


# cli

def link_names(env):
    return sorted(p.name for p in (env.root / "bin").glob("rex-*") if p.is_file())


def plan_cli(env, journal):
    items = []
    for name in link_names(env):
        link, target = env.bin_dir / name, env.root / "bin" / name
        key = f"cli:{link}"
        if link.is_symlink() or link.exists():
            same = link.is_symlink() and (os.readlink(link) == str(target) or link.resolve() == target.resolve())
            if same:
                items.append(Item("cli", "link", link, f"-> {target}", settled(journal.owned(key, env)), key=key))
            else:
                items.append(conflict("cli", "link", link, f"-> {target}", f"{link} exists and is not this kit's "
                                      "link; move it aside or skip the `cli` feature"))
            continue
        entry = {"key": key, "feature": "cli", "kind": "link", "path": str(link), "target": str(target),
                 "created_dirs": missing_dirs(env.bin_dir)}

        def op(link=link, target=target):
            link.parent.mkdir(parents=True, exist_ok=True)
            os.symlink(target, link)

        items.append(Item("cli", "link", link, f"-> {target}", "will-change", key=key, entry=entry, op=op))
    return items


# skill

def plan_skill(env, journal):
    dest = env.claude_dir / "skills/rex"
    key = f"skill:{dest}"
    if os.path.lexists(dest):
        return [Item("skill", "copy-skill", dest, "skill already installed", settled(journal.owned(key, env)), key=key)]
    rex = find_rex()
    detail = "stage `rex skill setup --agent claude` in a scratch profile, copy only skills/rex"
    if not is_rex(rex):
        return [conflict("skill", "copy-skill", dest, detail, "install Rex and put its CLI first on PATH "
                         "(`rex-agent-kit doctor` shows which `rex` this is)")]
    staged = {}

    def prepare():
        stage = env.scratch_dir()
        result = run([rex, "--autostart=false", "skill", "setup", "--agent", "claude"],
                     env={**os.environ, "CLAUDE_CONFIG_DIR": str(stage)})
        if result is None or result.returncode != 0 or not (stage / "skills/rex").is_dir():
            raise Fail("`rex skill setup` did not produce a Claude skill: " + ((result.stderr or result.stdout).strip()
                                                                                if result else "rex did not run"))
        staged["path"] = stage / "skills/rex"
        entry["after"] = tree_hash(staged["path"])

    entry = {"key": key, "feature": "skill", "kind": "tree", "path": str(dest), "before": None, "after": None,
             "created_dirs": missing_dirs(dest.parent)}

    def op():
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copytree(staged["path"], dest, symlinks=True)

    return [Item("skill", "copy-skill", dest, detail, "will-change", key=key, entry=entry, prepare=prepare, op=op)]


# claude-hooks

def hook_handler(env, flag):
    script = (f'if [ -n "$REX_BLOCK" ]; then exec {shlex.quote(str(env.root / "bin/rex-claude-hook"))} {flag}; '
              "else cat >/dev/null; fi")
    return {"type": "command", "command": "/bin/sh -c " + shlex.quote(script), "timeout": 10}


def read_settings(path):
    """(data, indent, error): error names why the file can't be edited safely."""
    if path.is_symlink():
        return None, None, "is a symlink"
    if not path.exists():
        return {}, 2, None
    text = path.read_text()
    try:
        data = json.loads(text) if text.strip() else {}
    except ValueError:
        return None, None, "is not valid JSON"
    hooks = data.get("hooks", {}) if isinstance(data, dict) else None
    if not isinstance(hooks, dict) or not all(isinstance(v, list) and all(
            isinstance(e, dict) and isinstance(e.get("hooks", []), list) for e in v) for v in hooks.values()):
        return None, None, "has an unexpected hooks shape"
    indent = re.search(r"^(\t| +)\S", text, re.M)
    return data, ("\t" if indent and indent[1] == "\t" else len(indent[1]) if indent else 2), None


def write_settings(path, data, indent):
    """No backup copy: the journal holds the exact undo, and a copy would duplicate any credentials in the file."""
    secrets = secret_env_keys(data)
    if secrets:
        raise Fail(f"{path} keeps credentials in its env block ({', '.join(secrets)}); the kit leaves it alone, so "
                   "add or remove its handlers yourself")
    path.parent.mkdir(parents=True, exist_ok=True)
    atomic_write(path, (json.dumps(data, indent=indent, ensure_ascii=False) + "\n").encode(), None if path.exists() else 0o600)


def plan_claude_hooks(env, journal):
    path = env.claude_dir / "settings.json"
    data, indent, error = read_settings(path)
    secrets = [] if error else secret_env_keys(data)
    items = []
    for event, flag in HOOK_EVENTS:
        key, handler = f"claude-hooks:{path}:{event}", hook_handler(env, flag)
        action, detail = "add-hook", f"{event}: {handler['command']}"
        if error:
            items.append(conflict("claude-hooks", action, path, detail, f"{path} {error}; fix it or add the handler "
                                  "yourself"))
            continue
        if secrets:
            items.append(conflict("claude-hooks", action, path, detail, f"{path} keeps credentials in its env block "
                                  f"({', '.join(secrets)}) and the kit never copies or rewrites that file; move them to "
                                  "your shell environment or the Keychain, then rerun, or add the handlers yourself"))
            continue
        present = [h for entry in data.get("hooks", {}).get(event, []) for h in entry.get("hooks", [])
                   if "rex-claude-hook" in (h.get("command") or "") and flag in (h.get("command") or "")]
        if present.count(handler) > 1:
            items.append(conflict("claude-hooks", action, path, detail, f"the {event} handler is in the file more than "
                                  "once; remove the extra copy, then rerun"))
        elif handler in present:
            items.append(Item("claude-hooks", action, path, detail, settled(journal.owned(key, env)), key=key))
        elif present:
            items.append(conflict("claude-hooks", action, path, detail, f"another rex-claude-hook {flag} handler is "
                                  "already in the file; remove it first"))
        else:
            entry = {"key": key, "feature": "claude-hooks", "kind": "hook", "path": str(path), "event": event,
                     "handler": handler, "created_dirs": missing_dirs(path.parent), "created_file": not path.exists()}

            def op(event=event, handler=handler):
                current, current_indent, problem = read_settings(path)
                if problem:
                    raise Fail(f"{path} {problem}")
                current.setdefault("hooks", {}).setdefault(event, []).append({"hooks": [handler]})
                write_settings(path, current, current_indent)

            items.append(Item("claude-hooks", action, path, detail, "will-change", key=key, entry=entry, op=op))
    return items


def remove_hook(entry, env):
    path = Path(entry["path"])
    data, indent, error = read_settings(path)
    if error:
        raise Fail(f"{path} {error}")
    if event_handlers(path, entry["event"]).count(entry["handler"]) != 1:
        raise Fail(f"the {entry['event']} handler in {path} is duplicated or gone; left alone")
    events = data.get("hooks", {})
    kept = []
    for group in events.get(entry["event"], []):
        original = group.get("hooks", [])
        remaining = [h for h in original if h != entry["handler"]]
        if remaining or not original:
            kept.append(group if remaining == original else {**group, "hooks": remaining})
    if kept:
        events[entry["event"]] = kept
    else:
        events.pop(entry["event"], None)
    if not events:
        data.pop("hooks", None)
    if not data and entry.get("created_file"):
        path.unlink()
    else:
        write_settings(path, data, indent)


# workspace-keeper

def plist_bytes(env):
    arguments = keeper_arguments(env)
    rex = find_rex()
    path = ":".join(dict.fromkeys([os.path.dirname(rex or "/usr/bin/true"), os.path.dirname(arguments[0]),
                                   str(env.bin_dir), "/usr/bin", "/bin"]))
    variables = {"PATH": path, "XDG_STATE_HOME": str(env.state.parent)}
    if rex:
        variables["REX_CLI"] = os.path.abspath(rex)
    return plistlib.dumps({
        "Label": LABEL, "ProgramArguments": arguments, "EnvironmentVariables": variables,
        "RunAtLoad": True, "KeepAlive": True, "StandardErrorPath": str(env.state / "workspaces.log")}, sort_keys=True)


def launchctl(*args):
    result = run(["launchctl", *args])
    if result is None or result.returncode != 0:
        raise Fail(f"launchctl {args[0]} failed: " + ((result.stderr or result.stdout).strip() if result else
                                                      "launchctl not found"))


def plan_keeper(env, journal):
    plist, key, jkey = env.plist, f"workspace-keeper:{env.plist}", f"workspace-keeper:job:{LABEL}"
    state = loaded_job(env)
    if state is None:
        return [conflict("workspace-keeper", "write-plist", plist, "launchd agent", "launchctl was not found; the "
                         "keeper is macOS only")]
    want = plist_bytes(env)
    have = plist.read_bytes() if plist.exists() else None
    owned = journal.owned(key, env)
    plist_detail = f"label {LABEL} runs {' '.join(keeper_arguments(env))}"
    if state == "foreign" or (state == "ours" and not plist.exists()):
        return [conflict("workspace-keeper", "write-plist", plist, plist_detail,
                         f"a job named {LABEL} is loaded that this kit did not install; remove it with "
                         f"`launchctl bootout gui/{os.getuid()}/{LABEL}` if it is yours, then rerun")]
    if have is not None and have != want and not (owned and sha(have) == owned["after"]):
        return [conflict("workspace-keeper", "write-plist", plist, plist_detail, f"{plist} exists and is not this "
                         "kit's; move it aside, then rerun")]
    items, rewrite = [], have != want
    if rewrite and state == "ours" and not journal.owned(jkey, env):
        return [conflict("workspace-keeper", "write-plist", plist, plist_detail, f"a job named {LABEL} is loaded and "
                         "this kit has no record of starting it; stop it with "
                         f"`launchctl bootout gui/{os.getuid()}/{LABEL}` if it is yours, then rerun")]
    if rewrite:
        entry = {"key": key, "feature": "workspace-keeper", "kind": "file", "path": str(plist),
                 "before": sha(have) if have else None, "after": sha(want), "created_dirs": missing_dirs(plist.parent)}

        def write():
            if state == "ours":
                launchctl("bootout", f"gui/{os.getuid()}/{LABEL}")
            plist.parent.mkdir(parents=True, exist_ok=True)
            env.state.mkdir(parents=True, exist_ok=True)
            atomic_write(plist, want)

        items.append(Item("workspace-keeper", "write-plist", plist, plist_detail, "will-change", key=key, entry=entry,
                          op=write))
    else:
        items.append(Item("workspace-keeper", "write-plist", plist, plist_detail, settled(owned), key=key))
    if state == "ours" and not rewrite:
        items.append(Item("workspace-keeper", "bootstrap", plist, "job loaded", settled(journal.owned(jkey, env)), key=jkey))
        return items

    def bootstrap():
        launchctl("bootstrap", f"gui/{os.getuid()}", str(plist))
        if loaded_job(env) != "ours":
            raise Fail("launchctl bootstrap succeeded but the job is not loaded")

    entry = {"key": jkey, "feature": "workspace-keeper", "kind": "job", "path": str(plist)}
    items.append(Item("workspace-keeper", "bootstrap", plist, "launchctl bootstrap", "will-change", key=jkey, entry=entry,
                      op=bootstrap, next="if this fails, log in to the Mac's desktop session and rerun"))
    return items


# markdown-viewer

QLMARKDOWN_CLI = "QLMarkdown.app/Contents/Resources/qlmarkdown_cli"


def qlmarkdown(env):
    """Path of QLMarkdown's command line converter, or None when the app is not installed or the converter can't run.
    $REX_AGENT_KIT_APP_DIRS (colon separated) replaces the folders searched."""
    override = os.environ.get("REX_AGENT_KIT_APP_DIRS")
    folders = [Path(f) for f in override.split(":") if f] if override is not None else [Path("/Applications"), env.home / "Applications"]
    for folder in folders:
        if (folder / QLMARKDOWN_CLI).is_file() and os.access(folder / QLMARKDOWN_CLI, os.X_OK):
            return folder / QLMARKDOWN_CLI
    return None


def build_markdown_app(env, rex, recorded_previous):
    """Stage the signed handler app in a scratch folder: (bundle path, bundle id of the app to hand other opens to, or
    ''). The recorded previous default, when install has one, wins over the current default, which may be this app."""
    viewer = env.root / "markdown-viewer"
    tool = handler_tool(env, build=True)
    bundle = env.scratch_dir() / env.markdown_app.name
    binary = bundle / "Contents/MacOS/rex-markdown"
    binary.parent.mkdir(parents=True)
    shutil.copy2(tool, binary)
    previous = recorded_previous if recorded_previous is not None else default_handler(env)
    if previous is None:
        raise Fail("the Markdown handler helper did not run")
    if previous == MARKDOWN_BUNDLE_ID:
        previous = ""
    info = plistlib.loads((viewer / "Info.plist").read_bytes())
    info.update({"RexAgentKitOpener": str(viewer / "rex-md-open"), "RexAgentKitRexCLI": os.path.abspath(rex)})
    if previous:
        info["RexAgentKitFallbackBundleID"] = previous
    (bundle / "Contents/Info.plist").write_bytes(plistlib.dumps(info, sort_keys=True))
    signed = run(["codesign", "--force", "--sign", "-", str(bundle)])
    if signed is None or signed.returncode != 0:
        raise Fail("signing the Markdown handler app failed: " + ((signed.stderr or signed.stdout).strip() if signed
                                                                  else "codesign did not run"))
    return bundle, previous


def plan_markdown_viewer(env, journal):
    app, key = env.markdown_app, f"markdown-viewer:{env.markdown_app}"
    hkey = f"markdown-viewer:default:{MARKDOWN_BUNDLE_ID}"
    detail = f"build the handler app {app.name} from markdown-viewer/handler.swift and sign it ad hoc"
    recorded = journal.get(key)
    state = observe(recorded, env) if recorded else None
    if os.path.lexists(app) and state != "after":
        return [conflict("markdown-viewer", "install-app", app, detail, f"{app} " + (
            "was changed after install, and the kit won't run it; move it aside, or skip the `markdown-viewer` feature"
            if recorded else "exists and is not this kit's; move it aside or skip the `markdown-viewer` feature"))]
    rex = find_rex()
    missing = [name for name in ("swiftc", "codesign") if not shutil.which(name)]
    if state != "after" and (missing or not is_rex(rex)):
        return [conflict("markdown-viewer", "install-app", app, detail, "install Xcode's command line tools "
                         "(`xcode-select --install`)" if missing else "install Rex and put its CLI first on PATH "
                         "(`rex-agent-kit doctor` shows which `rex` this is)")]
    staged = {}
    entry = {"key": key, "feature": "markdown-viewer", "kind": "tree", "path": str(app), "before": None, "after": None,
             "created_dirs": missing_dirs(app.parent)}
    handler = {"key": hkey, "feature": "markdown-viewer", "kind": "handler", "path": str(app), "previous": None}
    chosen = journal.get(hkey)
    chosen = chosen if chosen and chosen["status"] == "done" else None

    def prepare_app():
        staged["path"], staged["previous"] = build_markdown_app(env, rex, chosen["previous"] if chosen else None)
        entry["after"] = tree_hash(staged["path"])

    def prepare_handler():
        handler_tool(env, build=True)
        previous = staged["previous"] if staged else default_handler(env)
        if previous is None:
            raise Fail("the Markdown handler helper did not run")
        handler["previous"] = "" if previous == MARKDOWN_BUNDLE_ID else previous

    def install_app():
        app.parent.mkdir(parents=True, exist_ok=True)
        shutil.copytree(staged["path"], app, symlinks=True)
        registered = run([env.lsregister, "-f", str(app)])
        if registered is None or registered.returncode != 0:
            shutil.rmtree(app, ignore_errors=True)
            remove_dirs(entry["created_dirs"])
            raise Fail("lsregister could not register " + str(app))

    def set_default():
        result = run([str(handler_tool(env, build=True)), "--set-default", MARKDOWN_BUNDLE_ID])
        if result is None or result.returncode != 0 or default_handler(env) != MARKDOWN_BUNDLE_ID:
            raise Fail("could not make Rex Markdown the default Markdown app" +
                       (": " + result.stderr.strip() if result and result.stderr.strip() else ""))

    app_item = (Item("markdown-viewer", "install-app", app, detail, "will-change", key=key, entry=entry,
                     prepare=prepare_app, op=install_app) if state != "after" else
                Item("markdown-viewer", "install-app", app, "handler app present", "already-done", key=key))
    current = default_handler(env)
    if current == MARKDOWN_BUNDLE_ID:
        default_item = Item("markdown-viewer", "set-default", app, "Rex Markdown is the default Markdown app",
                            settled(journal.owned(hkey, env)), key=hkey)
    elif chosen:
        default_item = Item("markdown-viewer", "set-default", app, "Rex Markdown was the default Markdown app after install",
                            "satisfied-by-user", "kept: the default Markdown app was changed since install; choose "
                            "Rex Markdown for .md files in Finder's Get Info to use it again", key=hkey)
    else:
        default_item = Item("markdown-viewer", "set-default", app, "make Rex Markdown the default app for Markdown "
                            "files; the previous default is recorded and restored by uninstall", "will-change", key=hkey,
                            entry=handler, prepare=prepare_handler, op=set_default)
    return [app_item, default_item]


PLANNERS = {"init": plan_init, "cli": plan_cli, "skill": plan_skill, "claude-hooks": plan_claude_hooks,
            "workspace-keeper": plan_keeper, "markdown-viewer": plan_markdown_viewer}
