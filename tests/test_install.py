import hashlib
import io
import json
import os
import plistlib
import re
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from types import SimpleNamespace
from unittest.mock import patch

sys.dont_write_bytecode = True
REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "lib"))
import kit_install
import kit_install_env
import kit_install_features
import kit_settings

FAKE_REX = """#!/bin/sh
echo "rex $* [CLAUDE_CONFIG_DIR=$CLAUDE_CONFIG_DIR]" >> "$FAKE_LOG"
[ "$1" = --autostart=false ] && shift
case "$1 $2" in
  "config --help") [ -n "$FAKE_NOT_REX" ] && { echo "Task config not found" >&2; exit 1; }; echo "Rex reads init.lua"; exit 0;;
  "config check") echo "bindings: 1"; exit 0;;
  "skill setup") mkdir -p "$CLAUDE_CONFIG_DIR/skills/rex"; echo skill > "$CLAUDE_CONFIG_DIR/skills/rex/SKILL.md"
                 echo '{"hooks":{}}' > "$CLAUDE_CONFIG_DIR/settings.json"; exit 0;;
  "client ls") echo '{"clients":[{"client_id":"c","info":{"kind":"app"}}]}'; exit 0;;
  "client inspect") if [ -n "$FAKE_NO_ACTIONS" ]; then echo '{"actions":[]}'; else echo '{"actions":[{"name":"client.close"}]}'; fi; exit 0;;
  "do kit_publish_settings") [ -n "$FAKE_NO_ACTION" ] && { echo "unknown action kit_publish_settings" >&2; exit 1; }; echo published; exit 0;;
esac
"""
FAKE_LAUNCHCTL = """#!/bin/sh
echo "launchctl $*" >> "$FAKE_LOG"
loaded="$FAKE_STATE/loaded"
case "$1" in
  print) [ -f "$loaded" ] && { cat "$loaded"; exit 0; }; echo "Could not find service" >&2; exit 113;;
  bootstrap) [ -n "$FAKE_BOOTSTRAP_FAIL" ] && { echo "Bootstrap failed: 5" >&2; exit 5; }
             printf 'path = %s\\nprogram = %s\\narguments = {\\n%s\\n}\\n' "$3" "$FAKE_PROGRAM" "$FAKE_ARGS" > "$loaded";;
  bootout) rm -f "$loaded";;
esac
"""
FAKE_SECURITY = '#!/bin/sh\necho "security $*" >> "$FAKE_LOG"\nexit 44\n'
FAKE_SWIFTC = """#!/bin/sh
echo "swiftc $*" >> "$FAKE_LOG"
while [ $# -gt 0 ]; do [ "$1" = -o ] && out="$2"; shift; done
cat > "$out" <<'BINARY'
#!/bin/sh
case "$1" in
  --default-handler) cat "$FAKE_STATE/handler" 2>/dev/null; exit 0;;
  --set-default) echo "set-default $2" >> "$FAKE_LOG"
                 [ -n "$FAKE_SET_DEFAULT_FAIL" ] && exit 1
                 case " $FAKE_GONE " in *" $2 "*) exit 3;; esac
                 echo "$2" > "$FAKE_STATE/handler"; exit 0;;
esac
BINARY
chmod +x "$out"
"""
FAKE_CODESIGN = '#!/bin/sh\necho "codesign $*" >> "$FAKE_LOG"\n'
FAKE_LSREGISTER = '#!/bin/sh\necho "lsregister $*" >> "$FAKE_LOG"\n[ -n "$FAKE_LSREGISTER_FAIL" ] && exit 1\nexit 0\n'
VENDOR = {"type": "command", "command": "/bin/sh -c 'rex --autostart=false __internal session-start --agent claude "
                                        "--feature-session-naming=false 2>/dev/null || true'", "timeout": 5}
USER_HOOK = {"type": "command", "command": "my-own-hook"}


class InstallCase(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        base = Path(temp.name).resolve()
        self.home, self.fake = base / "home", base / "fake"
        for folder in (self.home / "tmp", self.fake / "bin", self.fake / "state"):
            folder.mkdir(parents=True)
        for name, body in (("rex", FAKE_REX), ("launchctl", FAKE_LAUNCHCTL), ("security", FAKE_SECURITY)):
            (self.fake / "bin" / name).write_text(body)
            (self.fake / "bin" / name).chmod(0o755)
        self.log = self.fake / "log"
        self.env = {"HOME": str(self.home), "TMPDIR": str(self.home / "tmp"), "FAKE_LOG": str(self.log),
                    "FAKE_STATE": str(self.fake / "state"), "FAKE_PROGRAM": str(REPO / "bin/rex-workspaces"),
                    "FAKE_ARGS": f"\t{sys.executable}\n\t{REPO / 'bin/rex-workspaces'}\n\twatch",
                    "PATH": f"{self.fake / 'bin'}:/usr/bin:/bin", "REX_CLI": str(self.fake / "bin/rex")}
        self.config = self.home / ".config/rex"
        self.claude = self.home / ".claude"
        self.settings = self.claude / "settings.json"
        self.journal = self.home / ".local/state/rex-agent-kit/install-journal.json"
        self.plist = self.home / "Library/LaunchAgents/dev.rex-agent-kit.workspaces.plist"

    def kit(self, *args, extra=None, cwd=None):
        return subprocess.run([sys.executable, "-B", str(REPO / "bin/rex-agent-kit"), *args], env={**self.env, **(extra or {})},
                              capture_output=True, text=True, stdin=subprocess.DEVNULL, cwd=cwd)

    def inproc(self, *args):
        with patch.dict(os.environ, self.env, clear=True), redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            return kit_install.main(list(args))

    def plan(self, *args):
        result = self.kit("install", "--plan", *args)
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)

    def install(self, only, **kwargs):
        return self.kit("install", "--yes", f"--only={only}", **kwargs)

    def snapshot(self):
        out = {}
        for path in sorted(self.home.rglob("*")):
            rel = str(path.relative_to(self.home))
            if path.is_symlink():
                out[rel] = ("link", os.readlink(path))
            elif path.is_dir():
                out[rel] = ("dir",)
            else:
                out[rel] = ("file", hashlib.sha256(path.read_bytes()).hexdigest(), path.stat().st_mode)
        return out

    def calls(self):
        return self.log.read_text().splitlines() if self.log.exists() else []

    def write(self, path, text):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
        return path

    def statuses(self, only):
        return {(i["action"], Path(i["path"]).name): i["status"] for i in self.plan(f"--only={only}")}

    def hook_commands(self):
        data = json.loads(self.settings.read_text())
        return [h["command"] for e in data["hooks"]["SessionStart"] for h in e["hooks"]]


