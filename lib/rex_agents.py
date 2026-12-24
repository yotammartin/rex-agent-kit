"""Shared helpers for the rex-* agent scripts: talking to the rex CLI, reading an agent's OSC 7501 status, and the
state files rex-spawn and the turn tracker write under ~/.local/state/rex-agent-kit."""
import fcntl, json, os, re, subprocess, tempfile, time
from contextlib import contextmanager
from urllib.parse import urlsplit

import kit_env, kit_settings

STATE = kit_settings.state_dir()
# {parent block ID: {"name", "session", "children": [{"name", "label", "block", "window", "kind", "cwd", ...}]}}
CHILDREN = os.path.join(STATE, "children.json")
TURNS = os.path.join(STATE, "turns")  # <block>.json per tracked child: turn count kept by `rex-wait --track`
LAUNCH_ARGS = os.path.join(STATE, "launch-args")  # private one-shot files holding a spawned agent's launch flags
LAUNCHES = os.path.join(STATE, "launches.jsonl")  # {terminal, kind, cwd, started, session, pid}: what each block runs

# Claude Code ends a turn that left a background shell running still reporting `working` with this msg; the Stop hook
# (rex-claude-hook) then reports `idle` with msg "waiting: <msg>".
SHELLS_RUNNING = re.compile(r"^\d+ (shell|shells|background tasks?) still running$")
NEEDS_SOMEONE = ("blocked", "error")


class Gone(RuntimeError):
    pass


def rex_command(*args):
    server = os.environ.get("REX_SERVER")
    # Rex sets REX_SERVER to the originating server's Unix socket in local terminals.
    if server:
        address = urlsplit(server)
        if address.scheme != "unix" or address.netloc or not address.path.startswith("/"):
            raise RuntimeError("These wrappers only support a local Rex server. Use rex -S directly for remote hosts.")
    return [kit_env.rex_binary(), "--autostart=false", *args]


def rex(*args):
    try:
        out = subprocess.run(rex_command(*args), capture_output=True, text=True)
    except OSError as error:
        raise RuntimeError(f"could not run rex: {error}") from error
    if out.returncode == 3:
        raise Gone(out.stderr.strip())
    if out.returncode != 0:
        raise RuntimeError(f"rex {' '.join(args[:2])} failed ({out.returncode}): {out.stderr.strip() or out.stdout.strip()}")
    return out.stdout


REFERENCE = re.compile(r"^(?P<name>.*\S)\s+\[(?P<id>(?:block:)?[0-9a-f-]{4,})\]$", re.S)
BLOCK_ID = re.compile(r"block:[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}")
DEFAULT_WINDOW_LABEL = re.compile(r"^Window [0-9a-f]{8}$")
CHILD_TAB_PREFIX = "↳ "  # marks a sub-agent's tab in the sidebar, whose icon can't be changed


def short_id(block):
    return block.rsplit("-", 1)[-1][-6:]


def reference(block):
    """What Copy Reference (⌥⌘C) copies: "<tab name> [<short block id>]"."""
    return f"{display_name(block)} [{short_id(block)}]"


def resolve_block(target):
    """The full block ID for a pasted reference ("fixer [3c62d1]"), a label, a position or an ID suffix, so state
    files keyed by ID are found."""
    match = REFERENCE.match(target.strip())
    if match:
        target = match.group("id")
    if BLOCK_ID.fullmatch(target):
        return target
    if not target:
        raise Gone("empty block target")
    return json.loads(rex("block", "inspect", "--json", "--", target))["block"]["block_id"]


def clean_title(title):
    """A terminal title without the status glyphs agents put in front (Claude's "✳ ", spinners)."""
    return re.sub(r"^[^\w(\[]+", "", title or "").strip()


def display_name(block):
    """Use an explicit pane or tab label, then its program title or executable."""
    info = json.loads(rex("block", "inspect", block, "--json"))["block"]
    if info.get("label") and info["label"] != "shell":
        return info["label"]
    if info.get("window_id"):
        label = json.loads(rex("window", "inspect", info["window_id"], "--json")).get("label") or ""
        if label and not DEFAULT_WINDOW_LABEL.match(label):
            return label
    try:
        title = clean_title(json.loads(rex("block", "call", "-b", block, "title")).get("title"))
    except (RuntimeError, ValueError):
        title = ""
    if title:
        return title
    process = json.loads(rex("block", "call", "-b", block, "process"))
    running = process.get("foreground") or process.get("child") or {}
    return f"{os.path.basename(running.get('argv0') or 'tab')}-{block[-4:]}"


