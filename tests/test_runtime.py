import isolated  # noqa: F401  (first: temporary HOME and state folder)
import importlib.machinery
import importlib.util
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

REPO = Path(__file__).resolve().parents[1]
BLOCK = "block:12345678-1234-1234-1234-123456abcdef"
CHILD = "block:87654321-4321-4321-4321-fedcba654321"
sys.path.insert(0, str(REPO / "lib"))
import kit_settings

FAKE_REX = """#!/usr/bin/env python3
import json, os, sys
args = sys.argv[1:]
with open(os.environ["FAKE_REX_LOG"], "a") as log:
    log.write(json.dumps(args) + "\\n")
if args[:2] == ["--autostart=false", "block"] and args[2] == "inspect":
    print(json.dumps({"session_id": "session:S", "block": {"block_id": os.environ["REX_BLOCK"], "label": "parent",
                                                           "window_id": "window:1"}}))
elif "session.new_block" in args:
    print(json.dumps({"block_id": os.environ["FAKE_CHILD"]}))
elif args[1:3] == ["block", "ls"]:
    print(json.dumps({"blocks": []}))
elif args[1:3] == ["window", "ls"]:
    print(json.dumps({"windows": []}))
elif args[1:3] == ["window", "inspect"]:
    print(json.dumps({"label": "parent tab"}))
else:
    print("{}")
"""
FAKE_AGENT = '#!/bin/sh\nprintf "%s\\n" "$0" "$@"\n'


def load(command):
    loader = importlib.machinery.SourceFileLoader(command, str(REPO / "bin" / command))
    spec = importlib.util.spec_from_loader(command, loader)
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    return module


class Kit(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix="rex-agent-kit-runtime-"))
        # ignore_errors: a detached rex-wait --track from rex-spawn may still be writing under the folder
        self.addCleanup(shutil.rmtree, self.root, ignore_errors=True)
        self.bin = self.root / "bin"
        self.bin.mkdir()
        self.state = self.root / "state/rex-agent-kit"
        self.env = {"HOME": str(self.root), "XDG_STATE_HOME": str(self.root / "state"), "PATH": f"{self.bin}:/usr/bin:/bin",
                    "REX_BLOCK": BLOCK, "REX_AGENT_KIT_AGENT_DIRS": str(self.root / ".local/bin"), "FAKE_CHILD": CHILD, "FAKE_REX_LOG": str(self.root / "rex.log")}
        self.executable("fake-rex", FAKE_REX)
        self.env["REX_CLI"] = str(self.bin / "fake-rex")

    def executable(self, name, text):
        path = self.bin / name
        path.write_text(text)
        path.chmod(0o755)

    def run_tool(self, tool, *args, **extra):
        env = {**self.env, **extra.pop("env", {})}
        return subprocess.run([sys.executable, REPO / "bin" / tool, *args], env=env, capture_output=True, text=True,
                              cwd=self.root, **extra)

    def calls(self):
        log = self.root / "rex.log"
        return [json.loads(line) for line in log.read_text().splitlines()] if log.exists() else []


