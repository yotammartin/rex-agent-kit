import isolated  # noqa: F401  (first: temporary HOME and state folder)
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "lib"))
import kit_env
import kit_settings

REX = shutil.which("rex")


class Settings(unittest.TestCase):
    def setUp(self):
        self.state = Path(os.environ["XDG_STATE_HOME"]) / "rex-agent-kit"
        self.addCleanup(shutil.rmtree, self.state, ignore_errors=True)

    def test_defaults_are_the_single_source_and_empty_where_personal(self):
        defaults = kit_settings.load()
        self.assertEqual(defaults, kit_settings.defaults())
        self.assertEqual((defaults["repo_roots"], defaults["workspaces"]), ([], []))
        self.assertEqual({(a["model"], a["effort"]) for a in defaults["agents"].values()}, {("", "")})
        self.assertEqual(defaults["features"], {"workspace_keeper": True, "claude_hooks": True})
        self.assertFalse(any(key.startswith("_") for key in defaults))

    def test_maps_merge_lists_replace_and_false_survives(self):
        merged = kit_settings.effective({"repo_roots": ["~/Code"], "agents": {"claude": {"model": "sonnet"}},
                                         "keys": {"new_codex": False}})
        self.assertEqual(merged["repo_roots"], ["~/Code"])
        self.assertEqual(merged["agents"]["claude"], {"model": "sonnet", "effort": ""})
        self.assertEqual(merged["agents"]["codex"]["model"], "")
        self.assertIs(merged["keys"]["new_codex"], False)

    def test_bad_options_name_the_key(self):
        for options, where in [({"nope": 1}, "options.nope"), ({"repo_roots": "x"}, "repo_roots"),
                               ({"agents": {"claude": {"model": 3}}}, "agents.claude.model"),
                               ({"panel": {"width": 2}}, "panel.width"),
                               ({"credentials": {"env_file": "relative.sh"}}, "credentials.env_file"), ({"features": {"workspace_keeper": 1}}, "features"),
                               ({"keys": {"x": True}}, "keys.x"), ({"prices": {"claude": {"m": {"input": -1}}}}, "prices"),
                               ({"credentials": {"env": {"BAD-NAME": "item"}}}, "credentials.env.BAD-NAME"),
                               ({"credentials": {"env": {"TOKEN": ""}}}, "credentials.env.TOKEN")]:
            with self.assertRaisesRegex(kit_settings.SettingsError, where):
                kit_settings.validate(options)

    def test_empty_lua_tables_arrive_as_objects_and_become_lists(self):
        self.assertEqual(kit_settings.effective({"repo_roots": {}, "workspaces": {}})["repo_roots"], [])

    def test_publish_is_atomic_skips_unchanged_and_is_picked_up_by_readers(self):
        self.assertEqual(kit_settings.load()["panel"]["width"], 0.28)
        self.assertTrue(kit_settings.publish({"panel": {"width": 0.4}}))
        self.assertFalse(kit_settings.publish({"panel": {"width": 0.4}}))
        self.assertEqual(kit_settings.load()["panel"]["width"], 0.4)
        self.assertEqual([p.name for p in self.state.iterdir() if p.suffix == ".tmp"], [])
        before = kit_settings.prices_signature()
        kit_settings.publish({"prices": {"codex": {"gpt-6.2-sol": {"input": 9}}}})
        self.assertNotEqual(kit_settings.prices_signature(), before)

    def test_publish_command_reads_json_on_stdin_and_rejects_bad_options(self):
        run = lambda text: subprocess.run([sys.executable, REPO / "lib/kit_settings.py", "publish"], input=text,
                                          text=True, capture_output=True)
        self.assertEqual(run('{"repo_roots": {}}').stdout.strip(), "published")
        self.assertEqual(run('{"repo_roots": {}}').stdout.strip(), "unchanged")
        self.assertEqual(run('{"nope": 1}').returncode, 1)

    def test_a_corrupt_or_incompatible_snapshot_falls_back_to_defaults_and_is_reported(self):
        self.state.mkdir(parents=True)
        path = self.state / "settings.json"
        self.assertIsNone(kit_settings.check())
        for text in ("{not json", json.dumps({"version": 99, "settings": {}})):
            path.write_text(text)
            os.utime(path, (1, len(text)))
            self.assertEqual(kit_settings.load(), kit_settings.defaults())
            self.assertIn("rex do kit_publish_settings", kit_settings.check()[1])

    def test_a_publish_or_snapshot_that_is_not_an_object_is_rejected(self):
        for options in ([], None, "x"):
            with self.assertRaisesRegex(kit_settings.SettingsError, "options"):
                kit_settings.publish(options)
        self.assertFalse((self.state / "settings.json").exists())
        run = subprocess.run([sys.executable, REPO / "lib/kit_settings.py", "publish"], input="[]", text=True,
                             capture_output=True)
        self.assertEqual(run.returncode, 1)
        self.state.mkdir(parents=True)
        path = self.state / "settings.json"
        for text in ('{"version": 1, "settings": null}', '{"version": 1, "settings": []}', '{"version": 1}'):
            path.write_text(text)
            self.assertIn("rex do kit_publish_settings", kit_settings.check()[1])

    def test_non_finite_and_out_of_range_numbers_are_rejected(self):
        for width in (float("nan"), float("inf"), 0, 5):
            with self.assertRaisesRegex(kit_settings.SettingsError, "panel.width"):
                kit_settings.validate({"panel": {"width": width}})

    def test_agent_executables_resolve_from_path_or_fail_naming_the_agent(self):
        with tempfile.TemporaryDirectory() as folder:
            tool = Path(folder) / "agy"
            tool.write_text("#!/bin/sh\n")
            tool.chmod(0o755)
            env = {"PATH": folder, "REX_AGENT_KIT_AGENT_DIRS": folder + "/none"}
            self.assertEqual(kit_env.agent_binary("gemini", env), str(tool))
            with self.assertRaisesRegex(kit_env.MissingExecutable, "claude"):
                kit_env.agent_binary("claude", env)

    def test_rex_cli_override_must_be_executable(self):
        with tempfile.NamedTemporaryFile() as plain:
            old = os.environ.get("REX_CLI")
            os.environ["REX_CLI"] = plain.name
            try:
                with self.assertRaisesRegex(kit_env.MissingExecutable, "REX_CLI"):
                    kit_env.rex_binary()
            finally:
                os.environ.pop("REX_CLI") if old is None else os.environ.update(REX_CLI=old)


