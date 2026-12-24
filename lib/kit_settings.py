"""The kit's settings: defaults.json merged with the snapshot the active Rex config published.

Every tool reads settings only through load(). The Lua side (lua/rex-agent-kit/settings.lua) merges and validates the
user's options the same way and hands the result to `kit_settings.py publish`, which is the only writer of
<state>/settings.json. Before the first publish (or when the file is unreadable) load() returns the defaults.

usage: kit_settings.py publish   merged runtime options as JSON on stdin; writes settings.json when it changed
       kit_settings.py show      the effective settings as JSON
       kit_settings.py check     exit 1 with a recovery command when settings.json is unreadable or incompatible
"""
import copy, fcntl, json, os, re, sys, tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
VERSION = 1
# Rex encodes an empty Lua table as a JSON object, so these always round-trip as lists.
LISTS = ("repo_roots", "workspaces", "new_menu_entries")
STRING_LISTS = ("repo_roots", "workspaces")
KINDS = ("claude", "codex", "gemini", "copilot")
PRICED = ("claude", "codex", "gemini")
PRICE_FIELDS = ("input", "output", "cache_read", "cache_write")
ENV_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")


class SettingsError(ValueError):
    pass


def state_dir():
    return os.path.join(os.environ.get("XDG_STATE_HOME") or os.path.expanduser("~/.local/state"), "rex-agent-kit")


def settings_path():
    return os.path.join(state_dir(), "settings.json")


def _strip_notes(value):
    if isinstance(value, dict):
        return {k: _strip_notes(v) for k, v in value.items() if not k.startswith("_")}
    return value


def defaults():
    with open(ROOT / "defaults.json", encoding="utf-8") as f:
        return _strip_notes(json.load(f))


def merge(base, over):
    """Maps merge by key, lists and scalars are replaced, and `false` is a value like any other."""
    if not isinstance(base, dict) or not isinstance(over, dict):
        return copy.deepcopy(over)
    merged = copy.deepcopy(base)
    for key, value in over.items():
        merged[key] = merge(merged[key], value) if key in merged else copy.deepcopy(value)
    return merged


def _normalize(options):
    options = dict(options)
    for key in LISTS:
        if options.get(key) == {}:
            options[key] = []
    return options


def _fail(path, message):
    raise SettingsError(f"{path}: {message}")


def _check_map(path, value, allowed=None):
    if not isinstance(value, dict):
        _fail(path, "expected a table")
    for key in value:
        if allowed is not None and key not in allowed:
            _fail(f"{path}.{key}", "unknown option")


def _check_number(path, value, low, high):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not low <= value <= high:
        _fail(path, f"expected a number from {low} to {high}")


def validate(options):
    """The options normalized (empty tables to lists), or SettingsError naming the first bad key."""
    base = defaults()
    _check_map("options", options, base)
    options = _normalize(options)
    for key in STRING_LISTS:
        value = options.get(key, [])
        if not isinstance(value, list) or not all(isinstance(item, str) and item for item in value):
            _fail(key, "expected a list of non-empty strings")
    entries = options.get("new_menu_entries", [])
    if not isinstance(entries, list):
        _fail("new_menu_entries", "expected a list of { title = ..., command = { ... } } tables")
    for index, entry in enumerate(entries, 1):
        _check_map(f"new_menu_entries[{index}]", entry, ("title", "command"))
        if not isinstance(entry.get("title"), str) or not entry["title"].strip():
            _fail(f"new_menu_entries[{index}].title", "expected a non-empty string")
        command = entry.get("command")
        if not isinstance(command, list) or not command or not all(isinstance(part, str) and part for part in command):
            _fail(f"new_menu_entries[{index}].command", "expected a non-empty list of non-empty strings (program first)")
    agents = options.get("agents", {})
    _check_map("agents", agents, KINDS)
    for kind, fields in agents.items():
        _check_map(f"agents.{kind}", fields, ("model", "effort") + (("settings_file",) if kind == "gemini" else ()))
        for field, value in fields.items():
            if not isinstance(value, str):
                _fail(f"agents.{kind}.{field}", "expected a string (empty keeps the agent's own default)")
    prices = options.get("prices", {})
    _check_map("prices", prices, PRICED)
    for kind, models in prices.items():
        _check_map(f"prices.{kind}", models)
        for model, rates in models.items():
            _check_map(f"prices.{kind}.{model}", rates, PRICE_FIELDS)
            for field, value in rates.items():
                _check_number(f"prices.{kind}.{model}.{field}", value, 0, 10000)
    _check_map("panel", options.get("panel", {}), ("width",))
    if "width" in options.get("panel", {}):
        _check_number("panel.width", options["panel"]["width"], 0.1, 0.6)
    features = options.get("features", {})
    _check_map("features", features, base["features"])
    for feature, value in features.items():
        if not isinstance(value, bool):
            _fail(f"features.{feature}", "expected true or false")
    credentials = options.get("credentials", {})
    _check_map("credentials", credentials, ("keychain", "env", "env_file"))
    env_file = credentials.get("env_file", "")
    if not isinstance(env_file, str) or (env_file and not env_file.startswith(("/", "~/"))):
        _fail("credentials.env_file", "expected a path starting with / or ~/, or empty")
    keychain = credentials.get("keychain", {})
    _check_map("credentials.keychain", keychain, KINDS)
    for kind, item in keychain.items():
        if not isinstance(item, str):
            _fail(f"credentials.keychain.{kind}", "expected a Keychain item name")
    env = credentials.get("env", {})
    _check_map("credentials.env", env)
    for variable, item in env.items():
        if not ENV_NAME.fullmatch(variable):
            _fail(f"credentials.env.{variable}", "expected an environment variable name (letters, digits, _)")
        if not (isinstance(item, str) and item):
            _fail(f"credentials.env.{variable}", "expected a Keychain item name")
    keys = options.get("keys", {})
    _check_map("keys", keys)
    for name, key in keys.items():
        if key is not False and not (isinstance(key, str) and key):
            _fail(f"keys.{name}", "expected a key string, or false to disable")
    return options