def status_records(block):
    return json.loads(rex("block", "call", "-b", block, "program_status")).get("records") or []


def root_status(block):
    """The block's root OSC 7501 record (`id` empty), or {} when the program reports none."""
    return next((r for r in status_records(block) if not r.get("id")), {})


def agent_status(block, screen=True, records=None):
    """The root record, or a `blocked` one when the agent waits on a modal its root record doesn't show (a secondary
    blocked record outranks a root `idle` or `done`; a `working` root stays working). Startup case:
    Codex reports its hook review as a separate record (id "startup/hooks") and no root record, so rex-wait saw
    "no status". With screen, a known modal drawn on screen counts too (with_screen_modal). `records` saves the
    status call when the caller already has them (block_snapshot)."""
    records = status_records(block) if records is None else records
    record = next((r for r in records if not r.get("id")), {})
    if record.get("state") not in (None, "", "idle", "done"):
        return record
    sub = next((r for r in records if r.get("id") and r.get("state") in NEEDS_SOMEONE), None)
    if sub:
        found = screen_modal(capture(block)) if screen else None
        msg = sub.get("msg") or (found[1] if found else STARTUP_IDS.get(sub["id"], sub["id"]))
        return {"state": sub["state"], "app": record.get("app") or sub.get("app"), "kind": sub.get("kind"),
                "msg": msg, "source": sub["id"]}
    if record.get("state") == "done":
        return record
    return with_screen_modal(block, record) if screen else record


def recorded_sessions():
    """{block: session} for every parent and child rex-spawn recorded."""
    sessions = {}
    for parent, entry in read_children().items():
        for block in [parent, *(child.get("block") for child in entry.get("children", []))]:
            if block and entry.get("session"):
                sessions[block] = entry["session"]
    return sessions


def block_snapshot(blocks):
    """{block: {"session", "window", "records", "title", "status_failed"}} for the open ones among `blocks`, in one
    server round trip per session (lib/block_snapshot.lua) instead of three CLI calls per block; a block missing from
    it is gone. A `rex do` script reads only the session it runs in, so each session is named with -s."""
    hints, by_session = recorded_sessions(), {}
    for block in sorted(set(blocks)):
        by_session.setdefault(hints.get(block, ""), []).append(block)
    script = os.path.join(os.path.dirname(os.path.realpath(__file__)), "block_snapshot.lua")
    found = {}
    for session, wanted in by_session.items():
        target = ["-s", session] if session else []
        try:
            reply = rex("do", *target, script, "--json", "--args", json.dumps({"blocks": wanted}))
        except Gone:  # the session closed, and its blocks with it
            continue
        listed = json.loads(reply or "{}").get("blocks")
        found.update(listed if isinstance(listed, dict) else {})  # Lua sends an empty table as []
    return found


def process_status(block):
    return json.loads(rex("block", "call", "-b", block, "process"))


def agent_processes(process):
    """Identify the foreground agent and its wrappers from Rex's process response."""
    for item in [process.get("foreground"), *(process.get("ancestors") or []), process.get("child")]:
        if not item or not item.get("pid"):
            continue
        names = {os.path.basename(item.get(key) or "") for key in ("name", "invoked_path", "argv0", "script")}
        if "claude" in names or "claude.js" in names:
            yield "claude", item
        elif any(name == "codex" or name.startswith("codex-") for name in names):
            yield "codex", item
        elif "agy" in names:
            yield "gemini", item
        elif any(name == "copilot" or name.startswith("copilot-") for name in names):
            yield "copilot", item


def turn_ended(record):
    """True when this root record says the agent's turn is over: `done` (Claude, Codex and agy all end a turn with it),
    or Claude's background-shell end (`working` + "N shells still running", or the hook's `idle` "waiting: ...")."""
    state, msg = record.get("state"), record.get("msg") or ""
    if state == "done":
        return True
    if state == "working" and SHELLS_RUNNING.match(msg):
        return True
    return state == "idle" and msg.startswith("waiting: ") and bool(SHELLS_RUNNING.match(msg[len("waiting: "):]))


def describe(record):
    """'(claude-code)', '(codex, permission: msg)', '(claude-code, turn 2, 1 shell still running)' parts."""
    parts = [record.get("app") or "no status"]
    if record.get("state") in NEEDS_SOMEONE and record.get("kind"):
        parts.append(record["kind"] + (": " + record["msg"] if record.get("msg") else ""))
    elif record.get("msg"):
        parts.append(record["msg"])
    return parts


