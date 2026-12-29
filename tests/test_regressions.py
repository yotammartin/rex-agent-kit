import isolated  # noqa: F401  (first: temporary HOME and state folder)
import importlib.machinery
import importlib.util
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch


REPO = Path(__file__).resolve().parents[1]
BLOCK = "block:12345678-1234-1234-1234-123456abcdef"
SID = "11111111-2222-3333-4444-555555555555"
sys.path.insert(0, str(REPO / "lib"))
import history_index
import kit_env
import rex_agents


def load(command):
    loader = importlib.machinery.SourceFileLoader(command, str(REPO / "bin" / command))
    spec = importlib.util.spec_from_loader(command, loader)
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    return module


class Isolation(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.state = self.root / "state"
        self.env = {**os.environ, "HOME": str(self.root), "XDG_STATE_HOME": str(self.state), "REX_BLOCK": BLOCK,
                    "CLAUDE_CODE_ENTRYPOINT": "cli"}

    def publish(self, options):
        subprocess.run([sys.executable, REPO / "lib/kit_settings.py", "publish"], input=json.dumps(options), text=True,
                       env=self.env, check=True)

    def test_claude_hook_records_only_inside_a_rex_terminal(self):
        self.publish({"features": {"claude_hooks": True}})
        payload = json.dumps({"session_id": SID})
        hook = REPO / "bin/rex-claude-hook"
        log = self.state / "rex-agent-kit/launches.jsonl"
        outside = {k: v for k, v in self.env.items() if k != "REX_BLOCK"}
        subprocess.run([hook, "--session-start"], input=payload, text=True, env=outside, check=True)
        self.assertFalse(log.exists())
        before = subprocess.run([hook, "--session-start"], input="bad json", text=True, env=self.env, check=True)
        self.assertEqual(before.returncode, 0)
        subprocess.run([hook, "--session-start"], input=payload, text=True, env=self.env, check=True)
        self.assertEqual(json.loads(log.read_text())["terminal"], BLOCK)

    def test_claude_hook_skips_headless_runs_started_in_the_terminal(self):
        self.publish({"features": {"claude_hooks": True}})
        payload = json.dumps({"session_id": SID})
        hook = REPO / "bin/rex-claude-hook"
        log = self.state / "rex-agent-kit/launches.jsonl"
        headless = {**self.env, "CLAUDE_CODE_ENTRYPOINT": "sdk-cli"}
        done = subprocess.run([hook, "--session-start"], input=payload, text=True, env=headless, capture_output=True)
        self.assertEqual((done.returncode, done.stdout, done.stderr), (0, "", ""))
        self.assertFalse(log.exists())
        subprocess.run([hook, "--session-start"], input=payload, text=True, env=self.env, check=True)
        self.assertEqual(json.loads(log.read_text())["terminal"], BLOCK)

    def test_claude_hook_does_nothing_once_the_feature_is_set_to_false(self):
        payload = json.dumps({"session_id": SID})
        hook = REPO / "bin/rex-claude-hook"
        log = self.state / "rex-agent-kit/launches.jsonl"
        for options in ({"features": {"claude_hooks": False}},):
            self.publish(options)
            for flag in ("--session-start", "--stop"):
                done = subprocess.run([hook, flag], input=payload, text=True, env=self.env, capture_output=True)
                self.assertEqual((done.returncode, done.stdout, done.stderr), (0, "", ""))
            self.assertFalse(log.exists())
        self.publish({})
        subprocess.run([hook, "--session-start"], input=payload, text=True, env=self.env, check=True)
        self.assertTrue(log.exists())

    def test_codex_matches_pid_and_user_thread(self):
        launcher = load("rex-agent")
        with sqlite3.connect(self.root / "logs_2.sqlite") as db:
            db.execute("CREATE TABLE logs (id INTEGER, ts INTEGER, ts_nanos INTEGER, process_uuid TEXT, thread_id TEXT)")
            db.executemany("INSERT INTO logs VALUES(?,?,?,?,?)", [
                (1, 20, 0, "pid:42:first", "wanted"), (2, 20, 1, "pid:43:other", "other-user"),
                (3, 20, 2, "pid:42:first", "subagent"), (4, 19, 0, "pid:42:old", "other-user"),
            ])
        with sqlite3.connect(self.root / "state_5.sqlite") as db:
            db.execute("CREATE TABLE threads (id TEXT, thread_source TEXT)")
            db.executemany("INSERT INTO threads VALUES(?,?)", [("wanted", "user"), ("subagent", "subagent"), ("other-user", "user")])
        self.assertEqual(launcher.codex_thread(self.root, 42, 20), "wanted")
        self.assertEqual(launcher.codex_thread(self.root, 43, 20), "other-user")
        self.assertIsNone(launcher.codex_thread(self.root, 44, 20))

    def test_history_reads_the_agents_own_homes(self):
        claude = self.root / f".claude/projects/project/{SID}.jsonl"
        claude.parent.mkdir(parents=True)
        claude.write_text(json.dumps({"customTitle": "fix the build", "cwd": "/work"}) + "\n")
        codex = self.root / ".codex"
        codex.mkdir()
        (codex / "session_index.jsonl").write_text(json.dumps(
            {"id": "c0de", "thread_name": "port it", "updated_at": "2026-12-01T10:00:00.000000Z"}) + "\n")
        result = subprocess.run([REPO / "bin/rex-history"], env=self.env, capture_output=True, text=True, check=True)
        rows = {row["kind"]: row for row in json.loads(result.stdout)}
        self.assertEqual((rows["claude"]["id"], rows["claude"]["title"], rows["claude"]["cwd"]), (SID, "fix the build", "/work"))
        self.assertEqual((rows["codex"]["id"], rows["codex"]["title"]), ("c0de", "port it"))


class AgentHistory(unittest.TestCase):
    def test_only_creating_commands_count(self):
        for command in ("gh pr create --fill", "cd repo && git push && gh pr create -B main",
                        'GH_TOKEN="$(gh auth token -u a)" gh pr create', "url=$(gh pr create --fill)",
                        "gh api repos/o/r/pulls -f title=x -f head=b"):
            self.assertTrue(history_index.creates_pr(command), command)
        for command in ("gh pr view 12", 'grep "gh pr create" notes.md', "gh api repos/o/r/pulls?state=open",
                        "gh api repos/o/r/pulls/12", "gh api repos/o/r/pulls"):
            self.assertFalse(history_index.creates_pr(command), command)

    def test_output_of_a_failed_create_names_no_pull_request(self):
        exists = 'a pull request for branch "b" into branch "main" already exists:\nhttps://github.com/o/r/pull/3\n'
        self.assertEqual(history_index.created_in(exists), [])
        self.assertEqual(history_index.created_in("remote: done\nhttps://github.com/o/r/pull/4\n"), [("o/r", 4)])

    def test_listing_keeps_named_and_pull_request_conversations_past_the_limit(self):
        history = load("rex-history")
        row = lambda id, updated, **extra: {"kind": "claude", "id": id, "title": id, "updated": updated, **extra}
        rows = [row("new", 3), row("headless", 4, headless=True), row("named", 2),
                row("shipped", 1, prs=[{"repo": "o/r", "number": 9}])]
        listed = history.listed(rows, {"claude:named": "my tab"}, 2)
        self.assertEqual([(r["id"], r["title"]) for r in listed], [("named", "my tab"), ("shipped", "shipped")])

    def test_history_adds_other_claude_homes_and_marks_their_rows(self):
        with tempfile.TemporaryDirectory() as folder:
            transcript = Path(folder, "other/projects/project", f"{SID}.jsonl")
            transcript.parent.mkdir(parents=True)
            transcript.write_text(json.dumps({"customTitle": "on the other key", "cwd": "/work"}) + "\n")
            env = {**os.environ, "HOME": folder, "XDG_STATE_HOME": str(Path(folder, "state"))}
            replay = Path(folder, "other/projects/-work-build-replay", f"{SID[::-1]}.jsonl")
            replay.parent.mkdir(parents=True)
            replay.write_text(json.dumps({"customTitle": "a test run", "cwd": "/work/build/replay"}) + "\n")
            result = subprocess.run([REPO / "bin/rex-history", "5", "--claude-home", str(Path(folder, "other")),
                                     "--skip-folder=/build/"],
                                    env=env, capture_output=True, text=True, check=True)
        rows = [(row["title"], row["claude_home"]) for row in json.loads(result.stdout)]
        self.assertEqual(rows, [("on the other key", str(Path(folder, "other")))])

    def test_sub_agent_pull_requests_belong_to_the_conversation(self):
        def rows(number):
            call = {"type": "tool_use", "id": "t1", "name": "Bash", "input": {"command": "gh pr create --fill"}}
            answer = {"type": "tool_result", "tool_use_id": "t1", "content": f"https://github.com/o/r/pull/{number}\n"}
            return "".join(json.dumps({"message": {"content": [block]}}, separators=(",", ":")) + "\n"
                           for block in (call, answer))

        with tempfile.TemporaryDirectory() as folder:
            transcript = Path(folder, f"{SID}.jsonl")
            transcript.write_text(rows(1))
            child = Path(folder, SID, "subagents", "agent-a.jsonl")
            child.parent.mkdir(parents=True)
            child.write_text(rows(2))
            found = history_index.claude_session_prs(history_index.Index(), str(transcript))
        self.assertEqual([pr["number"] for pr in found], [1, 2])


class RexBehavior(unittest.TestCase):
    def test_native_unix_socket_and_remote_selection(self):
        with patch.dict(os.environ, {"REX_SERVER": "unix:///home/a/rex/server.sock"}):
            self.assertEqual(rex_agents.rex_command("ls"), [kit_env.rex_binary(), "--autostart=false", "ls"])
        with patch.dict(os.environ, {"REX_SERVER": "devbox"}):
            with self.assertRaisesRegex(RuntimeError, "only support a local Rex server"):
                rex_agents.rex_command("ls")

    def test_pasted_reference_with_spaces_and_slashes(self):
        with patch.object(rex_agents, "rex", return_value=json.dumps({"block": {"block_id": BLOCK}})) as rex:
            self.assertEqual(rex_agents.resolve_block("team / review [abcdef]"), BLOCK)
            rex.assert_called_once_with("block", "inspect", "--json", "--", "abcdef")

    def test_finished_terminal_beats_persisted_done_status(self):
        wait = load("rex-wait")
        with patch.object(wait, "process_status", return_value={"last_exit": {"exit_code": 7}}), \
             patch.object(wait, "root_status") as status, patch("builtins.print") as output:
            with self.assertRaises(SystemExit) as exit_:
                wait.snapshot(BLOCK)
            self.assertEqual(exit_.exception.code, 3)
            output.assert_called_once_with(f"{BLOCK} gone (exit 7)")
            status.assert_not_called()

    def test_follow_delivers_the_second_event_in_a_single_pipe_write(self):
        wait = load("rex-wait")
        read_fd, write_fd = os.pipe()
        with os.fdopen(read_fd, "rb") as reader, os.fdopen(write_fd, "wb") as writer:
            def event(record):
                return {"payload": {"event": {"type": "block_event", "payload": {
                    "block_id": BLOCK, "name": "program_status_changed", "payload": {"record": record}}}}}
            writer.write(b"\n".join(json.dumps(event({"state": s})).encode() for s in ("working", "done")) + b"\n")
            writer.flush()
            proc = type("Stream", (), {"stdout": reader})()
            observed = []
            finished = wait.follow(BLOCK, proc, lambda record: observed.append(record["state"]) or record["state"] == "done",
                                   time.monotonic() + 0.2)
            self.assertTrue(finished)
            self.assertEqual(observed, ["working", "done"])

    def test_missing_server_does_not_autostart_and_reports_the_error(self):
        failed = subprocess.CompletedProcess([], 1, "", "server unavailable")
        with patch.dict(os.environ, {"REX_SERVER": ""}), patch.object(rex_agents.subprocess, "run", return_value=failed) as run:
            with self.assertRaisesRegex(RuntimeError, "server unavailable"):
                rex_agents.root_status(BLOCK)
        self.assertEqual(run.call_args.args[0][1:2], ["--autostart=false"])

    def test_workspace_does_not_match_someone_elses_session_by_label(self):
        ws = load("rex-workspaces")
        self.assertIsNone(ws.match({"label": "build / infra", "session": "session:old"}, [
            {"label": "build / infra", "session_id": "session:other"},
        ]))

    def test_history_uses_current_conversation_record_before_resume_argv(self):
        find = load("rex-find-conversation")
        sessions = [{"session_id": "session:1"}]
        blocks = [{"block_id": BLOCK, "window_id": "window:1", "placement": "placed",
                   "creator_name": "com.superlogical.terminal"}]
        replies = (json.dumps({"sessions": sessions}), json.dumps({"blocks": blocks}))
        with patch.object(sys, "argv", ["rex-find-conversation", SID]), \
             patch.object(find, "recent_launches", return_value={BLOCK: {"kind": "claude", "session": SID}}), \
             patch.object(find, "rex", side_effect=replies), \
             patch.object(find, "process_status", return_value={"foreground": {"pid": 12, "argv0": "claude"}}), \
             patch("builtins.print") as output:
            find.main()
            self.assertEqual(json.loads(output.call_args.args[0])["block_id"], BLOCK)

    def test_history_lookup_ignores_an_open_copilot_pane(self):
        find = load("rex-find-conversation")
        replies = (json.dumps({"sessions": [{"session_id": "session:1"}]}),
                   json.dumps({"blocks": [{"block_id": b, "window_id": "window:1", "placement": "placed",
                                           "creator_name": "com.superlogical.terminal"} for b in ("copilot", BLOCK)]}))
        processes = {"copilot": {"foreground": {"pid": 11, "argv0": "copilot"}},
                     BLOCK: {"foreground": {"pid": 12, "argv0": "claude"}}}
        listed = subprocess.CompletedProcess([], 0, f"11 copilot --model x\n12 claude --resume {SID}\n", "")
        with patch.object(sys, "argv", ["rex-find-conversation", SID]), \
             patch.object(find, "recent_launches", return_value={}), \
             patch.object(find, "rex", side_effect=replies), \
             patch.object(find, "process_status", side_effect=processes.get), \
             patch.object(find.subprocess, "run", return_value=listed), \
             patch("builtins.print") as output:
            find.main()
            self.assertEqual(json.loads(output.call_args.args[0])["block_id"], BLOCK)

    def test_send_refuses_scrollback_prompt_and_passes_literal_leading_dash(self):
        send = load("rex-send")
        parser = type("PromptParser", (), {"SGR": send.re.compile(r"\x1b\[[0-9;]+m"),
                      "OTHER_ESCAPE": send.re.compile(r"(?!)"), "typed_after_prompt": staticmethod(lambda _: "")})
        screen = json.dumps({"content": "› old prompt\r\nmodal\x1b[2;1H"})
        with patch.object(send, "rex", side_effect=(json.dumps({"rows": 2}), screen)):
            self.assertIsNone(send.input_text(BLOCK, "codex", parser))
        screen = json.dumps({"content": "›  \x1b[2mplaceholder\x1b[0m\r\n\x1b[1;4H"})
        with patch.object(send, "rex", side_effect=(json.dumps({"rows": 2}), screen)):
            self.assertEqual(send.input_text(BLOCK, "codex", parser), "")
        screen = json.dumps({"content": "›  \r\n  draft continues here\x1b[1;4H"})
        with patch.object(send, "rex", side_effect=(json.dumps({"rows": 2}), screen)):
            self.assertIsNone(send.input_text(BLOCK, "codex", parser))
        with patch.object(send, "rex") as rex:
            send.submit(BLOCK, "--message", False)
            rex.assert_called_once_with("send", "-b", BLOCK, "--", "--message\r")

    def test_copilot_is_recognized_by_its_process_and_refused_by_send_at_once(self):
        for process in ({"foreground": {"pid": 5, "name": "copilot"}},
                        {"foreground": {"pid": 5, "name": "node", "invoked_path": "/opt/homebrew/bin/copilot"}},
                        {"child": {"pid": 5, "argv0": "copilot-darwin-arm64"}}):
            self.assertEqual([kind for kind, _ in rex_agents.agent_processes(process)], ["copilot"])
        send = load("rex-send")
        with patch.object(send, "agent", return_value=("copilot", 5)), patch.object(send, "agent_status") as status, \
                patch.object(send.time, "sleep") as sleep:
            with self.assertRaisesRegex(SystemExit, "copilot.*can't read"):
                send.send_when_ready(BLOCK, "hi")
        status.assert_not_called()
        sleep.assert_not_called()

    def test_send_treats_a_blocked_secondary_record_like_wait_and_watch_do(self):
        send = load("rex-send")
        records = [{"id": "startup/hooks", "state": "blocked", "kind": "permission", "msg": "Hooks need review"}]
        with patch.object(rex_agents, "status_records", return_value=records), \
                patch.object(rex_agents, "capture", return_value=""):
            self.assertEqual(send.effective_state(BLOCK), "blocked")  # the root record alone said nothing
        with patch.object(send, "agent", return_value=("codex", 5)), patch.object(send, "effective_state", return_value="blocked"), \
                patch.object(send, "input_text") as read, patch.object(send.time, "monotonic", side_effect=[0, 1000]), \
                patch.object(send.time, "sleep"):
            with self.assertRaisesRegex(SystemExit, "needs attention"):
                send.send_when_ready(BLOCK, "hi")
        read.assert_not_called()

    def test_send_treats_a_blocked_secondary_record_as_blocked_even_when_the_root_is_done_or_idle(self):
        send = load("rex-send")
        sub = {"id": "startup/hooks", "state": "blocked", "kind": "permission", "msg": "Hooks need review"}
        for root in ("done", "idle"):
            with patch.object(rex_agents, "status_records", return_value=[{"state": root, "app": "codex"}, sub]), \
                    patch.object(rex_agents, "capture", return_value=""):
                self.assertEqual(send.effective_state(BLOCK), "blocked", root)
        with patch.object(rex_agents, "status_records", return_value=[{"state": "working", "app": "codex"}, sub]):
            self.assertEqual(send.effective_state(BLOCK), "working")

    def test_child_picker_resolves_child_and_panel_to_their_main_agent(self):
        children = load("rex-children")
        records = {"parent": {"session": "s", "panel": "panel", "children": [{"block": BLOCK, "label": "child"}]}}
        with patch.object(children, "read_children", return_value=records):
            self.assertEqual(children.main_agent("parent"), "parent")
            self.assertEqual(children.main_agent(BLOCK), "parent")
            self.assertEqual(children.main_agent("panel"), "parent")
            self.assertIsNone(children.main_agent("stranger"))

    def test_children_tree_lists_grandchildren_under_their_parent(self):
        children = load("rex-children")
        records = {"main": [("kid", True)], "kid": [("grandkid", True), ("gone", False)], "gone": [("orphan", True)],
                   "grandkid": [("main", True)]}  # a cycle must not loop

        def fake_children(rows, include_closed, with_details=False, snapshot=None):
            return [{"block": b, "label": b, "open": o} for b, o in rows]
        with patch.object(children, "recorded", lambda parent: records.get(parent, [])), \
                patch.object(children, "children", fake_children), \
                patch.object(children, "block_snapshot", return_value={}) as snapshot:
            rows = children.tree("main", False)
        snapshot.assert_called_once()  # one server round trip for the whole tree
        self.assertEqual([(r["block"], r["depth"], r["parent"]) for r in rows],
                         [("kid", 0, "main"), ("grandkid", 1, "kid"), ("gone", 1, "kid"), ("orphan", 2, "gone")])

    def test_orphans_are_closed_parents_with_running_children_and_no_live_ancestor(self):
        data = {"gone": {"children": [{"block": "kid"}, {"block": "dead"}]},
                "kid": {"children": [{"block": "grandkid"}]},
                "alive": {"children": [{"block": "middle"}]},
                "middle": {"children": [{"block": "leaf"}]},
                "empty": {"children": [{"block": "dead2"}]}}
        live = {"kid", "grandkid", "alive", "leaf"}
        self.assertEqual(rex_agents.live_descendants("gone", data, live), ["grandkid", "kid"])
        # "middle" closed but "alive" above it still lists "leaf"; "empty" has nothing running
        self.assertEqual(rex_agents.orphan_roots(data, live), ["gone"])

    def test_claude_cost_counts_each_api_message_once(self):
        import agent_details
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        transcript = Path(temp.name) / "t.jsonl"
        usage = {"input_tokens": 1000, "output_tokens": 1000, "cache_read_input_tokens": 0,
                 "cache_creation_input_tokens": 0}
        line = json.dumps({"message": {"id": "m1", "model": "claude-haiku-4-5-20251001", "usage": usage}})
        transcript.write_text(line + "\n" + line + "\n")  # one API message logged twice (one line per content block)
        found = agent_details._claude_transcript(str(transcript))
        self.assertAlmostEqual(found["cost"], (1000 * 1.0 + 1000 * 5.0) / 1e6)
        self.assertFalse(found["partial"])
        self.assertEqual(agent_details.flag_value(["-c", "model_reasoning_effort=high"], "--effort"), "high")

    def test_tab_rename_is_adopted_into_the_child_record(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        records = Path(temp.name) / "children.json"
        records.write_text(json.dumps({"parent": {"children": [{"block": BLOCK, "name": "kid", "label": "kid"}]}}))
        calls = []

        def fake_rex(*args):
            calls.append(args)
            return json.dumps({"label": "my name"}) if args[:2] == ("window", "inspect") else ""
        with patch.object(rex_agents, "CHILDREN", str(records)), patch.object(rex_agents, "rex", fake_rex):
            self.assertEqual(rex_agents.adopt_tab_name(BLOCK, "window:1"), "my name")
        child = json.loads(records.read_text())["parent"]["children"][0]
        self.assertEqual((child["name"], child["label"]), ("my name", "my name"))
        self.assertIn(("block", "rename", BLOCK, "my name"), calls)

    def test_close_guard_brings_back_only_a_held_child(self):
        child_cli = load("rex-child")
        records = {"parent": {"children": [{"block": BLOCK, "label": "kid", "tab": "window:1"}]}}
        # (closed blocks, held, ambiguous, what undo reopens) -> undone, hidden, re-closed
        cases = [({BLOCK}, True, False, BLOCK, (False, False, False)),
                 (set(), False, False, BLOCK, (False, False, False)),
                 (set(), True, True, BLOCK, (False, False, False)),
                 (set(), True, False, BLOCK, (True, True, False)),
                 (set(), True, False, "block:other", (True, False, True))]
        for closed, held, ambiguous, reopens, expected in cases:
            calls, shown = [], {"block:parent"}

            def fake_rex(*args):
                calls.append(args)
                if args[-1] == "session.undo_close":
                    shown.add(reopens)
                return json.dumps({"clients": [{"client_id": "app", "info": {"kind": "app"}}]})

            def fake_inspect(block):
                if held and block not in shown:
                    raise rex_agents.Gone(block)
                return {"session_id": "s", "block": {"window_id": None}}
            with patch.object(child_cli, "read_children", return_value=records), \
                    patch.object(child_cli, "rex", fake_rex), patch.object(child_cli, "inspect", fake_inspect), \
                    patch.object(child_cli, "placed_blocks", lambda: set(shown)), \
                    patch.object(child_cli, "set_shown_window"), patch.object(child_cli, "log"), \
                    patch.object(child_cli, "hide_child") as hide, patch.object(child_cli.subprocess, "Popen"), \
                    patch.object(child_cli.time, "sleep"):
                child_cli.guard("window:1", closed, ambiguous)
            undone = any(c[-1] == "session.undo_close" for c in calls)
            reclosed = any(c[-1] == "client.close" for c in calls)
            self.assertEqual((undone, hide.called, reclosed), expected, (closed, held, ambiguous, reopens))
        with patch.object(child_cli, "read_children", return_value=records), patch.object(child_cli, "rex") as never:
            child_cli.guard("window:other", set())
            never.assert_not_called()

    def scratch_children(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        return str(Path(temp.name) / "children.json")

    def test_slot_guard_undoes_only_a_held_child_and_keeps_records_true(self):
        child_cli = load("rex-child")
        records = {"parent": {"session": "S", "slot": BLOCK, "slot_window": "window:1",
                              "children": [{"block": BLOCK, "label": "kid"}]}}
        # (state of the child, owner in the tab, window still open, ambiguous) -> undone, detached, recorded tab
        cases = [("held", True, True, False, (True, True, None)),
                 ("held", True, True, True, (False, False, None)),
                 ("held", True, False, False, (False, False, None)),   # the whole tab closed: guard's
                 ("slot", True, True, False, (False, False, None)),    # nothing happened
                 ("slot", False, True, False, (False, True, None)),    # parent's pane closed: hidden
                 ("tab", True, True, False, (False, False, "window:2"))]
        for state, owner_here, window_open, ambiguous, expected in cases:
            calls, shown, tabs = [], set(), []

            def fake_rex(*args):
                calls.append(args)
                if args[-1] == "session.undo_close":
                    shown.add(BLOCK)
                if args[:2] == ("window", "inspect") and not window_open:
                    raise rex_agents.Gone("window")
                return json.dumps({"clients": [{"client_id": "app", "info": {"kind": "app"}}]})

            def fake_inspect(block):
                if block == "parent":
                    return {"session_id": "S", "block": {"window_id": "window:1" if owner_here else None}}
                if state == "held" and block not in shown:
                    raise rex_agents.Gone(block)
                return {"session_id": "S", "block": {"window_id": "window:2" if state == "tab" else "window:1"}}
            with patch.object(child_cli, "read_children", return_value=records), \
                    patch.object(child_cli, "rex", fake_rex), patch.object(child_cli, "inspect", fake_inspect), \
                    patch.object(child_cli, "placed_blocks", lambda: set(shown)), \
                    patch.object(child_cli, "set_shown_window", lambda b, w: tabs.append(w)), \
                    patch.object(child_cli, "log"), patch.object(child_cli.subprocess, "Popen"), \
                    patch.object(child_cli.time, "sleep"), \
                    patch.object(child_cli, "CHILDREN", self.scratch_children()):
                child_cli.guard_slot("S", set(), ambiguous)
            undone = any(c[-1] == "session.undo_close" for c in calls)
            detached = any(c[-2:-1] == ("session.detach_block",) for c in calls)
            recorded = next((w for w in tabs if w), None)
            self.assertEqual((undone, detached, recorded), expected, state)

    def test_slot_child_is_not_a_tab_and_its_parents_tab_name_is_never_adopted(self):
        children = load("rex-children")
        records = {"parent": {"session": "S", "slot": BLOCK, "children": [{"block": BLOCK, "label": "kid", "name": "kid"}]}}

        snapshot = {BLOCK: {"session": "S", "window": "window:parent", "records": [{"state": "idle"}], "title": "✳ kid"}}
        with patch.object(children, "read_children", return_value=records), \
                patch.object(children, "adopt_tab_name") as adopt:
            row = children.children([(records["parent"]["children"][0], "S")], False, snapshot=snapshot)[0]
        adopt.assert_not_called()
        self.assertEqual((row["shown"], row["slot"], row["state"], row["title"]), (False, "parent", "idle", "kid"))

    def test_children_reads_closed_and_unknown_state_from_the_snapshot(self):
        children = load("rex-children")
        gone, failing = "block:00000000-0000-0000-0000-00000000000a", "block:00000000-0000-0000-0000-00000000000b"
        records = [({"block": gone, "label": "gone"}, "S"), ({"block": failing, "label": "failing"}, "S")]
        snapshot = {failing: {"session": "S", "status_failed": True}}
        with patch.object(children, "read_children", return_value={}):
            rows = children.children(records, True, snapshot=snapshot)
        self.assertEqual([(r["state"], r["open"]) for r in rows], [("closed", False), ("unknown", True)])

    def test_no_panel_beside_a_child_shown_below_another_panel(self):
        child_cli = load("rex-child")
        records = {"parent": {"session": "S", "slot": BLOCK, "children": [{"block": BLOCK}]},
                   BLOCK: {"session": "S", "children": [{"block": "grandkid"}]}}
        with patch.object(child_cli, "read_children", return_value=records), \
                patch.object(child_cli, "rex") as rex, patch.object(child_cli, "inspect") as inspect, \
                patch.object(child_cli, "CHILDREN", self.scratch_children()):
            self.assertIsNone(child_cli.ensure_panel(BLOCK))
        rex.assert_not_called()
        inspect.assert_not_called()

    def test_panel_of_a_child_shown_below_another_panel_closes_itself(self):
        panel = load("rex-panel")
        records = {"parent": {"slot": BLOCK, "children": [{"block": BLOCK}]}, BLOCK: {"panel": "block:panel"}}
        with patch.object(panel, "read_children", return_value=records), \
                patch.object(panel, "block_snapshot") as snapshot:
            self.assertEqual(panel.load(BLOCK), "slotted")
        snapshot.assert_not_called()
        with patch.object(panel, "read_children", return_value={}), \
                patch.object(panel, "block_snapshot", return_value={}):
            self.assertEqual(panel.load("closed-parent"), "gone")

    def test_hiding_a_slot_child_detaches_it_without_renaming(self):
        child_cli = load("rex-child")
        records = {"parent": {"slot": BLOCK, "children": [{"block": BLOCK, "label": "kid"}]}}
        calls = []
        with patch.object(child_cli, "read_children", return_value=records), \
                patch.object(child_cli, "rex", lambda *a: calls.append(a) or "{}"), \
                patch.object(child_cli, "inspect", return_value={"session_id": "S", "block": {"window_id": "w"}}), \
                patch.object(child_cli, "window_focus", return_value=BLOCK), \
                patch.object(child_cli, "set_shown_window"), patch.object(child_cli, "adopt_tab_name") as adopt:
            child_cli.hide_child(BLOCK)
        adopt.assert_not_called()
        self.assertTrue(any(c[-2:-1] == ("session.detach_block",) for c in calls))
        self.assertIn(("focus", "-s", "S", "parent"), calls)  # the tab is named after its focused pane

    def test_show_passes_the_current_slot_and_records_the_new_one(self):
        child_cli = load("rex-child")
        PARENT, OLD = "block:00000000-0000-0000-0000-000000000001", "block:00000000-0000-0000-0000-000000000002"
        records = {PARENT: {"session": "S", "panel": "panel", "slot": OLD,
                              "children": [{"block": BLOCK}, {"block": OLD}]}}
        calls, slots = [], []

        def fake_rex(*args):
            calls.append(args)
            return json.dumps({"status": "shown", "window": "w"})
        with patch.object(child_cli, "read_children", return_value=records), patch.object(child_cli, "rex", fake_rex), \
                patch.object(child_cli, "set_slot", lambda *a: slots.append(a)), \
                patch.object(child_cli, "CHILDREN", self.scratch_children()), \
                patch("builtins.print"):
            child_cli.show_child(BLOCK, PARENT)
        script = next(c for c in calls if c[0] == "do")
        self.assertIn("current=" + OLD, script)
        self.assertEqual(slots, [(PARENT, BLOCK, "w")])
        with patch.object(child_cli, "read_children", return_value={}), \
                patch.object(child_cli, "open_child") as opened:
            child_cli.show_child(BLOCK, None)  # no parent shown in a tab: a tab of its own
        opened.assert_called_once_with(BLOCK)

    def test_keeper_sends_only_sessions_with_a_shown_slot_to_the_slot_guard(self):
        workspaces = load("rex-workspaces")
        records = {"p": {"session": "S", "slot": "kid", "slot_window": "w1"}, "q": {"session": "T"}}
        with patch.object(workspaces, "read_children", return_value=records), \
                patch.object(workspaces.subprocess, "Popen") as spawn:
            workspaces.guard_slots({"S", "T"}, set(), set())
            workspaces.guard_slots({"S"}, {"w9"}, set())  # another tab closed at that moment
        sent = [c.args[0][2:] for c in spawn.call_args_list]
        self.assertEqual(sent, [["guard-slot", "S"], ["guard-slot", "S", "--ambiguous"]])


    def test_closed_session_with_running_children_is_undone_and_kept(self):
        workspaces = load("rex-workspaces")
        records = {"p": {"session": "S", "children": [{"block": b} for b in ("a", "b", "c", "d")]},
                   "q": {"session": "T", "children": [{"block": "e"}]}}
        snapshot = {"known": {"a", "b", "c", "e"}, "live": {"a", "b", "e"}}
        with patch.object(workspaces, "read_children", return_value=records):
            # live at the snapshot or spawned since, and not closed since
            self.assertEqual(workspaces.running_children("S", snapshot, {"b"}), ["a", "d"])
            self.assertEqual(workspaces.running_children("U", snapshot, set()), [])

        child_cli = load("rex-child")
        # (ambiguous, what undo brings back) -> undone, kept, re-closed
        cases = [(True, "S", (False, False, False)), (False, "S", (True, True, False)),
                 (False, "other", (True, False, True)), (False, None, (True, False, False))]
        for ambiguous, reopens, expected in cases:
            calls, listed, shown = [], set(), set()

            def fake_rex(*args):
                calls.append(args)
                if args[-1] == "session.undo_close" and reopens:
                    (listed if reopens == "S" else shown).add(reopens)
                if args[:2] == ("session", "ls"):
                    return json.dumps({"sessions": [{"session_id": s} for s in listed]})
                return json.dumps({"clients": [{"client_id": "app", "info": {"kind": "app"}}]})
            with patch.object(child_cli, "rex", fake_rex), patch.object(child_cli, "placed_blocks", lambda: set(shown)), \
                    patch.object(child_cli, "log"), patch.object(child_cli, "keep_session") as keep, \
                    patch.object(child_cli.time, "sleep"):
                child_cli.rescue("S", ambiguous)
            undone = any(c[-1] == "session.undo_close" for c in calls)
            reclosed = any(c[-1] == "client.close" for c in calls)
            self.assertEqual((undone, keep.called, reclosed), expected, (ambiguous, reopens))

        records = {"p": {"session": "S", "children": [{"block": "kid", "cwd": "/"}, {"block": "dead"}]}}
        for live, expected in (({"p", "kid", "panel"}, "kept"), ({"p"}, "destroyed")):
            calls = []

            def fake_rex(*args):
                calls.append(args)
                if args[:2] == ("window", "ls"):
                    return json.dumps({"windows": [{"window_id": "w1"}, {"window_id": "w2"}]})
                if args[:2] == ("block", "ls"):
                    return json.dumps({"blocks": [{"block_id": "p", "window_id": "w1"},
                                                  {"block_id": "kid", "window_id": "w2"}]})
                return "{}"
            with patch.object(child_cli, "rex", fake_rex), patch.object(child_cli, "read_children", return_value=records), \
                    patch.object(child_cli, "live_blocks", return_value=live), patch.object(child_cli, "log"), \
                    patch.object(child_cli, "set_shown_window"), patch.object(child_cli, "check_orphans") as orphans, \
                    patch.object(child_cli, "session_folder", return_value="/"):
                child_cli.keep_session("S")
            if expected == "destroyed":
                self.assertEqual(calls, [("api", "call", "session.destroy", json.dumps({"session_id": "S"}))])
                continue
            opened = calls.index(("window", "new", "-s", "S", "-c", "/", "--focus=false"))
            detached = next(i for i, c in enumerate(calls) if c[-2:-1] == ("session.detach_block",))
            self.assertIn('"kid"', calls[detached][-1])
            closes = [i for i, c in enumerate(calls) if c[:2] == ("window", "close")]
            self.assertEqual([calls[i][-1] for i in closes], ["w1", "w2"])
            self.assertTrue(opened < detached < min(closes))  # never an empty session, never a shown child closed
            orphans.assert_called_once()


# Real screens captured from child agents stopped at their startup modals (Dec 5, Codex 0.174, Claude 2.1.337, agy).
CODEX_HOOKS = """  >_ OpenAI Codex (v0.174.0)

  Hooks need review
  1 hook is new or changed.
  Hooks can run outside the sandbox after you trust them.
› 1. Review hooks
  2. Trust all and continue
  3. Continue without trusting (hooks won't run)
  enter confirm · esc skip
"""
CLAUDE_TRUST = """ Accessing workspace:
 /private/tmp/trustprobe
 Quick safety check: Is this a project you created or one you trust? (Like your
 own code, a well-known open source project, or work from your team).
 Claude Code'll be able to read, edit, and execute files here.
 ❯ No, exit
   Yes, I trust this folder
 Enter to confirm · Esc to cancel
"""
CLAUDE_MCP = """────────────────────────────────────────────────────────────────────────────────
  6 new MCP servers found in this project
  Select any you wish to enable.
  MCP servers may execute code or access system resources. All tool calls
  require approval. Learn more in the MCP documentation.
  ❯ [✔] clickup
    [✔] coralogix
  ↓ [✔] beta
       Enable selected
  space to select · esc to reject all
"""
AGY_TRUST = """Accessing workspace:
/private/tmp/trustprobe
Do you trust the contents of this project?
Antigravity CLI requires permission to read, edit, and execute files here.
> Yes, I trust this folder
  No, exit
  ↑/↓ Navigate · enter Confirm
"""


class StartupModals(unittest.TestCase):
    def test_known_startup_modals_are_read_off_the_screen(self):
        self.assertEqual(rex_agents.screen_modal(CODEX_HOOKS), ("codex", "Hooks need review"))
        self.assertEqual(rex_agents.screen_modal(CLAUDE_TRUST), ("claude-code", "trust this folder"))
        self.assertEqual(rex_agents.screen_modal(AGY_TRUST), ("antigravity", "trust this folder"))
        self.assertEqual(rex_agents.screen_modal(CLAUDE_MCP), ("claude-code", "enable MCP servers"))

    def test_text_quoting_a_modal_is_not_a_modal(self):
        quoted = "⏺ Codex stops at Hooks need review until you pick Trust all and continue.\n› \n"
        self.assertIsNone(rex_agents.screen_modal(quoted))
        scrolled = CODEX_HOOKS + "\n".join(f"line {i}" for i in range(40))  # answered long ago, off the bottom
        self.assertIsNone(rex_agents.screen_modal(scrolled))

    def test_codex_hook_review_sub_record_reads_as_blocked(self):
        # What Codex 0.174 reports while "Hooks need review" is up: no root record, one blocked sub-record.
        records = [{"id": "startup/hooks", "state": "blocked", "kind": "permission", "app": "codex"}]
        with patch.object(rex_agents, "status_records", return_value=records), \
             patch.object(rex_agents, "capture", return_value=CODEX_HOOKS):
            status = rex_agents.agent_status(BLOCK)
        self.assertEqual((status["state"], status["app"], status["kind"], status["msg"]),
                         ("blocked", "codex", "permission", "Hooks need review"))
        with patch.object(rex_agents, "status_records", return_value=records), \
             patch.object(rex_agents, "capture") as capture:
            self.assertEqual(rex_agents.agent_status(BLOCK, screen=False)["msg"], "Hooks need review")
            capture.assert_not_called()

    def test_working_agent_screen_is_never_captured(self):
        with patch.object(rex_agents, "status_records", return_value=[{"state": "working", "app": "codex"}]), \
             patch.object(rex_agents, "capture") as capture:
            self.assertEqual(rex_agents.agent_status(BLOCK)["state"], "working")
            capture.assert_not_called()

    def test_wait_reports_codex_hook_review_instead_of_no_status_timeout(self):
        wait = load("rex-wait")
        blocked = {"state": "blocked", "app": "codex", "kind": "permission", "msg": "Hooks need review"}
        with patch.object(wait, "snapshot", return_value=blocked), patch.object(wait, "read_turns", return_value=None), \
             patch("builtins.print") as output:
            wait.wait_for_stop(BLOCK, None, False, None)
        output.assert_called_once_with(f"{BLOCK} blocked (codex, permission: Hooks need review)")

    def test_wait_next_on_a_blocked_child_waits_for_the_next_change(self):
        wait = load("rex-wait")
        trust = {"state": "blocked", "app": "claude-code", "kind": "permission", "msg": "trust this folder",
                 "updated_at": "1"}
        later = [dict(trust, updated_at="2"), {"state": "working"}, dict(trust, updated_at="3")]

        def follow(block, proc, on_record, deadline=None, screen=True):
            return any(on_record(record) for record in later)

        with patch.object(wait, "snapshot", return_value=trust), patch.object(wait, "read_turns", return_value=None), \
             patch.object(wait, "follow", side_effect=follow), patch("builtins.print") as output:
            wait.wait_for_stop(BLOCK, None, True, None)
        # The re-report of the same prompt (updated_at "2") is skipped; the prompt that comes back after work is not.
        output.assert_called_once_with(f"{BLOCK} blocked (claude-code, permission: trust this folder)")
        with patch.object(wait, "snapshot", return_value=trust), patch.object(wait, "read_turns", return_value=None), \
             patch.object(wait, "follow", return_value=False), patch("builtins.print") as output:
            with self.assertRaises(SystemExit) as exit_:
                wait.wait_for_stop(BLOCK, None, True, time.monotonic())
        self.assertEqual(exit_.exception.code, 1)
        output.assert_called_once_with(f"{BLOCK} timeout (blocked)")


class Watch(unittest.TestCase):
    A, B = "block:aaaaaaaa-0000-0000-0000-000000000001", "block:bbbbbbbb-0000-0000-0000-000000000002"

    def setUp(self):
        self.watch = load("rex-watch")
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.watch.WATCH = temp.name
        self.children_of = self.watch.children_of
        self.watch.POLL = 0
        kids = [{"label": "kid-a", "block": self.A, "started": rex_agents.now_ms()},
                {"label": "kid-b", "block": self.B, "started": rex_agents.now_ms()}]
        isolated.enter(self, patch.object(self.watch, "children_of", return_value=kids))

    def states(self, rounds):
        """child_state answers, one dict {block: state} per round of reads."""
        answers = iter(rounds)
        current = {}

        def child_state(block):
            if block == self.A:
                current.update(next(answers, current))
            state = current[block]
            if state in ("blocked", "error"):
                return state, ["codex", "permission 1a2b3c4d"], [state, "permission", "1a2b3c4d"]
            if state == "done":
                return "done", ["claude-code", "turn 1"], ["done", 1]
            return state, ["codex"], [state]
        return patch.object(self.watch, "child_state", side_effect=child_state)

    def run_watch(self, once=False):
        with patch("builtins.print") as output:
            self.watch.watch("block:parent", once, None)
        return [c.args[0] for c in output.call_args_list]

    def test_stream_reports_each_change_once_and_ends_when_all_stopped(self):
        rounds = [{self.A: "working", self.B: "blocked"}] + [{}] * 5 + [{self.B: "working"}, {self.A: "done"},
                  {self.B: "gone"}]
        with self.states(rounds):
            lines = self.run_watch()
        self.assertEqual(lines, [
            "kid-b [000002] blocked (codex, permission 1a2b3c4d)",  # once, though it stayed blocked 6 rounds
            "kid-b [000002] working (codex, resumed)",
            "kid-a [000001] done (claude-code, turn 1)",
            "kid-b [000002] gone (codex)",
            "all 2 children stopped",
        ])

    def test_once_remembers_what_it_reported_so_a_loop_never_repeats_a_line(self):
        with self.states([{self.A: "working", self.B: "blocked"}]):
            self.assertEqual(self.run_watch(once=True), ["kid-b [000002] blocked (codex, permission 1a2b3c4d)"])
        # The loop's next call: B still blocked, so nothing until A's turn ends.
        with self.states([{self.A: "working", self.B: "blocked"}, {}, {}, {self.A: "done"}]):
            self.assertEqual(self.run_watch(once=True), ["kid-a [000001] done (claude-code, turn 1)"])

    def test_unknown_option_is_refused_instead_of_read_as_the_parent(self):
        with patch.object(sys, "argv", ["rex-watch", "--approve"]), patch("sys.stderr") as err, \
             self.assertRaises(SystemExit) as stop:
            self.watch.main()
        self.assertIn("--wait-shells", str(stop.exception))
        self.assertIn("unknown option --approve", "".join(c.args[0] for c in err.write.call_args_list))

    def test_wait_shells_keeps_a_child_with_background_shells_from_counting_as_stopped(self):
        shells = ["claude-code", "turn 1", "waiting: 1 shell still running"]
        answers = iter([("idle", shells, ["done", 1])] * 3 + [("gone", ["exit 0"], ["gone"])])
        kids = [{"label": "kid-a", "block": self.A, "started": rex_agents.now_ms()}]
        with patch.object(self.watch, "children_of", return_value=kids), \
             patch.object(self.watch, "child_state", side_effect=lambda block: next(answers)), \
             patch("builtins.print") as output:
            self.watch.watch("block:parent", False, None, wait_shells=True)
        self.assertEqual([c.args[0] for c in output.call_args_list], [
            "kid-a [000001] idle (claude-code, turn 1, waiting: 1 shell still running)",
            "kid-a [000001] gone (exit 0)",
            "all 1 children stopped",
        ])

    def test_child_gone_before_the_watch_started_is_left_out(self):
        old = [{"label": "old", "block": self.A, "started": 1}, {"label": "new", "block": self.B,
                                                                   "started": rex_agents.now_ms()}]
        with patch.object(self.watch, "children_of", return_value=old), \
             self.states([{self.A: "gone", self.B: "done"}]):
            self.assertEqual(self.run_watch(), ["new [000002] done (claude-code, turn 1)", "all 2 children stopped"])

    def test_a_listed_view_that_is_no_agent_is_not_watched(self):
        kids = [{"label": "kid", "block": self.A}, {"label": "view", "block": self.B, "watch": False}]
        with patch.object(self.watch, "read_children", return_value={"block:parent": {"children": kids}}):
            self.assertEqual(self.children_of("block:parent"), kids[:1])

    def test_status_messages_never_reach_the_output_or_the_dedupe_memory(self):
        secret = "request failed: Authorization: Bearer sk-live-123"
        blocked = {"state": "blocked", "app": "claude-code", "kind": "error", "msg": secret}
        for record in (blocked, {**blocked, "state": "error"}):
            with patch.object(self.watch, "process_status", return_value={}), \
                 patch.object(self.watch, "agent_status", return_value=record):
                state, parts, signature = self.watch.child_state(self.A)
            self.assertEqual(state, record["state"])
            self.assertNotIn("sk-live", json.dumps([parts, signature]))
            self.assertEqual(parts[:2], ["claude-code", "error " + self.watch.digest(secret)])
        self.assertNotEqual(self.watch.digest(secret), self.watch.digest(secret + "!"))
        with patch.object(self.watch, "process_status", return_value={}), \
             patch.object(self.watch, "agent_status", return_value={"state": "working", "app": "claude-code",
                                                                    "msg": "1 shell still running"}), \
             patch.object(self.watch, "read_turns", return_value=None):
            self.assertEqual(self.watch.child_state(self.A)[1], ["claude-code", "1 shell still running"])
        with patch.object(self.watch, "process_status", return_value={}), \
             patch.object(self.watch, "agent_status", return_value=blocked):
            lines = self.run_watch(once=True)
        self.assertEqual(len(lines), 2)
        remembered = "".join(open(os.path.join(self.watch.WATCH, name)).read() for name in os.listdir(self.watch.WATCH))
        self.assertNotIn("sk-live", "\n".join(lines) + remembered)
        self.assertIn(self.watch.digest(secret), remembered)

    def test_idle_after_work_is_a_turn_end_but_the_startup_idle_is_not(self):
        # agy is left `idle` (never `done`) by a declined prompt or an interrupt: the parent must still hear about it.
        self.watch.ACTIVE.clear()
        records = iter([{"state": "idle", "app": "antigravity"}, {"state": "working", "app": "antigravity"},
                        {"state": "idle", "app": "antigravity", "updated_at": "t"}])
        with patch.object(self.watch, "process_status", return_value={}), \
             patch.object(self.watch, "agent_status", side_effect=lambda *a, **k: next(records)), \
             patch.object(self.watch, "read_turns", return_value=None):
            self.assertEqual(self.watch.child_state(self.A)[0], "working")  # startup idle: not ended
            self.assertEqual(self.watch.child_state(self.A)[0], "working")
            self.assertEqual(self.watch.child_state(self.A)[0], "idle")


if __name__ == "__main__":
    unittest.main()