class Contract(InstallCase):
    def test_plan_and_doctor_write_nothing_and_stdout_is_json(self):
        self.write(self.config / "init.lua", "-- mine\nrex.bind('a', 'b')\n")
        self.write(self.settings, "{}")
        before = self.snapshot()
        items = self.plan()
        self.assertEqual({i["feature"] for i in items}, {"init", "cli", "skill", "claude-hooks", "workspace-keeper",
                                                         "markdown-viewer"})
        for item in items:
            self.assertEqual(set(item), {"feature", "action", "path", "detail", "status", "done", "next"})
            self.assertEqual(item["done"], item["status"] in {"already-done", "satisfied-by-user"})
            self.assertIn(item["status"], {"will-change", "already-done", "satisfied-by-user", "conflict", "needs-reload"})
        self.assertEqual(json.loads(self.kit("uninstall", "--plan").stdout), [])
        self.assertEqual(self.kit("doctor", "--json").returncode, 0)
        self.kit("install")
        self.assertEqual(self.snapshot(), before)
        self.assertEqual([c for c in self.calls() if "skill setup" in c or "bootstrap" in c], [])

    def test_arguments_fail_before_anything_runs(self):
        before = self.snapshot()
        bad = self.kit("install", "--yes", "--only=init,codex-hook")
        self.assertEqual((bad.returncode, "codex-hook" in bad.stderr), (2, True))
        self.assertEqual(self.kit("install", "--yes").returncode, 2)
        blind = self.kit("install")
        self.assertEqual(blind.returncode, 2)
        self.assertEqual(len(json.loads(blind.stdout)), len(self.plan()))
        self.assertIn("--yes", blind.stderr)
        self.assertEqual(self.snapshot(), before)

    def test_rerun_is_idempotent(self):
        self.assertEqual(self.install("init,cli,claude-hooks").returncode, 0)
        after, journal = self.snapshot(), self.journal.read_text()
        again = self.install("init,cli,claude-hooks")
        self.assertEqual(again.returncode, 0, again.stderr)
        self.assertEqual((self.snapshot(), self.journal.read_text()), (after, journal))
        self.assertEqual({i["status"] for i in self.plan("--only=cli,claude-hooks")}, {"already-done"})


class Init(InstallCase):
    def test_init_only_install_creates_files_and_no_links(self):
        result = self.install("init")
        self.assertEqual(result.returncode, 0, result.stderr)
        text = (self.config / "init.lua").read_text()
        self.assertTrue(text.startswith("-- >>> rex-agent-kit >>>"))
        self.assertIn(f'local REX_AGENT_KIT_ROOT = "{REPO}"', text)
        self.assertEqual((self.config / "rex-agent-kit.lua").read_text(), (REPO / "templates/rex-agent-kit.lua").read_text())
        self.assertFalse((self.home / ".local/bin").exists())
        self.assertFalse(self.claude.exists() or self.plist.exists())
        self.assertEqual({i["status"] for i in self.plan("--only=init")}, {"needs-reload", "already-done"})

    def test_block_goes_before_the_first_code_line_and_keeps_the_rest(self):
        user = "#!/usr/bin/env rex\n-- mine\n--[[ long\ncomment ]]\n\nrex.bind('x', 'y')\nrex.bind('z', 'w')\n"
        self.write(self.config / "init.lua", user)
        (self.config / "init.lua").chmod(0o640)
        self.assertEqual(self.install("init").returncode, 0)
        text = (self.config / "init.lua").read_text()
        self.assertTrue(text.index("-- <<< rex-agent-kit <<<") < text.index("rex.bind('x'"))
        self.assertTrue(text.index("long\ncomment ]]") < text.index("-- >>>"))
        self.assertEqual((self.config / "init.lua").stat().st_mode & 0o777, 0o640)
        self.assertEqual(len(list(self.config.glob("init.lua.bak-rex-agent-kit-*"))), 1)
        self.assertEqual(self.kit("uninstall", "--yes").returncode, 0)
        self.assertEqual((self.config / "init.lua").read_text(), user)
        self.assertFalse((self.config / "rex-agent-kit.lua").exists())

    def test_symlinked_duplicated_and_edited_markers_are_conflicts(self):
        real = self.write(self.home / "dotfiles/init.lua", "rex.bind('a', 'b')\n")
        (self.config).mkdir(parents=True)
        (self.config / "init.lua").symlink_to(real)
        self.assertEqual(self.statuses("init")[("insert-block", "init.lua")], "conflict")
        (self.config / "init.lua").unlink()
        self.assertEqual(self.install("init").returncode, 0)
        block = (self.config / "init.lua").read_text()
        self.write(self.config / "init.lua", block + block)
        self.assertEqual(self.statuses("init")[("insert-block", "init.lua")], "conflict")
        self.write(self.config / "init.lua", block.replace("require", "-- require"))
        self.assertEqual(self.statuses("init")[("insert-block", "init.lua")], "conflict")
        self.assertEqual(self.install("init").returncode, 1)

    def test_loading_the_kit_by_hand_is_satisfied_by_user(self):
        self.write(self.config / "init.lua", 'require("rex-agent-kit").setup({})\n')
        self.assertEqual(self.statuses("init")[("insert-block", "init.lua")], "satisfied-by-user")


