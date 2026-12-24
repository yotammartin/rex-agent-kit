"""Paths, the install journal, the lock and small filesystem helpers shared by the installer modules."""
import fcntl
import hashlib
import json
import os
from pathlib import Path
import shutil
import re
import subprocess
import sys
import tempfile
import time

LABEL = "dev.rex-agent-kit.workspaces"
FEATURES = ("init", "cli", "skill", "claude-hooks", "workspace-keeper", "markdown-viewer")
MARKDOWN_BUNDLE_ID = "dev.rex-agent-kit.markdown"
START = "-- >>> rex-agent-kit >>>"
END = "-- <<< rex-agent-kit <<<"
SECRET_KEY = re.compile(r"(?:^|_)(?:KEY|TOKEN|SECRET|PASSWORD|AUTH|CREDENTIALS)(?:_|$)|^ANTHROPIC_CUSTOM_HEADERS$", re.I)


class Fail(Exception):
    pass


class Env:
    def __init__(self):
        self.home = Path(os.path.expanduser("~"))
        self.root = Path(__file__).resolve().parents[1]
        self.state = Path(os.environ.get("XDG_STATE_HOME") or self.home / ".local/state") / "rex-agent-kit"
        rex_config = os.environ.get("REX_CONFIG")
        config_dir = Path(os.environ.get("XDG_CONFIG_HOME") or self.home / ".config") / "rex"
        self.init_path = Path(os.path.abspath(rex_config)) if rex_config else config_dir / "init.lua"
        self.options_path = self.init_path.parent / "rex-agent-kit.lua"
        self.bin_dir = self.home / ".local/bin"
        self.claude_dir = self.home / ".claude"
        self.plist = self.home / "Library/LaunchAgents" / (LABEL + ".plist")
        self.markdown_app = self.home / "Applications/Rex Markdown.app"
        self.cache = self.home / "Library/Caches/rex-agent-kit"
        self.lsregister = os.environ.get("REX_AGENT_KIT_LSREGISTER") or (
            "/System/Library/Frameworks/CoreServices.framework/Frameworks/LaunchServices.framework/Support/lsregister")
        self.scratch = []
        self.backups = {}
        self.agent_choices = {}  # {kind: {"model", "effort"}} answered at install, written into a new options file
        self.stamp = time.strftime("%Y%m%d-%H%M%S") + f"-{os.getpid()}"

    def scratch_dir(self):
        path = tempfile.mkdtemp(prefix="rex-agent-kit-")
        self.scratch.append(path)
        return Path(path)

    def cleanup(self):
        for path in self.scratch:
            shutil.rmtree(path, ignore_errors=True)

    def backup(self, path):
        """One copy per file per run, kept for manual recovery; uninstall never reads it."""
        if path.exists() and path not in self.backups:
            copy = path.with_name(f"{path.name}.bak-rex-agent-kit-{self.stamp}")
            shutil.copy2(path, copy)
            self.backups[path] = str(copy)
        return self.backups.get(path)


def run(command, **kwargs):
    """Completed process, or None when the executable is missing."""
    try:
        return subprocess.run(command, capture_output=True, text=True, timeout=30, **kwargs)
    except (OSError, subprocess.TimeoutExpired):
        return None


def read_raw(path):
    """File text with its line endings untouched."""
    with open(path, encoding="utf-8", newline="") as handle:
        return handle.read()


def sha(data):
    return hashlib.sha256(data).hexdigest()


def tree_hash(path):
    digest = hashlib.sha256()
    for item in sorted(Path(path).rglob("*")):
        digest.update(str(item.relative_to(path)).encode() + b"\0")
        if item.is_symlink():
            digest.update(os.readlink(item).encode())
        elif item.is_file():
            digest.update(item.read_bytes())
    return digest.hexdigest()


def atomic_write(path, data, mode=None):
    if mode is None:
        mode = path.stat().st_mode & 0o7777 if path.exists() else 0o644
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False, prefix=".rex-agent-kit-") as handle:
        tmp = Path(handle.name)
        try:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
            tmp.chmod(mode)
            os.replace(tmp, path)
        finally:
            tmp.unlink(missing_ok=True)


def missing_dirs(path):
    """Ancestors of path (itself included) that do not exist yet, outermost first."""
    missing = []
    while not path.exists() and path != path.parent:
        missing.append(str(path))
        path = path.parent
    return missing[::-1]


def remove_dirs(created):
    for path in reversed(created or []):
        try:
            os.rmdir(path)
        except OSError:
            pass


