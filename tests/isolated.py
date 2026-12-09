"""Import first: points HOME and the state folder at a temporary folder, so no test reaches the real ones."""
import atexit, os, shutil, tempfile

ROOT = tempfile.mkdtemp(prefix="rex-agent-kit-tests-")
atexit.register(shutil.rmtree, ROOT, ignore_errors=True)
os.environ["HOME"] = ROOT
os.environ["XDG_STATE_HOME"] = os.path.join(ROOT, "state")
os.environ.pop("XDG_CONFIG_HOME", None)
for name in ("REX_CLI", "REX_SERVER", "REX_BLOCK", "REX_CONFIG", "CLAUDE_CONFIG_DIR", "CODEX_HOME"):
    os.environ.pop(name, None)


def enter(case, manager):
    """TestCase.enterContext for Python 3.9 and 3.10, which the kit's tools support."""
    value = manager.__enter__()
    case.addCleanup(manager.__exit__, None, None, None)
    return value