class Features(InstallCase):
    def populated_home(self):
        self.write(self.config / "init.lua", "-- mine\nrex.bind('a', 'b')\n")
        self.write(self.settings, json.dumps({"model": "opus", "hooks": {"SessionStart": [{"hooks": [VENDOR]}]}}, indent=2) + "\n")
        foreign = self.home / ".local/bin" / ("rex-spawn" if (REPO / "bin/rex-spawn").exists() else link_names_in_repo()[0])
        self.write(foreign, "#!/bin/sh\necho mine\n")
        return foreign

    def test_populated_home_keeps_foreign_command_and_vendor_hook(self):
        foreign = self.populated_home()
        self.assertEqual(self.statuses("cli")[("link", foreign.name)], "conflict")
        self.assertEqual(self.install("init,claude-hooks,skill").returncode, 0)
        self.assertEqual(foreign.read_text(), "#!/bin/sh\necho mine\n")
        data = json.loads(self.settings.read_text())
        self.assertEqual(data["model"], "opus")
        self.assertEqual(data["hooks"]["SessionStart"][0], {"hooks": [VENDOR]})
        self.assertEqual({e["hooks"][0]["command"].split()[0] for e in data["hooks"]["SessionStart"][1:]}, {"/bin/sh"})
        self.assertIn("exec " + str(REPO / "bin/rex-claude-hook") + " --session-start", self.hook_commands()[1])
        self.assertEqual(self.kit("install", "--yes", "--only=cli").returncode, 1)

    def test_each_feature_touches_only_its_planned_destinations(self):
        for feature in ("init", "cli", "skill", "claude-hooks", "workspace-keeper"):
            before = self.snapshot()
            planned = [Path(i["path"]) for i in self.plan(f"--only={feature}") if i["status"] == "will-change"]
            self.assertTrue(planned, feature)
            self.assertEqual(self.install(feature).returncode, 0, feature)
            changed = {k for k, v in self.snapshot().items() if before.get(k) != v and v[0] != "dir"}
            allowed = [p.relative_to(self.home) for p in planned]
            for rel in changed:
                ok = (any(Path(rel).is_relative_to(p) for p in allowed) or ".bak-rex-agent-kit-" in rel
                      or rel.startswith(".local/state/rex-agent-kit/"))
                self.assertTrue(ok, f"{feature} touched {rel}")
        self.assertEqual(list((self.home / "tmp").iterdir()), [])
        self.assertFalse([c for c in self.calls() if c.startswith("security")])

    def test_skill_is_staged_in_a_scratch_profile_and_never_replaced(self):
        self.assertEqual(self.install("skill").returncode, 0)
        self.assertEqual([p.name for p in (self.claude / "skills/rex").iterdir()], ["SKILL.md"])
        self.assertFalse(self.settings.exists())
        staged = [c for c in self.calls() if "skill setup" in c]
        self.assertEqual(len(staged), 1)
        self.assertNotIn(str(self.claude), staged[0])
        self.kit("uninstall", "--yes")
        (self.claude / "skills/rex").mkdir(parents=True)
        self.assertEqual(self.statuses("skill")[("copy-skill", "rex")], "satisfied-by-user")

    def test_claude_hooks_decline_malformed_json_and_symlinks(self):
        self.write(self.settings, "{not json")
        self.assertEqual({i["status"] for i in self.plan("--only=claude-hooks")}, {"conflict"})
        self.assertEqual(self.install("claude-hooks").returncode, 1)
        self.assertEqual(self.settings.read_text(), "{not json")
        self.settings.unlink()
        real = self.write(self.home / "dotfiles/settings.json", "{}")
        self.settings.symlink_to(real)
        self.assertEqual({i["status"] for i in self.plan("--only=claude-hooks")}, {"conflict"})
        self.assertEqual(real.read_text(), "{}")

    def test_hook_command_is_inert_outside_rex_and_survives_odd_paths(self):
        from types import SimpleNamespace
        from kit_install_features import hook_handler
        self.assertEqual(self.install("claude-hooks").returncode, 0)
        command = self.hook_commands()[0]
        outside = subprocess.run(["/bin/sh", "-c", command], input="payload", text=True, capture_output=True,
                                 env={"PATH": "/usr/bin:/bin"})
        self.assertEqual((outside.returncode, outside.stdout, outside.stderr), (0, "", ""))
        odd = self.home / "a b's"
        (odd / "bin").mkdir(parents=True)
        (odd / "bin/rex-claude-hook").write_text('#!/bin/sh\necho "ran $1"\n')
        (odd / "bin/rex-claude-hook").chmod(0o755)
        inside = subprocess.run(["/bin/sh", "-c", hook_handler(SimpleNamespace(root=odd), "--stop")["command"]],
                                capture_output=True, text=True, env={"PATH": "/usr/bin:/bin", "REX_BLOCK": "block:1"})
        self.assertEqual(inside.stdout, "ran --stop\n")

    def test_pre_existing_vendor_hook_survives_uninstall(self):
        original = json.dumps({"hooks": {"SessionStart": [{"hooks": [VENDOR, USER_HOOK]}]}, "theme": "dark"}, indent=4) + "\n"
        self.write(self.settings, original)
        self.assertEqual(self.install("claude-hooks").returncode, 0)
        self.assertEqual(len(self.hook_commands()), 3)
        self.assertEqual(self.kit("uninstall", "--yes").returncode, 0)
        self.assertEqual(self.settings.read_text(), original)

    def test_late_link_conflict_leaves_nothing_half_installed(self):
        names = link_names_in_repo()
        self.write(self.home / ".local/bin" / names[-1], "mine\n")
        before = self.snapshot()
        result = self.install("init,cli")
        self.assertEqual(result.returncode, 1)
        self.assertEqual(self.snapshot(), before)
        self.assertFalse(self.journal.exists())

    def test_interrupted_link_install_is_reconciled_on_rerun(self):
        calls, real = [], os.symlink

        def crash(source, link):
            calls.append(link)
            if len(calls) == 3:
                raise RuntimeError("killed")
            real(source, link)

        with patch("os.symlink", crash), self.assertRaises(RuntimeError):
            self.inproc("install", "--yes", "--only=cli")
        entries = json.loads(self.journal.read_text())["entries"]
        self.assertEqual([e["status"] for e in entries], ["done", "done", "pending"])
        self.assertEqual(self.inproc("install", "--yes", "--only=cli"), 0)
        self.assertEqual({e["status"] for e in json.loads(self.journal.read_text())["entries"]}, {"done"})
        self.assertTrue(all((self.home / ".local/bin" / n).is_symlink() for n in link_names_in_repo()))

    def test_change_made_but_not_marked_done_is_adopted_on_rerun(self):
        saves, real = [], kit_install_env.Journal.save

        def crash(journal):
            saves.append(1)
            if len(saves) == 3:
                raise RuntimeError("killed")
            real(journal)

        with patch.object(kit_install_env.Journal, "save", crash), self.assertRaises(RuntimeError):
            self.inproc("install", "--yes", "--only=claude-hooks")
        self.assertEqual(len(self.hook_commands()), 1)
        self.assertEqual(self.inproc("install", "--yes", "--only=claude-hooks"), 0)
        self.assertEqual(len(self.hook_commands()), 1)
        self.assertEqual(len(json.loads(self.journal.read_text())["entries"]), 2)

    def test_uninstall_after_user_edit_reports_drift_and_keeps_edits(self):
        self.assertEqual(self.install("init,cli,claude-hooks").returncode, 0)
        names = link_names_in_repo()
        swapped = self.home / ".local/bin" / names[0]
        swapped.unlink()
        swapped.symlink_to("/bin/ls")
        init = self.config / "init.lua"
        init.write_text(init.read_text().replace("require(", "require( "))
        (self.config / "rex-agent-kit.lua").write_text("return { panel = { width = 0.4 } }\n")
        data = json.loads(self.settings.read_text())
        data["hooks"]["Stop"][0]["hooks"].append(USER_HOOK)
        self.settings.write_text(json.dumps(data))
        result = self.kit("uninstall", "--yes")
        self.assertEqual(result.returncode, 1)
        self.assertIn("require( ", init.read_text())
        self.assertEqual(os.readlink(swapped), "/bin/ls")
        self.assertTrue((self.config / "rex-agent-kit.lua").exists())
        self.assertEqual(sum((self.home / ".local/bin" / n).is_symlink() for n in names), 1)
        stop = json.loads(self.settings.read_text())["hooks"]["Stop"]
        self.assertEqual(stop, [{"hooks": [USER_HOOK]}])
        left = {Path(i["path"]).name for i in json.loads(self.kit("uninstall", "--plan").stdout) if i["status"] == "conflict"}
        self.assertEqual(left, {"init.lua", names[0]})
        init.write_text(init.read_text().replace("require( ", "require("))
        swapped.unlink()
        self.assertEqual(self.kit("uninstall", "--yes").returncode, 0)
        self.assertFalse(init.exists() or self.journal.exists())

    def test_keeper_checks_ownership_and_is_recoverable(self):
        self.assertEqual(self.install("workspace-keeper", extra={"FAKE_BOOTSTRAP_FAIL": "1"}).returncode, 1)
        self.assertTrue(self.plist.exists())
        self.assertEqual({e["kind"] for e in json.loads(self.journal.read_text())["entries"] if e["status"] == "done"}, {"file"})
        self.assertEqual(self.install("workspace-keeper").returncode, 0)
        self.assertEqual(self.statuses("workspace-keeper"), {("write-plist", self.plist.name): "already-done",
                                                             ("bootstrap", self.plist.name): "already-done"})
        self.assertEqual(self.kit("uninstall", "--yes").returncode, 0)
        order = [c.split()[1] for c in self.calls() if c.startswith("launchctl") and c.split()[1] in ("bootstrap", "bootout")]
        self.assertEqual(order, ["bootstrap", "bootstrap", "bootout"])
        self.assertFalse(self.plist.exists())

    def test_keeper_leaves_a_foreign_job_and_a_foreign_plist_alone(self):
        (self.fake / "state/loaded").write_text(f"path = /elsewhere.plist\nprogram = /elsewhere\n")
        self.assertEqual({i["status"] for i in self.plan("--only=workspace-keeper")}, {"conflict"})
        self.assertEqual(self.install("workspace-keeper").returncode, 1)
        (self.fake / "state/loaded").unlink()
        self.write(self.plist, "mine")
        self.assertEqual({i["status"] for i in self.plan("--only=workspace-keeper")}, {"conflict"})
        self.assertEqual([c for c in self.calls() if "bootout" in c or "bootstrap" in c], [])
        self.assertEqual(self.plist.read_text(), "mine")


