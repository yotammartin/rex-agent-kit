"""What Agent History keeps about past conversations: a cached summary of each transcript, the pull requests the
conversation created, and the title its Rex tab was given, which Rex forgets when the tab closes."""
import glob, json, os, re
from concurrent.futures import ThreadPoolExecutor

from rex_agents import (CHILD_TAB_PREFIX, DEFAULT_WINDOW_LABEL, LAUNCHES, STATE, Gone, agent_processes,
                        process_status, read_children, rex, state_lock, write_json)

INDEX = os.path.join(STATE, "history-index.json")
TITLES = os.path.join(STATE, "tab-titles.json")
VERSION = 1  # raise it when a summary's fields or how they are read change

PR_URL = r"https://github\.com/(?P<repo>[\w.-]+/[\w.-]+)/pull/(?P<number>\d+)"
BARE_PR_URL = re.compile(rf"^[ \t]*{PR_URL}[ \t]*$", re.M)
HTML_URL = re.compile(rf'"html_url":\s*"{PR_URL}"')
ALREADY_EXISTS = re.compile(r"already exists:\s*\n\s*https://\S+")
ASSIGNMENT = r"""[A-Za-z_]\w*=(?:"[^"\n]*"|'[^'\n]*'|\$\([^)\n]*\)|[^\s;&|"'$]|\$(?!\())*[ \t]+"""
GH = re.compile(rf"(?:^|[;&|({{`]|\bthen\b|\bdo\b)[ \t]*(?:{ASSIGNMENT})*gh[ \t]+(?P<verb>pr[ \t]+create\b|api\b)", re.M)
PULLS = re.compile(r"repos/[^\s/]+/[^\s/]+/pulls(?![/\w?])")
API_WRITES = re.compile(r"\s(?:-f|-F|--field|--raw-field)[ =]*['\"]?title=|\s--input\b|\s(?:-X|--method)[ =]*POST\b")
PRS_HINTS = (b"pr create", b"/pulls", b"create_pull_request")


def may_create(data):
    """A cheap check that skips the transcripts and commands which cannot hold a creating call."""
    return b"pr create" in data or b"create_pull_request" in data or (b"/pulls" in data and b"gh api" in data)


def creates_pr(command):
    """Whether a shell command runs `gh pr create`, or `gh api` in a way that creates a pull request."""
    if "pr create" not in command and "/pulls" not in command:
        return False
    command = command.replace("\\\n", " ")
    for found in GH.finditer(command):
        if found["verb"] != "api":
            return True
        call = re.split(r"[\n;|]|&&", command[found.end():])[0]
        if PULLS.search(call) and API_WRITES.search(call):
            return True
    return False


def created_in(output):
    """[(owner/repo, number)] of the pull requests a creating command's output names."""
    output = ALREADY_EXISTS.sub("", output)
    found = [(m["repo"], int(m["number"])) for m in BARE_PR_URL.finditer(output)]
    if not found:
        first = HTML_URL.search(output)
        found = [(first["repo"], int(first["number"]))] if first else []
    return found


def parse(line):
    try:
        row = json.loads(line)
    except ValueError:
        return {}
    return row if isinstance(row, dict) else {}


def text_of(content):
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "\n".join(part.get("text", "") for part in content if isinstance(part, dict))
    return ""


def claude_prs(data):
    if not may_create(data):
        return []
    asked, found = set(), []
    for line in data.split(b"\n"):
        calls = b'"tool_use"' in line and any(hint in line for hint in PRS_HINTS)
        answers = asked and b'"tool_result"' in line and (b"/pull/" in line)
        if not calls and not answers:
            continue
        content = (parse(line).get("message") or {}).get("content")
        for block in content if isinstance(content, list) else []:
            if block.get("type") == "tool_use":
                command = (block.get("input") or {}).get("command")
                if block.get("name", "").endswith("create_pull_request") or (
                        block.get("name") == "Bash" and isinstance(command, str) and creates_pr(command)):
                    asked.add(block.get("id"))
            elif block.get("type") == "tool_result" and block.get("tool_use_id") in asked:
                found += created_in(text_of(block.get("content")))
    return found


def codex_commands(payload):
    """The shell commands of a Codex tool call: exec_command's arguments, or the `cmd:` strings of a code-mode one."""
    if payload.get("type") == "custom_tool_call":
        quoted = re.findall(r'\bcmd\s*:\s*("(?:[^"\\\n]|\\.)*")', payload.get("input") or "")
        return [command for command in (parse_string(q) for q in quoted) if command]
    arguments = parse(payload.get("arguments") or "")
    command = arguments.get("cmd") or arguments.get("command")
    if isinstance(command, list):
        command = str(command[-1]) if command else ""
    return [command] if isinstance(command, str) else []


def parse_string(quoted):
    try:
        return json.loads(quoted)
    except ValueError:
        return None


def codex_prs(data):
    if not may_create(data):
        return []
    asked, found = set(), []
    for line in data.split(b"\n"):
        if b"_call" not in line:
            continue
        payload = parse(line).get("payload") or {}
        kind = payload.get("type")
        if kind in ("function_call", "custom_tool_call"):
            if any(creates_pr(command) for command in codex_commands(payload)):
                asked.add(payload.get("call_id"))
        elif kind in ("function_call_output", "custom_tool_call_output") and payload.get("call_id") in asked:
            found += created_in(text_of(payload.get("output")))
    return found