@unittest.skipUnless(REX, "needs the rex CLI to evaluate the Lua")
class LuaSide(unittest.TestCase):
    """`rex config check` evaluates a config file without applying it, so it runs the real Lua."""
    LOADER = f'''local REX_AGENT_KIT_ROOT = "{REPO}"
package.path = REX_AGENT_KIT_ROOT .. "/lua/?.lua;" .. REX_AGENT_KIT_ROOT .. "/lua/?/init.lua;" .. package.path
local K = require("rex-agent-kit").setup()
'''
    EVERY_OPTION = '''return {
  repo_roots = { "~/Code" }, workspaces = { "/tmp" },
  agents = { claude = { model = "sonnet", effort = "low" }, codex = { model = "", effort = "high" } },
  prices = { codex = { ["gpt-6.2-sol"] = { input = 2, output = 10, cache_read = 0.1, cache_write = 2.5 } } },
  panel = { width = 0.3 }, features = { workspace_keeper = true, claude_hooks = true },
  credentials = { keychain = { claude = "item" }, env = { MCP_TOKEN = "mcp-item" }, env_file = "~/tokens.sh" }, keys = { new_claude = "alt+cmd+1", new_codex = false },
}'''

    def check(self, options, tail="", env=None, loader=None):
        with tempfile.TemporaryDirectory() as folder:
            (Path(folder) / "rex").mkdir()
            if options is not None:
                (Path(folder) / "rex/rex-agent-kit.lua").write_text(options)
            init = Path(folder) / "init.lua"
            init.write_text((self.LOADER if loader is None else loader) + tail)
            env = {**os.environ, "XDG_CONFIG_HOME": folder, **(env or {})}
            return subprocess.run([REX, "config", "check", str(init)], env=env, capture_output=True, text=True)

    def reported(self, result):
        """What the config raised with error("JSON:..."), decoded."""
        line = next(line for line in result.stdout.splitlines() if line.startswith("error: JSON:"))
        return json.loads(line[12:])

    def test_loads_with_no_options_and_with_every_option(self):
        for options in (None, self.EVERY_OPTION):
            result = self.check(options)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertNotIn("error:", result.stdout)

    def test_every_option_is_validated_and_merged_like_the_python_side(self):
        result = self.check(self.EVERY_OPTION, 'error("JSON:" .. rex.json.encode(K.settings), 0)')
        published = json.loads(next(line for line in result.stdout.splitlines() if line.startswith("error: JSON:"))[12:])
        self.assertEqual(kit_settings.effective(published), kit_settings.effective(json.loads(json.dumps(published))))
        self.assertEqual(published["agents"]["claude"], {"model": "sonnet", "effort": "low"})
        self.assertEqual(published["agents"]["gemini"]["model"], "")
        self.assertEqual(published["keys"]["new_codex"], False)
        self.assertEqual(published["credentials"]["env"], {"MCP_TOKEN": "mcp-item"})

    def test_a_bad_option_or_unknown_key_name_fails_the_load(self):
        for options in ('return { repo_roots = "x" }', 'return { keys = { bogus = "a" } }',
                        'return { credentials = { env = { ["BAD-NAME"] = "item" } } }'):
            result = self.check(options)
            self.assertEqual(result.returncode, 1)
            self.assertIn("rex-agent-kit:", result.stdout)

    def test_a_non_finite_or_out_of_range_number_fails_the_load(self):
        for width in ("0/0", "1/0", "0.05"):
            result = self.check(f"return {{ panel = {{ width = {width} }} }}")
            self.assertEqual(result.returncode, 1, width)
            self.assertIn("panel.width", result.stdout)

    def test_the_options_file_is_found_the_way_the_installer_places_it(self):
        bad = "return { repo_roots = 3 }"
        with tempfile.TemporaryDirectory() as home:
            (Path(home) / "elsewhere").mkdir()
            (Path(home) / "elsewhere/rex-agent-kit.lua").write_text(bad)
            (Path(home) / ".config/rex").mkdir(parents=True)
            (Path(home) / ".config/rex/rex-agent-kit.lua").write_text(bad)
            # A bare REX_CONFIG name: the options file sits in the current directory.
            with tempfile.TemporaryDirectory() as folder:
                (Path(folder) / "rex-agent-kit.lua").write_text(bad)
                init = Path(folder) / "init.lua"
                init.write_text(self.LOADER)
                env = {**os.environ, "REX_CONFIG": "init.lua", "XDG_CONFIG_HOME": home + "/elsewhere"}
                result = subprocess.run([REX, "config", "check", "init.lua"], env=env, cwd=folder, capture_output=True, text=True)
                self.assertIn("repo_roots", result.stdout)
            # An empty XDG_CONFIG_HOME is unset: ~/.config/rex.
            result = self.check(None, env={"HOME": home, "XDG_CONFIG_HOME": "", "REX_CONFIG": ""})
            self.assertIn("repo_roots", result.stdout)

    def test_a_remapped_key_beats_another_bindings_default_and_keeps_payloads(self):
        spy = 'local bound = {}\nrex.bind = function(key, action, args) table.insert(bound, { key = key, action = action, args = args }) end\n'
        tail = 'error("JSON:" .. rex.json.encode(bound), 0)'
        result = self.check('return { keys = { new_claude = "shift+cmd+x", undo = "cmd+u", delete_word = false } }', tail,
                            loader=spy + self.LOADER)
        bound = self.reported(result)
        order = [(item["key"], item["action"]) for item in bound]
        self.assertEqual([action for key, action in order if key == "shift+cmd+x"], ["kit_new_codex", "kit_new_claude"])
        self.assertEqual(next(action for key, action in reversed(order) if key == "shift+cmd+x"), "kit_new_claude")
        self.assertEqual(next(item["args"] for item in bound if item["key"] == "cmd+u"), {"text": "\u001f"})
        self.assertNotIn("alt+backspace", [key for key, _ in order])
        self.assertNotIn("shift+cmd+c", [key for key, _ in order])

    def test_a_failed_publish_stops_the_action_instead_of_running_on_stale_settings(self):
        with tempfile.NamedTemporaryFile() as not_a_folder:
            tail = 'local ok, err = pcall(K.publish_before_action)\nerror("JSON:" .. rex.json.encode({ ok = ok, err = tostring(err) }), 0)'
            result = self.check('return { panel = { width = 0.4 } }', tail, env={"XDG_STATE_HOME": not_a_folder.name})
        outcome = self.reported(result)
        self.assertFalse(outcome["ok"])
        self.assertIn("could not publish", outcome["err"])
        self.assertIn("rex-agent-kit publish", outcome["err"])

    def test_loading_writes_no_files(self):
        state = Path(os.environ["XDG_STATE_HOME"])
        before = sorted(state.rglob("*"))
        self.assertEqual(self.check(None).returncode, 0)
        self.assertEqual(sorted(state.rglob("*")), before)

    def test_every_action_the_kit_registers_is_prefixed(self):
        for source in (REPO / "lua/rex-agent-kit").glob("*.lua"):
            for name in re.findall(r'rex\.action\{\s*name = "([^"]+)"', source.read_text()):
                self.assertTrue(name.startswith("kit_"), (source.name, name))


if __name__ == "__main__":
    unittest.main()