class Safety(InstallCase):
    def answering(self, yes_for):
        question = lambda text: "y" if yes_for in text else "n"
        with patch("sys.stdin", SimpleNamespace(isatty=lambda: True)), patch("builtins.input", side_effect=question):
            return self.inproc("uninstall")

    def set_status(self, feature, status):
        data = json.loads(self.journal.read_text())
        for entry in data["entries"]:
            if entry["feature"] == feature:
                entry["status"] = status
        self.journal.write_text(json.dumps(data))

    def test_interactive_install_asks_each_agents_model_and_writes_only_the_answers(self):
        def question(text):
            if text.startswith("Install"):
                return "y" if " init?" in text else "n"
            return {"claude model": "", "claude effort": "", "codex effort": "low"}.get(
                text.split(" [")[0], "")
        answers = iter(['x"', ""])
        def once(text):
            return next(answers, "") if text.startswith("codex model") else question(text)
        with patch("sys.stdin", SimpleNamespace(isatty=lambda: True)), patch("builtins.input", side_effect=once), \
                patch("kit_env.agent_binary", side_effect=lambda kind, env=None: kind):
            self.assertEqual(self.inproc("install", "--only=init"), 0)
        options = (self.config / "rex-agent-kit.lua").read_text()
        self.assertIn('claude = { model = "opus", effort = "medium" },', options)
        self.assertIn('codex = { effort = "low" },', options)
        self.assertNotIn("gemini = { model", options.split("-- repo_roots")[0])

    def test_declined_uninstall_takes_no_lock_and_settles_nothing(self):
        self.assertEqual(self.install("init,cli").returncode, 0)
        self.set_status("cli", "pending")
        (self.journal.parent / "install.lock").unlink()
        before = self.snapshot()
        self.assertEqual(self.answering("nothing"), 0)
        self.assertEqual(self.snapshot(), before)

    def test_uninstall_settles_only_the_approved_features(self):
        self.assertEqual(self.install("init,cli").returncode, 0)
        self.set_status("cli", "pending")
        self.assertEqual(self.answering(" init?"), 0)
        left = json.loads(self.journal.read_text())["entries"]
        self.assertEqual({(e["feature"], e["status"]) for e in left}, {("cli", "pending")})

    def test_doctor_evaluates_init_lua_only_when_asked(self):
        self.assertEqual(self.install("init").returncode, 0)
        self.kit("doctor", "--json")
        self.assertEqual([c for c in self.calls() if "config check" in c], [])
        self.kit("doctor", "--json", "--check-config")
        self.assertEqual(len([c for c in self.calls() if "config check" in c]), 1)

    def test_hook_ownership_is_one_group_in_its_own_event(self):
        self.assertEqual(self.install("claude-hooks").returncode, 0)
        data = json.loads(self.settings.read_text())
        copy = dict(data["hooks"]["Stop"][0]["hooks"][0])
        data["hooks"]["Stop"].append({"matcher": "Bash", "hooks": [copy]})
        self.settings.write_text(json.dumps(data))
        self.assertEqual(self.kit("uninstall", "--yes").returncode, 1)
        left = json.loads(self.settings.read_text())["hooks"]
        self.assertEqual(left, {"Stop": data["hooks"]["Stop"]})
        data["hooks"] = {"SessionStart": [{"hooks": [copy]}]}
        self.settings.write_text(json.dumps(data))
        plan = json.loads(self.kit("uninstall", "--plan").stdout)
        self.assertEqual({i["detail"]: i["status"] for i in plan}, {"Stop": "already-done"})

    def test_replaced_files_that_are_symlinks_are_drift_and_survive_uninstall(self):
        self.assertEqual(self.install("init,workspace-keeper").returncode, 0)
        links = [self.plist, self.config / "rex-agent-kit.lua"]
        for link in links:
            copy = self.home / "dotfiles" / link.name
            self.write(copy, link.read_text())
            link.unlink()
            link.symlink_to(copy)
        self.assertEqual(self.kit("uninstall", "--yes").returncode, 1)
        for link in links:
            self.assertTrue(link.is_symlink() and link.resolve().exists(), link)

    def test_job_with_other_arguments_is_not_ours(self):
        self.assertEqual(self.install("workspace-keeper").returncode, 0)
        loaded = self.fake / "state/loaded"
        loaded.write_text(loaded.read_text().replace("watch", "watch --other"))
        self.assertEqual(self.kit("uninstall", "--yes").returncode, 1)
        self.assertEqual([c for c in self.calls() if "bootout" in c], [])

    def test_plist_refresh_leaves_a_job_without_a_record_alone(self):
        self.assertEqual(self.install("workspace-keeper").returncode, 0)
        data = json.loads(self.journal.read_text())
        data["entries"] = [e for e in data["entries"] if e["kind"] != "job"]
        self.journal.write_text(json.dumps(data))
        moved = self.fake / "alt/my-rex"
        self.write(moved, FAKE_REX)
        moved.chmod(0o755)
        self.assertEqual(self.install("workspace-keeper", extra={"REX_CLI": str(moved)}).returncode, 1)
        self.assertEqual([c for c in self.calls() if "bootout" in c], [])

    def test_uninstall_leaves_a_settings_snapshot_that_is_not_the_kits(self):
        self.assertEqual(self.install("init").returncode, 0)
        snapshot = self.home / ".local/state/rex-agent-kit/settings.json"
        mine = self.write(self.home / "dotfiles/settings.json", '{"version": 1, "settings": {}}')
        snapshot.symlink_to(mine)
        self.assertEqual(self.kit("uninstall", "--yes").returncode, 0)
        self.assertTrue(snapshot.is_symlink() and mine.exists())

    def test_invalidate_removes_only_a_kit_snapshot_under_the_publish_lock(self):
        with patch.dict(os.environ, self.env, clear=True):
            path = Path(kit_settings.settings_path())
            self.write(path, '{"mine": true}')
            self.assertFalse(kit_settings.invalidate())
            self.assertTrue(path.exists())
            kit_settings.publish({})
            locks = []
            with patch.object(kit_settings.fcntl, "flock", lambda handle, mode: locks.append(mode)):
                self.assertTrue(kit_settings.invalidate())
            self.assertEqual(locks, [kit_settings.fcntl.LOCK_EX])
            self.assertFalse(path.exists())

    def test_claude_settings_with_credentials_are_never_copied_or_rewritten(self):
        original = json.dumps({"env": {"ANTHROPIC_API_KEY": "sk-secret", "COLOR": "1"}}, indent=2) + "\n"
        self.write(self.settings, original)
        items = self.plan("--only=claude-hooks")
        self.assertEqual({i["status"] for i in items}, {"conflict"})
        self.assertTrue(all("shell environment or the Keychain" in i["next"] for i in items))
        self.assertEqual(self.install("claude-hooks").returncode, 1)
        self.write(self.settings, "{}")
        self.assertEqual(self.install("claude-hooks").returncode, 0)
        data = json.loads(self.settings.read_text())
        data["env"] = {"ANTHROPIC_API_KEY": "sk-secret"}
        self.settings.write_text(json.dumps(data))
        for backup in self.claude.glob("*.bak-rex-agent-kit-*"):
            backup.unlink()
        edited = self.settings.read_text()
        self.assertEqual(self.kit("uninstall", "--yes").returncode, 1)
        self.assertEqual(self.settings.read_text(), edited)
        self.assertEqual(list(self.claude.glob("*.bak-rex-agent-kit-*")), [])

    def test_credential_detection_matches_whole_words_and_is_rechecked_when_writing(self):
        names = ["ANTHROPIC_API_KEY", "MY_TOKEN", "ANTHROPIC_CUSTOM_HEADERS", "db_password", "ANTHROPIC_AUTH_TOKEN"]
        self.assertEqual(kit_install_env.secret_env_keys({"env": dict.fromkeys(names, "x")}), names)
        self.assertEqual(kit_install_env.secret_env_keys({"env": {"KEYBOARD_LAYOUT": "us", "MONKEY": "1", "AUTHOR": "me"}}), [])
        self.write(self.settings, json.dumps({"env": {"KEYBOARD_LAYOUT": "us"}}))
        self.assertEqual({i["status"] for i in self.plan("--only=claude-hooks")}, {"will-change"})
        with patch.dict(os.environ, self.env, clear=True):
            env = kit_install_env.Env()
        items = kit_install_features.plan_claude_hooks(env, kit_install_env.Journal(env))
        self.write(self.settings, json.dumps({"env": {"ANTHROPIC_CUSTOM_HEADERS": "Authorization: Bearer sk-x"}}))
        with self.assertRaisesRegex(kit_install_env.Fail, "credentials"):
            items[0].op()
        self.assertNotIn("hooks", json.loads(self.settings.read_text()))
        self.assertEqual(list(self.claude.glob("*.bak-rex-agent-kit-*")), [])

    def test_installing_claude_hooks_leaves_no_backup_copy_of_settings(self):
        self.write(self.settings, json.dumps({"env": {"KEYBOARD_LAYOUT": "us"}}))
        self.assertEqual(self.install("claude-hooks").returncode, 0)
        self.assertEqual(list(self.claude.glob("*.bak-rex-agent-kit-*")), [])
        self.assertEqual(self.kit("uninstall", "--yes").returncode, 0)
        self.assertEqual(json.loads(self.settings.read_text()), {"env": {"KEYBOARD_LAYOUT": "us"}})

    def test_journal_that_vanishes_after_the_exists_check_reads_as_empty(self):
        with patch.dict(os.environ, self.env, clear=True):
            env = kit_install_env.Env()
        with patch.object(Path, "exists", lambda self: True):
            self.assertEqual(kit_install_env.Journal(env).entries, [])

    def test_rerun_settles_pending_records_when_nothing_is_left_to_change(self):
        saves, real = [], kit_install_env.Journal.save

        def crash(journal):
            saves.append(1)
            if len(saves) == 5:
                raise RuntimeError("killed")
            real(journal)

        with patch.object(kit_install_env.Journal, "save", crash), self.assertRaises(RuntimeError):
            self.inproc("install", "--yes", "--only=claude-hooks")
        self.assertEqual([e["status"] for e in json.loads(self.journal.read_text())["entries"]], ["done", "pending"])
        self.assertEqual({i["status"] for i in self.plan("--only=claude-hooks")}, {"already-done"})
        self.assertEqual(self.install("claude-hooks").returncode, 0)
        self.assertEqual({e["status"] for e in json.loads(self.journal.read_text())["entries"]}, {"done"})