def last_value(data, key, row_type=None):
    """The `key` of the last transcript row that has it at its top level."""
    needle, end = f'"{key}":'.encode(), len(data)
    while True:
        at = data.rfind(needle, 0, end)
        if at < 0:
            return None
        start = data.rfind(b"\n", 0, at) + 1
        stop = data.find(b"\n", at)
        row = parse(data[start:stop if stop >= 0 else len(data)])
        if row.get(key) and (row_type is None or row.get("type") == row_type):
            return row[key]
        end = start


def claude_summary(data):
    title = last_value(data, "customTitle") or last_value(data, "aiTitle")
    cwd = last_value(data, "cwd")
    if not title:
        for line in data[:65536].split(b"\n"):
            row = parse(line)
            if row.get("type") == "user" and isinstance((row.get("message") or {}).get("content"), str):
                title = row["message"]["content"]
                cwd = cwd or row.get("cwd")
                break
    return {"title": (title or "").strip()[:120], "cwd": cwd, "headless": b'"entrypoint":"sdk' in data,
            "prs": claude_prs(data)}


class Index:
    """Transcript summaries cached by size and modification time, so only changed transcripts are read again."""

    def __init__(self):
        try:
            with open(INDEX, encoding="utf-8") as f:
                stored = json.load(f)
        except (OSError, ValueError):
            stored = {}
        self.files = stored.get("files", {}) if stored.get("version") == VERSION else {}
        self.changed = False

    def read(self, path, summarize):
        status = os.stat(path)
        stamp = [status.st_mtime_ns, status.st_size]
        cached = self.files.get(path)
        if cached and cached[0] == stamp:
            return cached[1]
        with open(path, "rb") as f:
            summary = summarize(f.read())
        self.files[path] = [stamp, summary]
        self.changed = True
        return summary

    def save(self):
        if self.changed:
            self.files = {path: entry for path, entry in self.files.items() if os.path.exists(path)}
            write_json(INDEX, {"version": VERSION, "files": self.files})


def claude_session_prs(index, path):
    """A Claude conversation's pull requests, its sub-agents' included."""
    found, children = [], os.path.join(path[:-6], "subagents")
    # Most conversations have no sub-agents, and a glob for each of thousands is most of the listing's time.
    nested = sorted(glob.glob(os.path.join(children, "**", "*.jsonl"), recursive=True)) if os.path.isdir(children) else []
    for transcript in [path, *nested]:
        summarize = claude_summary if transcript == path else lambda data: {"prs": claude_prs(data)}
        found += index.read(transcript, summarize)["prs"]
    return unique(found)


def unique(prs):
    return [{"repo": repo, "number": number} for repo, number in dict.fromkeys((r, n) for r, n in prs)]


def tab_titles():
    try:
        with open(TITLES, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def recent_launches():
    """{block: its latest launch record}."""
    recent = {}
    try:
        with open(LAUNCHES, encoding="utf-8") as f:
            for line in f:
                row = parse(line)
                if row.get("terminal"):
                    recent[row["terminal"]] = row
    except FileNotFoundError:
        pass
    return recent


def window_blocks(window):
    return [block["block_id"] for layer in window.get("layers") or [] for block in layer.get("blocks") or []]


def session_windows(session):
    try:
        return json.loads(rex("window", "ls", "-s", session, "--json")).get("windows") or []
    except Gone:
        return []


def running_kinds(block):
    """The agents running in the block now, so a later rename of a tab is not given to a conversation that left it."""
    try:
        return {kind for kind, _ in agent_processes(process_status(block))}
    except Gone:
        return set()


def record_tab_titles(window_id=None):
    """Stores the title of each named tab (or of one) under the conversation running in it. A tab Rex names itself
    ("Window 1a2b3c4d") has no title to keep. A sub-agent shown beside its parent does not take the parent's title."""
    launches = recent_launches()
    children = {child.get("block") for entry in read_children().values() for child in entry.get("children", [])}
    sessions = json.loads(rex("session", "ls", "--json")).get("sessions") or []
    with ThreadPoolExecutor() as pool:  # each question to Rex is its own process: ask them together
        named = []
        for windows in pool.map(session_windows, [session["session_id"] for session in sessions]):
            for window in windows:
                label = window.get("label") or ""
                title = label.removeprefix(CHILD_TAB_PREFIX).strip()
                if (window_id and window["window_id"] != window_id) or not title or DEFAULT_WINDOW_LABEL.match(title):
                    continue
                for block in window_blocks(window):
                    launch = launches.get(block) or {}
                    if launch.get("session") and (block in children) == label.startswith(CHILD_TAB_PREFIX):
                        named.append((block, launch, title))
        running = pool.map(running_kinds, [block for block, _, _ in named])
        titles = {f"{launch['kind']}:{launch['session']}": title
                  for (_, launch, title), kinds in zip(named, running) if launch.get("kind") in kinds}
    if not titles:
        return
    with state_lock(TITLES):
        stored = tab_titles()
        if any(stored.get(key) != title for key, title in titles.items()):
            write_json(TITLES, {**stored, **titles})