class Spawn(Kit):
    def test_missing_agent_fails_before_any_block_exists(self):
        result = self.run_tool("rex-spawn", "fixer", "claude", "go")
        self.assertEqual(result.returncode, 1)
        self.assertIn("claude", result.stderr)
        self.assertEqual(self.calls(), [])
        self.assertFalse((self.state / "children.json").exists())

    def test_spawn_records_the_child_with_no_workspace_keeper_running(self):
        self.executable("claude", FAKE_AGENT)
        result = self.run_tool("rex-spawn", "fixer", "claude", "--model", "haiku", "go")
        self.assertEqual((result.returncode, result.stdout.strip()), (0, CHILD), result.stderr)
        created = next(c for c in self.calls() if "session.new_block" in c)
        command = json.loads(created[-1])["options"]["command"]
        self.assertEqual(command[:4], [sys.executable, str(REPO / "bin/rex-agent"), "claude", "--launch-file"])
        record = json.loads((self.state / "children.json").read_text())[BLOCK]["children"][0]
        self.assertEqual((record["block"], record["kind"], record["model"], record["effort"]), (CHILD, "claude", "haiku", None))
        self.assertNotIn("--approve", result.stderr)

    def test_spawn_keeps_launch_flags_and_the_prompt_off_the_command_line_and_the_records(self):
        self.executable("claude", FAKE_AGENT)
        settings = json.dumps({"env": {"ANTHROPIC_API_KEY": "sk-secret"}})
        result = self.run_tool("rex-spawn", "fixer", "claude", "--settings", settings, "--model", "haiku",
                               "--effort", "low", "the task")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn("sk-secret", (self.root / "rex.log").read_text())
        self.assertNotIn("the task", (self.root / "rex.log").read_text())
        records = (self.state / "children.json").read_text()
        self.assertNotIn("sk-secret", records)
        record = json.loads(records)[BLOCK]["children"][0]
        self.assertEqual((record["model"], record["effort"], "args" in record), ("haiku", "low", False))
        command = json.loads(next(c for c in self.calls() if "session.new_block" in c)[-1])["options"]["command"]
        launch = Path(command[-1])
        self.assertEqual(launch.stat().st_mode & 0o777, 0o600)
        self.assertEqual(json.loads(launch.read_text()),
                         ["--settings", settings, "--model", "haiku", "--effort", "low", "the task"])
        started = self.run_tool("rex-agent", *command[2:])  # what the new terminal runs: the agent gets every flag
        self.assertEqual(started.returncode, 0, started.stderr)
        self.assertEqual(started.stdout.splitlines()[-7:],
                         ["--settings", settings, "--model", "haiku", "--effort", "low", "the task"])
        self.assertFalse(launch.exists())

    def test_a_failed_spawn_leaves_no_launch_file_behind(self):
        self.executable("claude", FAKE_AGENT)
        self.executable("fake-rex", FAKE_REX.replace('elif "session.new_block" in args:', 'elif "session.new_block" in args:\n    sys.exit(1)'))
        result = self.run_tool("rex-spawn", "fixer", "claude", "go")
        self.assertEqual(result.returncode, 1)
        self.assertEqual(list((self.state / "launch-args").glob("*")), [])

    def test_listing_children_needs_no_keeper(self):
        (self.state).mkdir(parents=True)
        (self.state / "children.json").write_text(json.dumps(
            {BLOCK: {"session": "session:S", "children": [{"block": CHILD, "label": "fixer", "kind": "claude"}]}}))
        result = self.run_tool("rex-children", "--json", "--all", BLOCK)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout)[0]["label"], "fixer")


class Hide(Kit):
    def test_hiding_a_shown_child_detaches_it_with_no_keeper_running(self):
        self.state.mkdir(parents=True)
        (self.state / "children.json").write_text(json.dumps(
            {BLOCK: {"session": "session:S", "children": [{"block": CHILD, "label": "fixer", "name": "fixer", "tab": "window:1"}]}}))
        result = self.run_tool("rex-child", "hide", CHILD)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(any("session.detach_block" in call for call in self.calls()))
        self.assertIsNone(json.loads((self.state / "children.json").read_text())[BLOCK]["children"][0]["tab"])


class Panel(Kit):
    def test_agent_icons_fall_back_to_text_glyphs_without_rex_app(self):
        panel = load("rex-panel")
        with patch.object(panel.kit_env, "icon_bundle", return_value=None), \
                patch.object(panel, "ICONS", str(self.root / "icons")):
            self.assertEqual(panel.icon_files(), {})
        self.assertEqual(set(panel.SYMBOLS), {"claude", "codex", "gemini", "copilot"})


