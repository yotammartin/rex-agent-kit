"""How the kit finds Rex, Python and the agents' executables, in one place.

lua/rex-agent-kit/tools.lua follows the same order for Rex and Python (it can't call this module before it has found
Python). The Mac app and launchd start processes with a shorter PATH than a shell, so well-known folders are tried
before PATH, and an unrelated `rex` on PATH (Homebrew has one) comes last.

usage: kit_env.py check [--json]   where each tool resolves to, and whether the panel's agent icons are available
"""
import json, os, shutil, sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BIN = ROOT / "bin"
AGENT_COMMANDS = {"claude": "claude", "codex": "codex", "gemini": "agy", "copilot": "copilot"}
REX_APP = "Rex.app/Contents/Helpers/Rex Server.rex/Contents/MacOS/rex"
ICON_BUNDLE = "Rex.app/Contents/Resources/SuperBlockIcons_SuperBlockIcons.bundle"
APP_FOLDERS = ("/Applications", "~/Applications")


class MissingExecutable(RuntimeError):
    pass


def _home(path):
    return os.path.expanduser(path)


def _executable(path):
    return os.path.isfile(path) and os.access(path, os.X_OK)


def _search(name, folders, path_env):
    for folder in folders:
        candidate = os.path.join(_home(folder), name)
        if _executable(candidate):
            return candidate
    return shutil.which(name, path=path_env)


def rex_binary():
    """$REX_CLI, else a known install location, else `rex` on PATH."""
    override = os.environ.get("REX_CLI")
    if override:
        if not _executable(_home(override)):
            raise MissingExecutable(f"$REX_CLI ({override}) is not an executable file")
        return _home(override)
    app_paths = [os.path.join(_home(folder), REX_APP) for folder in APP_FOLDERS]
    for candidate in [_home("~/.local/bin/rex"), "/opt/homebrew/bin/rex", "/usr/local/bin/rex", *app_paths]:
        if _executable(candidate):
            return candidate
    found = shutil.which("rex")
    if found:
        return found
    raise MissingExecutable("the rex command was not found: install Rex.app and link its CLI into ~/.local/bin "
                            "(https://www.superlogical.com/rex/docs), or set $REX_CLI")


def agent_binary(kind, env=None):
    """The absolute path the agent `kind` starts from, or MissingExecutable naming where it looked. Folders come
    before PATH because the Mac app and launchd start processes with a shorter PATH than a shell; $REX_AGENT_KIT_AGENT_DIRS
    (colon separated) replaces the built-in list."""
    command = AGENT_COMMANDS.get(kind)
    if command is None:
        raise MissingExecutable(f"unknown agent {kind!r} (claude, codex, gemini or copilot)")
    env = env or os.environ
    folders = [f for f in (env.get("REX_AGENT_KIT_AGENT_DIRS") or "~/.local/bin:/opt/homebrew/bin:/usr/local/bin").split(":") if f]
    found = _search(command, folders, env.get("PATH"))
    if not found:
        raise MissingExecutable(f"{command} (the {kind} agent) was not found in {', '.join(folders)} or on PATH: "
                                "install it, add its folder to PATH, or list its folder in $REX_AGENT_KIT_AGENT_DIRS")
    return found


def tool(name):
    """argv prefix for one of the kit's bin/ scripts, run by the Python that is running this."""
    return [sys.executable, str(BIN / name)]


def icon_bundle():
    for folder in APP_FOLDERS:
        path = os.path.join(_home(folder), ICON_BUNDLE)
        if os.path.isdir(path):
            return path
    return None


def check():
    report = {"python": sys.executable, "icons": icon_bundle() if shutil.which("swift") else None}
    for label, find in [("rex", rex_binary)] + [(kind, lambda kind=kind: agent_binary(kind)) for kind in AGENT_COMMANDS]:
        try:
            report[label] = find()
        except MissingExecutable as error:
            report[label] = None
            report.setdefault("problems", {})[label] = str(error)
    if report["icons"] is None:
        report.setdefault("problems", {})["icons"] = ("the sub-agents panel falls back to text glyphs: icons need "
                                                      "Rex.app in /Applications and the Xcode command line tools (swift)")
    return report


def main(argv):
    if argv[1:2] != ["check"]:
        print(__doc__.strip(), file=sys.stderr)
        return 2
    report = check()
    if "--json" in argv:
        print(json.dumps(report, indent=1))
    else:
        for label, value in report.items():
            if label != "problems":
                print(f"{label:8} {value or 'missing'}")
        for label, problem in report.get("problems", {}).items():
            print(f"fix {label}: {problem}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