class InitLua(InstallCase):
    def test_crlf_init_installs_and_uninstalls_byte_for_byte(self):
        user = b"-- mine\r\nrex.bind('a', 'b')\r\n"
        self.config.mkdir(parents=True)
        (self.config / "init.lua").write_bytes(user)
        self.assertEqual(self.install("init").returncode, 0)
        self.assertEqual(self.kit("uninstall", "--yes").returncode, 0)
        self.assertEqual((self.config / "init.lua").read_bytes(), user)

    def test_the_block_goes_before_code_that_follows_a_long_comment(self):
        for user in ("--[[ notes ]] rex.bind('a', 'b')\n", "-- x\n--[[\nnotes\n]] rex.bind('a', 'b')\n"):
            self.write(self.config / "init.lua", user)
            self.assertEqual(self.install("init").returncode, 0)
            text = (self.config / "init.lua").read_text()
            self.assertLess(text.index("-- <<< rex-agent-kit <<<"), text.index("rex.bind"))
            self.assertEqual(self.kit("uninstall", "--yes").returncode, 0)
            self.assertEqual((self.config / "init.lua").read_text(), user)

    def test_a_commented_out_require_is_not_a_loader(self):
        for user in ('-- require("rex-agent-kit").setup()\nrex.bind()\n', '--[==[ require("rex-agent-kit") ]==]\n'):
            self.write(self.config / "init.lua", user)
            self.assertEqual(self.statuses("init")[("insert-block", "init.lua")], "will-change")

    def test_a_kit_folder_package_path_cannot_hold_is_a_conflict(self):
        moved = self.home / "a;b"
        shutil.copytree(REPO, moved, ignore=shutil.ignore_patterns(".git", "tests", "__pycache__"))
        result = subprocess.run([sys.executable, "-B", str(moved / "bin/rex-agent-kit"), "install", "--plan",
                                 "--only=init"], env=self.env, capture_output=True, text=True)
        block = next(i for i in json.loads(result.stdout) if i["action"] == "insert-block")
        self.assertEqual(block["status"], "conflict")
        self.assertIn("package.path", block["next"])


