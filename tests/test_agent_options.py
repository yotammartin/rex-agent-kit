import isolated  # noqa: F401  (first: temporary HOME and state folder)
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from test_runtime import FAKE_AGENT, Kit
import kit_settings

REPO = Path(__file__).resolve().parents[1]
REX = shutil.which("rex")
ENTRIES = {"new_menu_entries": [{"title": "My agent", "command": ["~/bin/my-agent", "--flag"]}]}


class Options(unittest.TestCase):
    def test_both_options_default_to_nothing_and_merge_like_any_option(self):
        defaults = kit_settings.load()
        self.assertEqual((defaults["new_menu_entries"], defaults["agents"]["gemini"]["settings_file"]), ([], ""))
        merged = kit_settings.effective({**ENTRIES, "agents": {"gemini": {"settings_file": "~/agy.json"}}})
        self.assertEqual(merged["new_menu_entries"], ENTRIES["new_menu_entries"])
        self.assertEqual(merged["agents"]["gemini"], {"model": "gemini-4-neon", "effort": "high", "settings_file": "~/agy.json"})
        self.assertEqual(kit_settings.effective({"new_menu_entries": {}})["new_menu_entries"], [])

    def test_bad_entries_and_a_settings_file_on_another_agent_name_the_key(self):
        for options, where in [({"new_menu_entries": "x"}, "new_menu_entries"),
                               ({"new_menu_entries": [{"title": "t"}]}, r"new_menu_entries\[1\]\.command"),
                               ({"new_menu_entries": [{"command": ["a"]}]}, r"new_menu_entries\[1\]\.title"),
                               ({"new_menu_entries": [{"title": "t", "command": []}]}, r"\.command"),
                               ({"new_menu_entries": [{"title": "t", "command": ["a", ""]}]}, r"\.command"),
                               ({"new_menu_entries": [{"title": "t", "command": ["a"], "icon": "x"}]}, r"\.icon"),
                               ({"agents": {"claude": {"settings_file": "x"}}}, r"agents\.claude\.settings_file"),
                               ({"agents": {"gemini": {"settings_file": 3}}}, r"agents\.gemini\.settings_file")]:
            with self.assertRaisesRegex(kit_settings.SettingsError, where):
                kit_settings.validate(options)


class GeminiSettingsFile(Kit):
    def launch(self, *args, **env):
        self.executable("agy", FAKE_AGENT)
        result = self.run_tool("rex-agent", "gemini", *args, env=env)
        return result

    def publish(self, options):
        with patch.dict(os.environ, {"XDG_STATE_HOME": str(self.root / "state")}):
            kit_settings.publish(options)

    def test_the_file_is_passed_with_the_status_line_and_provider_laid_over_it(self):
        agy = self.root / "agy.json"
        agy.write_text(json.dumps({"agentMode": "accept-edits", "permissions": {"deny": ["command(sudo)"]},
                                   "statusLine": "replaced"}))
        self.publish({"agents": {"gemini": {"settings_file": str(agy)}}})
        for key, provider in (({}, False), ({"GEMINI_API_KEY": "k"}, True)):
            args = self.launch("--dangerously-skip-permissions", **key).stdout.splitlines()[1:]
            settings = json.loads(args[args.index("--settings") + 1])
            self.assertEqual((settings["agentMode"], settings["permissions"]), ("accept-edits", {"deny": ["command(sudo)"]}))
            self.assertEqual(settings["statusLine"]["type"], "command")
            self.assertEqual(settings.get("modelProvider") == "gemini", provider)
            self.assertIn("--dangerously-skip-permissions", args)

    def test_a_home_relative_path_is_expanded(self):
        (self.root / "agy.json").write_text('{"agentMode": "accept-edits"}')
        self.publish({"agents": {"gemini": {"settings_file": "~/agy.json"}}})
        args = self.launch().stdout.splitlines()[1:]
        self.assertEqual(json.loads(args[args.index("--settings") + 1])["agentMode"], "accept-edits")

    def test_an_unreadable_or_non_object_file_stops_the_launch_naming_the_option(self):
        for text in (None, "not json", "[1]"):
            path = self.root / "agy.json"
            path.unlink(missing_ok=True) if text is None else path.write_text(text)
            self.publish({"agents": {"gemini": {"settings_file": str(path)}}})
            result = self.launch()
            self.assertEqual(result.returncode, 1)
            self.assertIn("agents.gemini.settings_file", result.stderr)


@unittest.skipUnless(REX, "needs the rex CLI to evaluate the Lua")
class LuaSide(unittest.TestCase):
    LOADER = f'''local REX_AGENT_KIT_ROOT = "{REPO}"
package.path = REX_AGENT_KIT_ROOT .. "/lua/?.lua;" .. REX_AGENT_KIT_ROOT .. "/lua/?/init.lua;" .. package.path
local K = require("rex-agent-kit").setup()
'''
    GOOD = '''return {
  agents = { gemini = { settings_file = "~/agy.json" } },
  new_menu_entries = { { title = "My agent", command = { "~/bin/my-agent", "--flag" } } },
}'''

    def check(self, options, tail=""):
        with tempfile.TemporaryDirectory() as folder:
            (Path(folder) / "rex").mkdir()
            (Path(folder) / "rex/rex-agent-kit.lua").write_text(options)
            init = Path(folder) / "init.lua"
            init.write_text(self.LOADER + tail)
            env = {**os.environ, "XDG_CONFIG_HOME": folder}
            return subprocess.run([REX, "config", "check", str(init)], env=env, capture_output=True, text=True)

    def test_the_options_load_and_arrive_as_the_python_side_expects(self):
        result = self.check(self.GOOD, 'error("JSON:" .. rex.json.encode(K.settings), 0)')
        published = json.loads(next(line for line in result.stdout.splitlines() if line.startswith("error: JSON:"))[12:])
        self.assertEqual(published["new_menu_entries"], ENTRIES["new_menu_entries"])
        self.assertEqual(published["agents"]["gemini"]["settings_file"], "~/agy.json")
        self.assertEqual(kit_settings.effective(published), kit_settings.effective(json.loads(json.dumps(published))))
        self.assertEqual(self.check(self.GOOD).returncode, 0)

    def test_bad_entries_fail_the_load_naming_the_key(self):
        for options, where in [('return { new_menu_entries = { { title = "t" } } }', "new_menu_entries[1].command"),
                               ('return { new_menu_entries = { { title = " ", command = { "a" } } } }', "new_menu_entries[1].title"),
                               ('return { new_menu_entries = { { title = "t", command = {} } } }', "new_menu_entries[1].command"),
                               ('return { new_menu_entries = { { title = "t", command = { "a" }, icon = "x" } } }', "new_menu_entries[1].icon"),
                               ('return { new_menu_entries = "x" }', "new_menu_entries"),
                               ('return { agents = { claude = { settings_file = "x" } } }', "agents.claude.settings_file")]:
            result = self.check(options)
            self.assertEqual(result.returncode, 1, options)
            self.assertIn(where, result.stdout)


if __name__ == "__main__":
    unittest.main()