def effective(options):
    return merge(defaults(), validate(options))


_cache = {}


def _read_snapshot():
    path = settings_path()
    with open(path, encoding="utf-8") as f:
        snapshot = json.load(f)
    if not isinstance(snapshot, dict) or snapshot.get("version") != VERSION:
        raise SettingsError(f"{path}: not a version {VERSION} snapshot")
    if not isinstance(snapshot.get("settings"), dict):
        raise SettingsError(f"{path}: the snapshot's settings are not a table")
    return effective(snapshot["settings"])


def load():
    """The effective settings. A changed settings.json is picked up on the next call."""
    path = settings_path()
    try:
        stat = os.stat(path)
    except OSError:
        return defaults()
    key = (path, stat.st_mtime_ns, stat.st_size)
    if _cache.get("key") != key:
        try:
            _cache.update(key=key, value=_read_snapshot())
        except (OSError, ValueError):
            _cache.update(key=key, value=defaults())
    return copy.deepcopy(_cache["value"])


def prices_signature():
    return json.dumps(load()["prices"], sort_keys=True)


def publish(options):
    """Write the snapshot atomically; False when the file already held these settings."""
    merged = effective(options)
    snapshot = {"version": VERSION, "settings": merged}
    path = settings_path()
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path + ".lock", "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        try:
            with open(path, encoding="utf-8") as f:
                if json.load(f) == snapshot:
                    return False
        except (OSError, ValueError):
            pass
        handle, temp = tempfile.mkstemp(dir=os.path.dirname(path), prefix=".settings.", suffix=".tmp")
        try:
            with os.fdopen(handle, "w", encoding="utf-8") as f:
                json.dump(snapshot, f, indent=1)
                f.flush()
                os.fsync(f.fileno())
            os.replace(temp, path)
        except BaseException:
            os.unlink(temp)
            raise
    return True


def invalidate():
    """Remove the published snapshot under the publisher's lock; True when it was removed. A symlink, or a file that is
    not a snapshot of this kit, is not ours to remove and is left alone."""
    path = settings_path()
    if not os.path.lexists(path):
        return False
    with open(path + ".lock", "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        try:
            with open(path, encoding="utf-8") as f:
                snapshot = json.load(f)
        except (OSError, ValueError):
            return False
        if os.path.islink(path) or not isinstance(snapshot, dict) or snapshot.get("version") != VERSION:
            return False
        os.unlink(path)
    return True


def check():
    """None when settings.json is absent or good, else (problem, recovery command)."""
    try:
        _read_snapshot()
    except FileNotFoundError:
        return None
    except (OSError, ValueError) as error:
        return str(error), f"rex do kit_publish_settings   (or delete {settings_path()})"
    return None


def main(argv):
    command = argv[1] if len(argv) > 1 else ""
    try:
        if command == "publish":
            changed = publish(json.load(sys.stdin))
            print("published" if changed else "unchanged")
        elif command == "show":
            print(json.dumps(load(), indent=1))
        elif command == "check":
            problem = check()
            if problem:
                print(f"{problem[0]}\nfix: {problem[1]}", file=sys.stderr)
                return 1
        else:
            print(__doc__.strip(), file=sys.stderr)
            return 2
    except (OSError, ValueError) as error:
        print(f"kit_settings: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