class Settings(InstallCase):
    def test_keeper_plist_pins_the_chosen_rex_and_python(self):
        moved = self.fake / "alt/my-rex"
        self.write(moved, FAKE_REX)
        moved.chmod(0o755)
        self.assertEqual(self.install("workspace-keeper", extra={"REX_CLI": str(moved)}).returncode, 0)
        job = plistlib.loads(self.plist.read_bytes())
        self.assertEqual(job["EnvironmentVariables"]["REX_CLI"], str(moved))
        self.assertEqual(job["ProgramArguments"], [sys.executable, str(REPO / "bin/rex-workspaces"), "watch"])

    def test_config_location_follows_the_documented_rules(self):
        work = self.home / "work"
        work.mkdir()

        def planned(**extra):
            out = self.kit("install", "--plan", "--only=init", extra=extra, cwd=work)
            return {Path(i["path"]) for i in json.loads(out.stdout)}

        self.assertEqual(planned(REX_CONFIG="init.lua"), {work / "init.lua", work / "rex-agent-kit.lua"})
        self.assertEqual(planned(REX_CONFIG="", XDG_CONFIG_HOME=""), {self.config / "init.lua", self.config / "rex-agent-kit.lua"})
        xdg = self.home / "xdg/rex"
        self.assertEqual(planned(XDG_CONFIG_HOME=str(self.home / "xdg")), {xdg / "init.lua", xdg / "rex-agent-kit.lua"})

    def test_an_empty_only_is_an_error_not_every_feature(self):
        result = self.kit("install", "--only=")
        self.assertEqual((result.returncode, result.stdout), (2, ""))
        self.assertIn("--only is empty", result.stderr)


class Hygiene(unittest.TestCase):
    def test_local_files_are_ignored_and_the_old_terminal_variable_is_gone(self):
        ignored = (REPO / ".gitignore").read_text().split()
        for entry in (".mcp.json", ".claude/", "local.lua", "local/"):
            self.assertIn(entry, ignored)
        self.assertNotIn("HC_" + "TERMINAL_ID", (REPO / "tests/test_regressions.py").read_text())


class Publish(InstallCase):
    def test_publish_runs_the_kit_action_through_rex(self):
        result = self.kit("publish")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(f"rex --autostart=false do kit_publish_settings", self.calls()[-1])

    def test_publish_fails_with_a_fix_when_the_action_is_not_loaded(self):
        result = self.kit("publish", extra={"FAKE_NO_ACTION": "1"})
        self.assertEqual(result.returncode, 1)
        self.assertIn("fix:", result.stderr)
        self.assertIn("rex config reload", result.stderr)


class Template(unittest.TestCase):
    def test_every_default_key_appears_in_the_options_template(self):
        defaults = json.loads((REPO / "defaults.json").read_text())
        template = (REPO / "templates/rex-agent-kit.lua").read_text()

        def names(node):
            for key, value in node.items():
                if not key.startswith("_"):
                    yield key
                    if isinstance(value, dict):
                        yield from names(value)

        missing = [key for key in names(defaults) if not re.search(rf'(\b{re.escape(key)}\b|\["{re.escape(key)}"\])\s*=', template)]
        self.assertEqual(missing, [])


class Doctor(InstallCase):
    def doctor(self, extra=None, args=()):
        result = self.kit("doctor", "--json", *args, extra=extra)
        return result, {c["check"]: c for c in json.loads(result.stdout)}

    def test_reports_loader_publish_state_and_a_fix_for_each_problem(self):
        self.assertEqual(self.install("init,cli").returncode, 0)
        result, checks = self.doctor()
        self.assertEqual(result.returncode, 0)
        self.assertEqual(checks["loader-block"]["status"], "ok")
        self.assertEqual(checks["config-check"]["status"], "info")
        _, checked = self.doctor(args=("--check-config",))
        self.assertEqual(checked["config-check"]["status"], "ok")
        self.assertEqual(checks["settings"]["status"], "warn")
        self.assertEqual(checks["settings"]["fix"], "`rex config reload`, then `rex-agent-kit publish`")
        self.assertEqual(set(checks) >= {"claude", "codex", "gemini", "copilot", "glow"}, True)
        self.assertEqual(checks["cli"]["status"], "warn")
        self.assertIn("rex config reload", checks["settings"]["fix"])
        self.assertEqual(checks["remote-control"]["status"], "info")
        _, checks = self.doctor({"FAKE_NO_ACTIONS": "1"})
        self.assertEqual(checks["remote-control"]["status"], "warn")
        self.assertFalse([line for line in self.calls() if " do " in line])

    def test_corrupt_settings_snapshot_reports_the_recovery_command(self):
        self.assertEqual(self.install("init").returncode, 0)
        self.write(self.home / ".local/state/rex-agent-kit/settings.json", "{broken")
        _, checks = self.doctor()
        self.assertEqual(checks["settings"]["status"], "problem")
        self.assertIn("kit_publish_settings", checks["settings"]["fix"])

    def test_unrelated_homebrew_rex_is_a_problem(self):
        result, checks = self.doctor({"FAKE_NOT_REX": "1"})
        self.assertEqual(result.returncode, 1)
        self.assertIn("Homebrew", checks["rex"]["detail"])
        self.assertTrue(checks["rex"]["fix"])


def link_names_in_repo():
    return sorted(p.name for p in (REPO / "bin").glob("rex-*") if p.is_file())


if __name__ == "__main__":
    unittest.main()