class Launcher(Kit):
    def launch(self, kind, *args, **env):
        self.executable({"gemini": "agy"}.get(kind, kind), FAKE_AGENT)
        result = self.run_tool("rex-agent", kind, *args, env=env)
        self.assertEqual(result.returncode, 0, result.stderr)
        return result.stdout.splitlines()[1:]

    def configure(self, agents):
        with patch.dict(os.environ, {"XDG_STATE_HOME": str(self.root / "state")}):
            kit_settings.publish({"agents": agents})

    def test_new_launch_gets_the_configured_model_effort_and_a_recorded_session(self):
        self.configure({"claude": {"model": "opus", "effort": "high"}})
        args = self.launch("claude", "hello")
        self.assertEqual((args[0], args[2:6], args[-1]), ("--session-id", ["--model", "opus", "--effort", "high"], "hello"))
        row = json.loads((self.state / "launches.jsonl").read_text())
        self.assertEqual((row["terminal"], row["kind"], row["session"]), (BLOCK, "claude", args[1]))

    def test_explicit_flags_and_resumes_get_no_injected_defaults(self):
        self.assertEqual(self.launch("claude", "--model", "haiku", "--effort", "low")[2:], ["--model", "haiku", "--effort", "low"])
        sid = "11111111-2222-3333-4444-555555555555"
        self.assertEqual(self.launch("claude", "--resume", sid), ["--resume", sid])
        self.assertEqual(self.launch("codex", "resume", sid), ["resume", "--no-daemon", sid])

    def test_unconfigured_agents_get_no_model_or_effort_flags(self):
        self.assertEqual(self.launch("claude", "hello")[2:], ["hello"])
        self.assertEqual(self.launch("codex", "fix it"), ["--no-daemon", "fix it"])

    def test_the_env_file_fills_only_unset_variables_in_every_agent(self):
        env_file = self.root / "tokens.sh"
        env_file.write_text('export FROM_FILE="file token"\nexport ALREADY=file\n')
        with patch.dict(os.environ, {"XDG_STATE_HOME": str(self.root / "state")}):
            kit_settings.publish({"credentials": {"env_file": str(env_file)}})
        self.executable("codex", '#!/bin/sh\nprintf "%s\\n" "$0" "$FROM_FILE" "$ALREADY"\n')
        result = self.run_tool("rex-agent", "codex", env={"ALREADY": "from-env"})
        self.assertEqual(result.stdout.splitlines()[1:], ["file token", "from-env"])
        env_file.unlink()
        missing = self.run_tool("rex-agent", "codex")
        self.assertNotEqual(missing.returncode, 0)
        self.assertIn("credentials.env_file", missing.stderr)

    def test_codex_adds_model_effort_and_no_daemon(self):
        self.configure({"codex": {"model": "gpt-6.2-sol", "effort": "high"}})
        self.assertEqual(self.launch("codex", "fix it"), ["-m", "gpt-6.2-sol", "-c", "model_reasoning_effort=high",
                                                          "--no-daemon", "fix it"])

    def test_published_settings_change_the_defaults_and_empty_means_the_agents_own(self):
        with patch.dict(os.environ, {"XDG_STATE_HOME": str(self.root / "state")}):
            kit_settings.publish({"agents": {"codex": {"model": "", "effort": "low"}}})
        self.assertEqual(self.launch("codex", "x"), ["-c", "model_reasoning_effort=low", "--no-daemon", "x"])

    def test_gemini_keeps_the_users_permissions_and_signs_in_with_the_key_only_when_set(self):
        plain = self.launch("gemini", "do it")
        settings = json.loads(plain[plain.index("--settings") + 1])
        self.assertEqual(list(settings), ["statusLine"])
        self.assertEqual(plain[-2:], ["-i", "do it"])
        keyed = self.launch("gemini", GEMINI_API_KEY="k")
        self.assertEqual(json.loads(keyed[keyed.index("--settings") + 1])["modelProvider"], "gemini")

    def test_environment_credentials_are_left_alone_and_never_read_from_the_keychain(self):
        with patch.dict(os.environ, {"XDG_STATE_HOME": str(self.root / "state")}):
            kit_settings.publish({"credentials": {"keychain": {"claude": "item"}}})
        self.executable("claude", '#!/bin/sh\nprintf "%s\\n" "$0" "$ANTHROPIC_API_KEY"\n')
        result = self.run_tool("rex-agent", "claude", env={"ANTHROPIC_API_KEY": "from-env"})
        self.assertEqual(result.stdout.splitlines()[1], "from-env")

    def test_extra_environment_credentials_load_from_the_keychain_only_when_unset(self):
        module = load("rex-agent")
        found = subprocess.CompletedProcess([], 0, "token\n", "")
        with patch.object(module.subprocess, "run", return_value=found) as security:
            with patch.dict(os.environ, {"MCP_TOKEN": "from-env"}):
                module.load_keychain_variable(("MCP_TOKEN",), "mcp-item")
                self.assertEqual(os.environ["MCP_TOKEN"], "from-env")
            security.assert_not_called()
            with patch.dict(os.environ, {"MCP_TOKEN": ""}):
                module.load_keychain_variable(("MCP_TOKEN",), "mcp-item")
                self.assertEqual(os.environ["MCP_TOKEN"], "token")
        self.assertEqual(security.call_args[0][0][-3:], ["-s", "mcp-item", "-w"])

    def test_configured_extra_variables_reach_every_agent(self):
        with patch.dict(os.environ, {"XDG_STATE_HOME": str(self.root / "state")}):
            kit_settings.publish({"credentials": {"env": {"MCP_TOKEN": "mcp-item"}}})
        self.executable("codex", '#!/bin/sh\nprintf "%s\\n" "$0" "$MCP_TOKEN"\n')
        result = self.run_tool("rex-agent", "codex", env={"MCP_TOKEN": "from-env"})
        self.assertEqual(result.stdout.splitlines()[1], "from-env")

    def test_gemini_and_copilot_print_prompts_stay_non_interactive(self):
        self.assertEqual(self.launch("gemini", "-p", "hello")[-2:], ["-p", "hello"])
        copilot = self.launch("copilot", "-p", "hello")
        self.assertEqual(copilot[-2:], ["-p", "hello"])
        self.assertNotIn("-i", copilot)
        self.assertEqual(self.launch("copilot", "do it")[-2:], ["-i", "do it"])

    def test_copilots_effort_alias_is_an_explicit_choice_not_a_prompt(self):
        args = self.launch("copilot", "--effort", "low", "do it")
        self.assertNotIn("--reasoning-effort", args)
        self.assertEqual(args[-4:], ["--effort", "low", "-i", "do it"])

    def test_codex_words_after_the_end_of_options_marker_are_a_literal_prompt(self):
        self.configure({"codex": {"model": "gpt-6.2-sol", "effort": "high"}})
        self.assertEqual(self.launch("codex", "--", "resume"),
                         ["-m", "gpt-6.2-sol", "-c", "model_reasoning_effort=high", "--no-daemon", "--", "resume"])

    def test_a_codex_resume_after_a_global_option_gets_no_fresh_defaults(self):
        self.configure({"codex": {"model": "gpt-6.2-sol", "effort": "high"}})
        sid = "11111111-2222-3333-4444-555555555555"
        self.assertEqual(self.launch("codex", "-C", "/tmp", "resume", "--last"),
                         ["-C", "/tmp", "resume", "--no-daemon", "--last"])
        self.assertEqual(self.launch("codex", "-m", "x", "-C", "/tmp", "resume", sid),
                         ["-m", "x", "-C", "/tmp", "resume", "--no-daemon", sid])
        self.assertIn("model_reasoning_effort=high", self.launch("codex", "-m", "resume"))  # a model name, not the subcommand

    def test_copilot_uses_any_native_token_before_the_keychain_and_names_keychain_access_on_failure(self):
        module = load("rex-agent")
        with patch.object(module.subprocess, "run") as security:
            for variable in ("COPILOT_GITHUB_TOKEN", "GH_TOKEN", "GITHUB_TOKEN"):
                with patch.dict(os.environ, {variable: "t"}):
                    module.load_keychain_credential("copilot", "item")
            security.assert_not_called()
        failed = subprocess.CompletedProcess([], 44, "", "")
        with patch.object(module.subprocess, "run", return_value=failed), \
                patch.dict(os.environ, {"COPILOT_GITHUB_TOKEN": "", "GH_TOKEN": "", "GITHUB_TOKEN": ""}):
            with self.assertRaises(SystemExit) as raised:
                module.load_keychain_credential("copilot", "item")
        self.assertIn("Keychain Access", str(raised.exception))
        self.assertNotIn("add-generic-password", str(raised.exception))
        found = subprocess.CompletedProcess([], 0, "token\n", "")
        with patch.object(module.subprocess, "run", return_value=found), \
                patch.dict(os.environ, {"COPILOT_GITHUB_TOKEN": "", "GH_TOKEN": "", "GITHUB_TOKEN": ""}):
            module.load_keychain_credential("copilot", "item")
            self.assertEqual(os.environ["COPILOT_GITHUB_TOKEN"], "token")

    def test_which_reports_a_missing_agent(self):
        self.assertEqual(self.run_tool("rex-agent", "--which", "copilot").returncode, 1)
        self.executable("copilot", FAKE_AGENT)
        self.assertEqual(self.run_tool("rex-agent", "--which", "copilot").stdout.strip(), str(self.bin / "copilot"))