# Startup modals some agents draw before (or without) reporting a status: Codex's hook review and folder trust report
# nothing, so rex-wait saw "no status" (Claude's and agy's folder trust report `blocked`, matched here too as a
# fallback). Each is (app, msg, title, option): both the title and the option line must be in the screen's last
# MODAL_LINES lines, the option as a menu line (optionally numbered or behind a cursor), so text that merely quotes
# them (a transcript, a diff) doesn't count. Strings from the Codex 0.174 binary, Claude's dialog and agy's binary.
MODAL_LINES = 30
STARTUP_MODALS = (
    ("codex", "Hooks need review", "Hooks need review", "Trust all and continue"),
    ("codex", "trust this folder", "Trust this folder?", "Trust and continue"),
    ("antigravity", "trust this folder", "Trust this folder?", "Yes, I trust this folder"),
    ("antigravity", "trust this folder", "Do you trust the contents of this project?", "Yes, I trust this folder"),
    ("claude-code", "trust this folder", "trust this folder", "Yes, I trust this folder"),  # after agy's: same option
    ("claude-code", "enable MCP servers", "Select any you wish to enable.", "Enable selected"),  # the plural dialog
)
STARTUP_IDS = {"startup/hooks": "Hooks need review"}  # msg for a sub-record that has none (Codex 0.174)
MENU_LINE = re.compile(r"^[\s│┃|>›❯▶●○◯*-]*(?:\d+[.)]\s*)?(?P<text>.*?)[\s│┃|]*$")


def screen_modal(text):
    """(app, msg) of a startup modal at the bottom of a screen capture, else None."""
    lines = [line for line in text.splitlines() if line.strip()][-MODAL_LINES:]
    options = {MENU_LINE.match(line).group("text") for line in lines}
    tail = "\n".join(lines).lower()
    for app, msg, title, option in STARTUP_MODALS:
        if title.lower() in tail and any(o.startswith(option) for o in options):
            return app, msg
    return None


def capture(block):
    try:
        return rex("capture", "-b", block, "--trim")
    except (RuntimeError, ValueError):  # Gone included: the caller's next status read reports it
        return ""


def with_screen_modal(block, record):
    """record, or a `blocked` record built from a startup modal on the block's screen when the agent reports neither
    blocked/error nor activity (no status, or idle). Marked "source": "screen"."""
    if record.get("state") not in (None, "", "idle", "done"):
        return record
    found = screen_modal(capture(block))
    if not found:
        return record
    app, msg = found
    return {"state": "blocked", "app": record.get("app") or app, "kind": "permission", "msg": msg, "source": "screen"}


def blocked_signature(record):
    """What makes two needs-someone records the same prompt (updated_at and owner change on every report)."""
    return record.get("state"), record.get("kind"), record.get("msg")


def safe_name(block):
    return re.sub(r"[^A-Za-z0-9._-]", "_", block)


def turns_path(block):
    return os.path.join(TURNS, safe_name(block) + ".json")


def read_turns(block):
    """The tracker's state for block, or None when no live tracker follows it."""
    try:
        with open(turns_path(block)) as f:
            data = json.load(f)
        if (not isinstance(data, dict) or data.get("block") != block or type(data.get("turn")) is not int
                or type(data.get("pid")) is not int or data["pid"] <= 1):
            return None
        os.kill(data["pid"], 0)
        return data
    except (OSError, ValueError, KeyError, TypeError):
        return None


def write_json(path, data):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = f"{path}.{os.getpid()}.tmp"
    with open(tmp, "w") as f:
        json.dump(data, f)
    os.replace(tmp, path)


def read_children():
    try:
        with open(CHILDREN) as f:
            return json.load(f)
    except FileNotFoundError:
        return {}


@contextmanager
def state_lock(path, *, blocking=True):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path + ".lock", "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | (0 if blocking else fcntl.LOCK_NB))
        yield


def add_child(parent, parent_name, session, child):
    """Adds child under parent in children.json. The caller holds the children lock."""
    data = read_children()
    entry = data.setdefault(parent, {"name": parent_name, "session": session, "children": []})
    entry.update(name=parent_name, session=session)
    entry["children"].append(child)
    write_json(CHILDREN, data)


def record_launch(block, kind, session, *, pid=None, cwd=None):
    if not BLOCK_ID.fullmatch(block or ""):
        return
    row = {"terminal": block, "kind": kind, "cwd": cwd or os.getcwd(), "started": now_ms(), "session": session}
    if pid:
        row["pid"] = pid
    os.makedirs(os.path.dirname(LAUNCHES), exist_ok=True)
    with open(LAUNCHES, "a", encoding="utf-8") as f:
        f.write(json.dumps(row) + "\n")