class MarkdownViewer(InstallCase):
    PREVIOUS = "com.example.editor"

    def setUp(self):
        super().setUp()
        for name, body in (("swiftc", FAKE_SWIFTC), ("codesign", FAKE_CODESIGN), ("lsregister", FAKE_LSREGISTER)):
            (self.fake / "bin" / name).write_text(body)
            (self.fake / "bin" / name).chmod(0o755)
        self.env.update({"REX_AGENT_KIT_LSREGISTER": str(self.fake / "bin/lsregister"), "FAKE_GONE": "",
                         "REX_AGENT_KIT_APP_DIRS": str(self.home / "Applications")})
        self.app = self.home / "Applications/Rex Markdown.app"
        self.handler = self.fake / "state/handler"
        self.handler.write_text(self.PREVIOUS + "\n")

    def default(self):
        return self.handler.read_text().strip()

    def app_info(self):
        return plistlib.loads((self.app / "Contents/Info.plist").read_bytes())

    def test_plan_changes_nothing_and_names_both_steps(self):
        before = self.snapshot()
        self.assertEqual(self.statuses("markdown-viewer"),
                         {("install-app", "Rex Markdown.app"): "will-change", ("set-default", "Rex Markdown.app"): "will-change"})
        self.assertEqual((self.snapshot(), self.default()), (before, self.PREVIOUS))

    def test_install_builds_the_app_and_switches_the_default_and_uninstall_restores_it(self):
        result = self.install("markdown-viewer")
        self.assertEqual(result.returncode, 0, result.stderr)
        info = self.app_info()
        self.assertEqual(info["CFBundleIdentifier"], "dev.rex-agent-kit.markdown")
        self.assertEqual(info["RexAgentKitFallbackBundleID"], self.PREVIOUS)
        self.assertEqual(info["RexAgentKitOpener"], str(REPO / "markdown-viewer/rex-md-open"))
        self.assertEqual(info["RexAgentKitRexCLI"], str(self.fake / "bin/rex"))
        self.assertEqual(self.default(), "dev.rex-agent-kit.markdown")
        self.assertIn(f"lsregister -f {self.app}", self.calls())
        self.assertEqual({i["status"] for i in self.plan("--only=markdown-viewer")}, {"already-done"})
        journal = self.journal.read_text()
        again = self.install("markdown-viewer")
        self.assertEqual((again.returncode, self.journal.read_text()), (0, journal))
        self.assertEqual(self.calls().count("set-default dev.rex-agent-kit.markdown"), 1)

        undone = self.kit("uninstall", "--yes")
        self.assertEqual(undone.returncode, 0, undone.stderr)
        self.assertEqual(self.default(), self.PREVIOUS)
        self.assertIn(f"lsregister -u {self.app}", self.calls())
        self.assertFalse(self.app.exists() or self.app.parent.exists())
        self.assertFalse(self.journal.exists())

    def test_no_previous_default_means_no_fallback_and_nothing_to_restore(self):
        self.handler.write_text("")
        self.assertEqual(self.install("markdown-viewer").returncode, 0)
        self.assertNotIn("RexAgentKitFallbackBundleID", self.app_info())
        self.assertEqual(self.kit("uninstall", "--yes").returncode, 0)
        self.assertEqual([c for c in self.calls() if c == f"set-default "], [])
        self.assertFalse(self.app.exists())

    def test_uninstall_still_removes_the_app_when_the_previous_default_is_gone(self):
        self.assertEqual(self.install("markdown-viewer").returncode, 0)
        self.assertEqual(self.kit("uninstall", "--yes", extra={"FAKE_GONE": self.PREVIOUS}).returncode, 0)
        self.assertFalse(self.app.exists())
        self.assertFalse(self.journal.exists())

    def test_a_default_changed_since_install_is_left_alone_but_the_app_is_still_cleaned_up(self):
        self.assertEqual(self.install("markdown-viewer").returncode, 0)
        self.handler.write_text("com.example.other\n")
        statuses = {(i["action"]): i["status"] for i in json.loads(self.kit("uninstall", "--plan").stdout)}
        self.assertEqual(statuses, {"remove-handler": "will-change", "remove-tree": "will-change"})
        self.assertEqual(self.kit("uninstall", "--yes").returncode, 0)
        self.assertEqual(self.default(), "com.example.other")
        self.assertIn(f"lsregister -u {self.app}", self.calls())
        self.assertFalse(self.app.exists())
        self.assertFalse(self.journal.exists())

    def test_uninstall_unregisters_the_app_when_the_previous_default_was_already_restored(self):
        self.assertEqual(self.install("markdown-viewer").returncode, 0)
        self.handler.write_text(self.PREVIOUS + "\n")
        self.assertEqual(self.kit("uninstall", "--yes").returncode, 0)
        self.assertIn(f"lsregister -u {self.app}", self.calls())
        self.assertFalse(self.journal.exists())

    def test_uninstall_without_the_cached_helper_rebuilds_it_instead_of_guessing(self):
        self.assertEqual(self.install("markdown-viewer").returncode, 0)
        shutil.rmtree(self.home / "Library/Caches/rex-agent-kit")
        self.assertEqual(self.kit("uninstall", "--yes").returncode, 0)
        self.assertEqual(self.default(), self.PREVIOUS)
        self.assertFalse(self.journal.exists())

    def test_a_plan_never_runs_the_installed_app(self):
        self.assertEqual(self.install("markdown-viewer").returncode, 0)
        marker = self.fake / "ran"
        binary = self.app / "Contents/MacOS/rex-markdown"
        binary.write_text(f"#!/bin/sh\ntouch {marker}\necho dev.rex-agent-kit.markdown\n")
        binary.chmod(0o755)
        statuses = {i["action"]: i["status"] for i in self.plan("--only=markdown-viewer")}
        self.assertEqual(statuses["install-app"], "conflict")
        self.assertEqual({i["action"]: i["status"] for i in json.loads(self.kit("uninstall", "--plan").stdout)}["remove-tree"],
                         "conflict")
        self.assertFalse(marker.exists())
        self.assertEqual(self.install("markdown-viewer").returncode, 1)
        self.assertFalse(marker.exists())

    def test_a_deleted_app_is_planned_for_reinstall_and_keeps_its_fallback(self):
        self.assertEqual(self.install("markdown-viewer").returncode, 0)
        shutil.rmtree(self.app)
        self.assertEqual(self.statuses("markdown-viewer")[("install-app", "Rex Markdown.app")], "will-change")
        self.assertEqual(self.install("markdown-viewer").returncode, 0)
        self.assertEqual(self.app_info()["RexAgentKitFallbackBundleID"], self.PREVIOUS)

    def test_rerunning_install_keeps_a_default_the_user_chose_and_the_restore_record(self):
        self.assertEqual(self.install("markdown-viewer").returncode, 0)
        self.handler.write_text("com.example.other\n")
        statuses = {i["action"]: i["status"] for i in self.plan("--only=markdown-viewer")}
        self.assertEqual(statuses["set-default"], "satisfied-by-user")
        journal = self.journal.read_text()
        self.assertEqual(self.install("markdown-viewer").returncode, 0)
        self.assertEqual((self.default(), self.journal.read_text()), ("com.example.other", journal))
        self.assertEqual(self.app_info()["RexAgentKitFallbackBundleID"], self.PREVIOUS)
        self.assertEqual(self.calls().count("set-default dev.rex-agent-kit.markdown"), 1)

    def test_the_app_declares_the_markdown_type_it_opens(self):
        self.assertEqual(self.install("markdown-viewer").returncode, 0)
        declared = [t["UTTypeIdentifier"] for t in self.app_info()["UTImportedTypeDeclarations"]]
        self.assertEqual(declared, ["net.daringfireball.markdown"])

    def test_a_foreign_app_or_a_missing_rex_is_a_conflict(self):
        self.write(self.app / "Contents/Info.plist", "mine")
        self.assertEqual(self.statuses("markdown-viewer"), {("install-app", "Rex Markdown.app"): "conflict"})
        self.assertEqual(self.install("markdown-viewer").returncode, 1)
        self.assertEqual(self.default(), self.PREVIOUS)
        shutil.rmtree(self.app)
        statuses = self.kit("install", "--plan", "--only=markdown-viewer", extra={"FAKE_NOT_REX": "1"})
        self.assertEqual({i["status"] for i in json.loads(statuses.stdout)}, {"conflict"})

    def test_a_failed_default_switch_is_reported_and_a_rerun_finishes_it(self):
        result = self.install("markdown-viewer", extra={"FAKE_SET_DEFAULT_FAIL": "1"})
        self.assertEqual(result.returncode, 1)
        self.assertIn("could not make Rex Markdown the default", result.stderr)
        self.assertIn("rerun", result.stderr)
        self.assertEqual(self.default(), self.PREVIOUS)
        resumed = self.install("markdown-viewer")
        self.assertEqual(resumed.returncode, 0, resumed.stderr)
        self.assertEqual(self.default(), "dev.rex-agent-kit.markdown")
        self.assertEqual({i["status"] for i in self.plan("--only=markdown-viewer")}, {"already-done"})
        self.assertEqual(self.kit("uninstall", "--yes").returncode, 0)
        self.assertEqual(self.default(), self.PREVIOUS)

    def test_a_failed_registration_is_retried_not_skipped(self):
        failed = self.install("markdown-viewer", extra={"FAKE_LSREGISTER_FAIL": "1"})
        self.assertEqual(failed.returncode, 1)
        self.assertIn("lsregister could not register", failed.stderr)
        self.assertFalse(self.app.exists())
        resumed = self.install("markdown-viewer")
        self.assertEqual(resumed.returncode, 0, resumed.stderr)
        self.assertEqual(self.calls().count(f"lsregister -f {self.app}"), 2)
        self.assertEqual(self.default(), "dev.rex-agent-kit.markdown")

    def test_doctor_reports_the_feature_and_whether_qlmarkdown_is_there(self):
        def doctor():
            return {r["check"]: r for r in json.loads(self.kit("doctor", "--json").stdout)}
        self.assertEqual(doctor()["markdown-viewer"]["status"], "info")
        self.assertNotIn("qlmarkdown", doctor())
        self.assertEqual(self.install("markdown-viewer").returncode, 0)
        report = doctor()
        self.assertEqual((report["markdown-viewer"]["status"], report["qlmarkdown"]["status"]), ("ok", "warn"))
        self.assertIn("brew install --cask qlmarkdown", report["qlmarkdown"]["fix"])
        self.write(self.home / "Applications/QLMarkdown.app/Contents/Resources/qlmarkdown_cli", "")
        (self.home / "Applications/QLMarkdown.app/Contents/Resources/qlmarkdown_cli").chmod(0o755)
        self.assertEqual(doctor()["qlmarkdown"]["status"], "ok")
        (self.home / "Applications/QLMarkdown.app/Contents/Resources/qlmarkdown_cli").chmod(0o644)
        self.assertEqual(doctor()["qlmarkdown"]["status"], "warn")
        self.handler.write_text("com.example.other\n")
        self.assertEqual(doctor()["markdown-viewer"]["status"], "warn")