class Workspaces(Kit):
    def setUp(self):
        super().setUp()
        self.module = load("rex-workspaces")
        self.registry = self.root / "workspaces.json"
        isolated.enter(self, patch.object(self.module, "WORKSPACES", str(self.registry)))
        isolated.enter(self, patch.dict(os.environ, {"XDG_STATE_HOME": str(self.root / "state")}))
        self.folder = self.root / "repo"
        self.folder.mkdir()

    def test_settings_workspaces_seed_an_empty_registry_once(self):
        kit_settings.publish({"workspaces": [str(self.folder), str(self.root / "missing")]})
        self.module.seed()
        self.assertEqual([w["folder"] for w in self.module.read()], [os.path.realpath(self.folder)])
        self.module.save([])  # the person removed it
        self.module.seed()
        self.assertEqual(self.module.read(), [])

    def test_adding_a_workspace_first_consumes_the_configured_seeds(self):
        other = self.root / "other"
        other.mkdir()
        kit_settings.publish({"workspaces": [str(self.folder)]})
        with patch.object(self.module, "sessions", return_value=[]), \
                patch.object(self.module, "create_session", return_value="session:N"), \
                patch("builtins.print"):
            self.module.add(str(other), None, False)
        self.assertEqual({w["folder"] for w in self.module.read()},
                         {os.path.realpath(self.folder), os.path.realpath(other)})
        self.module.save([])  # an initialized, emptied registry stays empty
        self.module.seed()
        self.assertEqual(self.module.read(), [])

    def keeper(self, settings):
        """What watch() starts while the keeper feature is set as `settings`, with its idle sleeps counted."""
        kit_settings.publish({"features": settings})
        sleeps = []

        def sleep(seconds):
            sleeps.append(seconds)
            if len(sleeps) >= 3:
                raise KeyboardInterrupt

        with patch.object(self.module.time, "sleep", side_effect=sleep), \
                patch.object(self.module, "rex_command", side_effect=OSError("no server")) as connect, \
                patch.object(self.module, "ensure") as ensure, \
                self.assertRaises(KeyboardInterrupt):
            self.module.watch()
        return connect.call_count, ensure.call_count

    def test_the_keeper_idles_without_connecting_while_its_feature_is_off(self):
        self.assertEqual(self.keeper({"workspace_keeper": False}), (0, 0))

    def test_the_keeper_runs_while_its_feature_is_on(self):
        self.assertGreater(self.keeper({"workspace_keeper": True})[0], 0)

    def test_the_keeper_stops_recreating_workspaces_when_the_feature_is_turned_off_while_it_runs(self):
        kit_settings.publish({"features": {"workspace_keeper": False}})
        stream = type("Stream", (), {"stdout": None})()
        with patch.object(self.module, "ensure") as ensure, patch.object(self.module.select, "select") as selected:
            self.module.watch_events(stream)
        ensure.assert_not_called()
        selected.assert_not_called()

    def test_no_seed_before_the_settings_name_any_and_never_over_an_existing_registry(self):
        self.module.seed()
        self.assertFalse(self.registry.exists())
        self.registry.write_text(json.dumps({"workspaces": [{"label": "mine", "folder": "/x"}]}))
        kit_settings.publish({"workspaces": [str(self.folder)]})
        self.module.seed()
        self.assertEqual([w["label"] for w in self.module.read()], ["mine"])

    def test_close_guards_wait_for_the_kits_actions_in_the_live_config(self):
        names = lambda *actions: json.dumps({"actions": [{"name": a} for a in actions]})
        both = ("kit_confirm_stop_subagent", "kit_confirm_stop_orphans")
        for offered, expected in ((names("new_claude"), False), (names(*both), True)):
            self.module._guards.update(checked=float("-inf"), ready=False)
            with patch.object(self.module, "rex", return_value=offered):
                self.assertEqual(self.module.guards_enabled(), expected)

    def test_repos_come_only_from_the_configured_roots(self):
        (self.folder / ".git").mkdir()
        self.assertEqual(self.module.repos(), [])
        kit_settings.publish({"repo_roots": [str(self.root)]})
        self.assertEqual(self.module.repos(), [str(self.folder)])