class Lock:
    def __init__(self, env):
        self.env = env

    def __enter__(self):
        self.env.state.mkdir(parents=True, exist_ok=True)
        self.handle = open(self.env.state / "install.lock", "w")
        try:
            fcntl.flock(self.handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise Fail("another rex-agent-kit install or uninstall is running")
        return self

    def __exit__(self, *exc):
        self.handle.close()


class Journal:
    """install-journal.json: one entry per change, written as pending before the change and done after it."""

    def __init__(self, env):
        self.path = env.state / "install-journal.json"
        self.entries = []
        try:
            self.entries = json.loads(self.path.read_text())["entries"]
        except FileNotFoundError:
            pass
        except (ValueError, KeyError, TypeError):
            raise Fail(f"{self.path} is unreadable; move it aside to start a fresh journal (changes recorded in "
                       "it will no longer be undone by uninstall)")

    def get(self, key):
        return next((entry for entry in self.entries if entry["key"] == key), None)

    def put(self, entry):
        old = self.get(entry["key"])
        self.entries = [e for e in self.entries if e["key"] != entry["key"]] + [entry]
        return old

    def drop(self, key):
        self.entries = [e for e in self.entries if e["key"] != key]
        self.save()

    def save(self):
        if not self.entries:
            self.path.unlink(missing_ok=True)
            return
        self.path.parent.mkdir(parents=True, exist_ok=True)
        atomic_write(self.path, (json.dumps({"version": 1, "entries": self.entries}, indent=2) + "\n").encode(), 0o600)

    def owned(self, key, env):
        entry = self.get(key)
        if entry and (entry["status"] == "done" or observe(entry, env) == "after"):
            return entry

    def stuck(self, key, env):
        entry = self.get(key)
        return bool(entry and entry["status"] == "pending" and observe(entry, env) == "other")

    def pending(self, features):
        return [e for e in self.entries if e["status"] == "pending" and e["feature"] in features]

    def reconcile(self, env, features):
        """Settle changes an interrupted run left pending in the given features by looking at what exists."""
        for entry in self.pending(features):
            state = observe(entry, env)
            if state == "after":
                entry["status"] = "done"
            elif state == "before":
                self.entries = [e for e in self.entries if e is not entry]
                if entry.get("prev"):
                    self.entries.append(entry["prev"])
        self.save()


def keeper_arguments(env):
    return [sys.executable, str(env.root / "bin/rex-workspaces"), "watch"]


def loaded_job(env):
    """'ours' (same plist path and exact program arguments), 'foreign', 'unloaded' or None when launchctl is missing."""
    result = run(["launchctl", "print", f"gui/{os.getuid()}/{LABEL}"])
    if result is None:
        return None
    if result.returncode != 0:
        return "unloaded"
    lines = [line.strip() for line in result.stdout.splitlines()]
    arguments = []
    if "arguments = {" in lines:
        rest = lines[lines.index("arguments = {") + 1:]
        arguments = rest[:rest.index("}")] if "}" in rest else rest
    return "ours" if f"path = {env.plist}" in lines and arguments == keeper_arguments(env) else "foreign"


def handler_tool(env, build=False):
    """The kit's own build of markdown-viewer/handler.swift in the cache, used to read and change the default Markdown
    app, so no planning or restoring step runs code from the installed bundle. None when it isn't built (and, with
    build, can't be)."""
    source, binary = env.root / "markdown-viewer/handler.swift", env.cache / "rex-markdown-handler"
    fresh = binary.is_file() and binary.stat().st_mtime >= source.stat().st_mtime
    if fresh or (binary.is_file() and not build):
        return binary
    if not build:
        return None
    env.cache.mkdir(parents=True, exist_ok=True)
    env.cache.chmod(0o700)
    staged = binary.with_name(f"{binary.name}.{os.getpid()}")
    built = run(["swiftc", "-O", str(source), "-o", str(staged)])
    if built is None or built.returncode != 0:
        staged.unlink(missing_ok=True)
        raise Fail("building the Markdown handler helper failed: " + ((built.stderr or built.stdout).strip() if built
                                                                       else "swiftc did not run"))
    os.replace(staged, binary)
    return binary


def default_handler(env):
    """Bundle id of the app that opens Markdown ('' for none); None when the helper isn't built or can't run."""
    tool = handler_tool(env)
    result = run([str(tool), "--default-handler"]) if tool else None
    return result.stdout.strip() if result and result.returncode == 0 else None


def event_handlers(path, event):
    data = json.loads(path.read_text())
    return [h for entry in data.get("hooks", {}).get(event, []) for h in entry.get("hooks", [])]


def secret_env_keys(data):
    """Names in the `env` block of a parsed Claude settings document that look like credentials."""
    env = data.get("env") if isinstance(data, dict) else None
    return [name for name in env if SECRET_KEY.search(name)] if isinstance(env, dict) else []


def observe(entry, env):
    """'after' (the change is in place and unchanged), 'before' (it is not there) or 'other' (it differs)."""
    kind, path = entry["kind"], Path(entry["path"])
    if kind == "block":
        if path.is_symlink():
            return "other"
        text = read_raw(path) if path.exists() else ""
        if START not in text:
            return "before"
        intact = text.count(entry["block"]) == 1 and text.count(START) == 1 and text.count(END) == 1
        return "after" if intact else "other"
    if kind == "link":
        if path.is_symlink():
            return "after" if os.readlink(path) == entry["target"] else "other"
        return "other" if path.exists() else "before"
    if kind == "hook":
        if not path.exists():
            return "before"
        try:
            count = event_handlers(path, entry["event"]).count(entry["handler"])
        except (ValueError, AttributeError, TypeError):
            return "other"
        return {0: "before", 1: "after"}.get(count, "other")
    if kind == "handler":
        current = default_handler(env)
        if current == MARKDOWN_BUNDLE_ID:
            return "after"
        return "before" if current is not None and current == (entry["previous"] or "") else "other"
    if kind == "job":
        state = loaded_job(env)
        return {"ours": "after", "unloaded": "before", None: "before"}.get(state, "other")
    if not path.exists() and not path.is_symlink():
        return "before"
    if path.is_symlink() or not (path.is_dir() if kind == "tree" else path.is_file()):
        return "other"
    digest = tree_hash(path) if kind == "tree" else sha(path.read_bytes())
    if digest == entry["after"]:
        return "after"
    return "before" if digest is not None and digest == entry.get("before") else "other"