FAKE_OPENER_REX = """#!/bin/sh
case "$1 $2 $3" in
  "api call target.resolve") echo '{"results":[{"status":"resolved","target":{"block_id":"b1"}}]}';;
  "api call session.view") echo '{"windows":[{"layers":[{"kind":"tiled","blocks":[{"block_id":"b1"}],"layout":{"block_id":"b1","rect":[0,0,1,1]}}]}]}';;
  split*) mkdir -p "$FAKE_STATE/splits"; n=$(ls "$FAKE_STATE/splits" | wc -l)
          printf '%s\\0' "$@" > "$FAKE_STATE/splits/$n"; echo '{"block_ids":["b'$n'"]}';;
esac
"""


class MarkdownOpener(InstallCase):
    def setUp(self):
        super().setUp()
        self.env["REX_AGENT_KIT_APP_DIRS"] = str(self.home / "Applications")
        (self.fake / "bin/rex").write_text(FAKE_OPENER_REX)
        self.write(self.home / ".local/bin/osascript", "#!/bin/sh\necho rex://session:s1\n").chmod(0o755)
        self.opener = REPO / "markdown-viewer/rex-md-open"

    def open_files(self, *files):
        result = subprocess.run([str(self.opener), *map(str, files)], env=self.env, capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        folder = self.fake / "state/splits"
        return [p.read_bytes().decode().split("\0")[:-1] for p in sorted(folder.iterdir(), key=lambda p: int(p.name))]

    def with_qlmarkdown(self):
        cli = self.write(self.home / "Applications/QLMarkdown.app/Contents/Resources/qlmarkdown_cli", "")
        cli.chmod(0o755)

    def test_each_file_gets_its_own_pane_with_its_exact_path_and_directory(self):
        self.with_qlmarkdown()
        odd = self.home / "dir with\nnewline" / "a b é.md"
        plain = self.home / "notes" / "two.md"
        first, second = self.open_files(odd, plain)
        self.assertEqual(first[:5], ["split", "-b", "b1", "-c", str(odd.parent)])
        self.assertEqual(second[:5], ["split", "-b", "b1", "-c", str(plain.parent)])
        self.assertEqual((first[-1], second[-1]), (str(odd), str(plain)))
        self.assertEqual(first[-3], os.path.normpath(REPO / "markdown-viewer/rex-mdview"))

    def test_without_a_runnable_qlmarkdown_the_pane_shows_the_file_with_rex_md(self):
        for state in ("missing", "not executable"):
            with self.subTest(state):
                shutil.rmtree(self.fake / "state/splits", ignore_errors=True)
                if state != "missing":
                    self.with_qlmarkdown()
                    (self.home / "Applications/QLMarkdown.app/Contents/Resources/qlmarkdown_cli").chmod(0o644)
                (split,) = self.open_files(self.home / "x.md")
                self.assertEqual(os.path.normpath(split[-3]), str(REPO / "bin/rex-md"))

    def test_a_viewer_that_cannot_start_falls_back_to_rex_md_in_the_same_pane(self):
        self.with_qlmarkdown()
        (split,) = self.open_files(self.home / "x.md")
        viewer, fallback = self.write(self.fake / "viewer", "#!/bin/sh\nexit 1\n"), self.fake / "fallback"
        self.write(fallback, '#!/bin/sh\necho "fallback got $1"\n')
        for path in (viewer, fallback):
            path.chmod(0o755)
        script, args = split[split.index("-c", split.index("-c") + 1) + 1], split[-4:]
        self.assertEqual(args[0], "sh")
        shown = subprocess.run(["/bin/sh", "-c", script, "sh", str(viewer), str(fallback), "a b.md"], capture_output=True, text=True)
        self.assertEqual(shown.stdout, "fallback got a b.md\n")
        ran = self.write(self.fake / "viewer-ok", "#!/bin/sh\necho viewer ok\n")
        ran.chmod(0o755)
        shown = subprocess.run(["/bin/sh", "-c", script, "sh", str(ran), str(fallback), "a b.md"], capture_output=True, text=True)
        self.assertEqual(shown.stdout, "viewer ok\n")