class TabGroups(Kit):
    def store(self):
        return json.loads((self.state / "tab-groups.json").read_text())

    def test_assign_records_when_the_tab_joined_and_prints_the_label(self):
        result = self.run_tool("rex-tab-groups", "assign", "session:S", "window:1", "evals", "G", "build", "1")
        self.assertEqual(result.stdout.strip(), "G evals · build")
        record = self.store()["tabs"]["window:1"]
        self.assertEqual({key: record[key] for key in ("session", "name", "color", "base", "auto")},
                         {"session": "session:S", "name": "evals", "color": "G", "base": "build", "auto": True})
        self.assertIsInstance(record["at"], int)
        self.assertGreater(record["at"], 1_700_000_000_000)
        self.assertEqual(json.loads(self.run_tool("rex-tab-groups", "list", "session:S").stdout),
                         [{"name": "evals", "color": "G"}])

    def test_apply_records_the_tab_as_its_own_label_and_renames_the_window_in_rex(self):
        result = self.run_tool("rex-tab-groups", "apply", "session:S", "window:2", " evals ", "G", "demo")
        self.assertEqual((result.returncode, result.stdout.strip()), (0, "G evals · demo"))
        self.assertEqual(self.calls(),
                         [["--autostart=false", "window", "rename", "-s", "session:S", "window:2", "G evals · demo"]])
        record = self.store()["tabs"]["window:2"]
        self.assertEqual((record["name"], record["base"], record["auto"]), ("evals", "demo", False))
        self.assertIsInstance(record["at"], int)

    def test_apply_exits_1_with_rex_error_and_keeps_the_record_when_the_rename_fails(self):
        self.executable("fake-rex", "#!/bin/sh\necho no such window >&2\nexit 3\n")
        result = self.run_tool("rex-tab-groups", "apply", "session:S", "window:2", "evals", "G", "demo")
        self.assertEqual((result.returncode, result.stdout, result.stderr.strip()), (1, "", "no such window"))
        self.assertIn("window:2", self.store()["tabs"])

    def test_apply_without_rex_reports_it_and_exits_1(self):
        result = self.run_tool("rex-tab-groups", "apply", "session:S", "window:2", "evals", "G", "demo",
                               env={"REX_CLI": str(self.root / "missing")})
        self.assertEqual(result.returncode, 1)
        self.assertIn("REX_CLI", result.stderr)

    def test_apply_needs_a_group_name_and_all_five_arguments(self):
        blank = self.run_tool("rex-tab-groups", "apply", "session:S", "window:2", "  ", "G", "demo")
        self.assertEqual((blank.returncode, blank.stderr.strip()), (2, "give a group name"))
        self.assertEqual(self.run_tool("rex-tab-groups", "apply", "session:S", "window:2", "evals", "G").returncode, 2)
        self.assertEqual(self.calls(), [])

    def test_unassign_forgets_the_window(self):
        self.run_tool("rex-tab-groups", "apply", "session:S", "window:2", "evals", "G", "demo")
        removed = json.loads(self.run_tool("rex-tab-groups", "unassign", "window:2").stdout)
        self.assertEqual(removed["name"], "evals")
        self.assertEqual(self.store()["tabs"], {})


class Viewer(Kit):
    def test_markdown_opens_in_less_without_glow(self):
        self.executable("less", FAKE_AGENT)
        note = self.root / "note.md"
        note.write_text("# hi\n")
        result = self.run_tool("rex-md", str(note))
        self.assertEqual(result.stdout.splitlines()[1:], [str(note)])


if __name__ == "__main__":
    unittest.main()