def stash_launch_args(args):
    """The path of a private (0600) file holding `args` for `rex-agent <kind> --launch-file <path>`. Launch flags can carry
    a credential (a native --settings value), and a command line is shown by Rex, `ps` and children.json."""
    os.makedirs(LAUNCH_ARGS, exist_ok=True)
    os.chmod(LAUNCH_ARGS, 0o700)
    handle, path = tempfile.mkstemp(dir=LAUNCH_ARGS, suffix=".json")
    with os.fdopen(handle, "w", encoding="utf-8") as f:
        json.dump(args, f)
    return path


def discard_launch_args(path):
    try:
        os.unlink(path)
    except FileNotFoundError:
        pass


def take_launch_args(path):
    """The args stashed at `path` (a file under LAUNCH_ARGS), which is deleted: they are read once."""
    path = os.path.realpath(path)
    if os.path.dirname(path) != os.path.realpath(LAUNCH_ARGS):
        raise ValueError(f"{path} is not a launch file")
    with open(path, encoding="utf-8") as f:
        args = json.load(f)
    discard_launch_args(path)
    if not isinstance(args, list) or not all(isinstance(arg, str) for arg in args):
        raise ValueError(f"{path} does not hold a list of arguments")
    return args


def now_ms():
    return int(time.time() * 1000)


def block_event(line, block):
    """(name, payload) of a `rex events --json` line about block, else None. Closing a block is a session event."""
    try:
        event = (json.loads(line).get("payload") or {}).get("event") or {}
    except ValueError:
        return None
    payload = event.get("payload") or {}
    if event.get("type") == "block_closed" and payload.get("block_id") == block:
        return "block_closed", payload
    if event.get("type") == "block_event" and payload.get("block_id") == block:
        return payload.get("name"), payload.get("payload") or {}
    return None


def start_events(block):
    """A `rex events` stream for block's session, started before the first status read so no transition is missed."""
    return subprocess.Popen(rex_command("events", "-s", block, "--json"), stdout=subprocess.PIPE,
                            stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL)


def adopt_tab_name(block, window):
    """When the person renamed a child's tab in the sidebar, make that its name everywhere: the children.json record
    (the panel, ⌘⇧A, rex-children), the block label (rex-ref, labels as targets) and the tab it reopens in.
    Returns the name in force."""
    shown = json.loads(rex("window", "inspect", window, "--json")).get("label") or ""
    label = shown.removeprefix(CHILD_TAB_PREFIX).strip()
    if not label or DEFAULT_WINDOW_LABEL.match(label):
        return None
    if shown != CHILD_TAB_PREFIX + label:  # renamed without the marker: put it back
        try:
            rex("window", "rename", window, CHILD_TAB_PREFIX + label)
        except RuntimeError:
            pass
    with state_lock(CHILDREN):
        data = read_children()
        for entry in data.values():
            for child in entry.get("children", []):
                if child.get("block") == block and child.get("label") != label:
                    child.update(name=label, label=label)
                    write_json(CHILDREN, data)
                    rex("block", "rename", block, label)
                    return label
    return label


def live_blocks():
    """The IDs of every block that exists now, shown or detached, in every session (one call). A block held for undo
    after a close is not among them."""
    lines = rex("block", "ls", "-A", "--short=false").splitlines()
    if not lines or " ID " not in lines[0]:
        return set()
    at = lines[0].index(" ID ") + 1  # an aligned table whose labels may hold spaces: read the column by its offset
    return {line[at:].split()[0] for line in lines[1:] if len(line) > at and line[at:].split()}


def live_descendants(parent, data, live, seen=None):
    """The live children, grandchildren... of `parent`, deepest first (the order to stop them in)."""
    seen = seen if seen is not None else {parent}
    found = []
    for child in (data.get(parent) or {}).get("children", []):
        block = child.get("block")
        if block in seen:
            continue
        seen.add(block)
        found.extend(live_descendants(block, data, live, seen))
        if block in live:
            found.append(block)
    return found


def recorded_parent(block, data):
    return next((parent for parent, entry in data.items()
                 if any(c.get("block") == block for c in entry.get("children", []))), None)


def orphan_roots(data, live):
    """Closed parents whose sub-agents still run with no live ancestor above them to list them: the "Orphaned" ones."""
    roots = []
    for parent in data:
        if parent in live or not live_descendants(parent, data, live):
            continue
        above, seen = recorded_parent(parent, data), {parent}
        while above and above not in live and above not in seen:
            seen.add(above)
            above = recorded_parent(above, data)
        if above is None or above in seen:
            roots.append(parent)
    return roots
