"""An agent's current context size, model and token cost, read from the agent's own files (no API calls).

Used by rex-agent (Gemini status line), rex-context and lib/agent_details.py. Sources:
- Claude: the conversation transcript. The current context is the last main-chain (isSidechain false) assistant
  message's input + cache read + cache write tokens, which equals the status line's context_window.total_input_tokens.
  Subagents write their own transcripts (<session>/subagents/) and are never counted.
- Codex: the rollout's last token_count event: info.last_token_usage.input_tokens (Codex's "N used") and
  info.model_context_window. total_token_usage is cumulative, not context.
- Gemini (agy): the conversation database ~/.gemini/antigravity-cli/conversations/<id>.db, table gen_metadata, one
  protobuf row per model call. Its context field equals the status line's context_window.total_input_tokens.
"""
import calendar, glob, json, os, re, sqlite3, time
from contextlib import closing

import kit_settings

AGY_CONVERSATIONS = "~/.gemini/antigravity-cli/conversations"

# Claude models whose window is 200K; every other current model has 1M (a "[1m]" suffix always means 1M).
CLAUDE_200K = ("claude-haiku-4", "claude-sonnet-4-5", "claude-sonnet-4-2", "claude-opus-4-1", "claude-opus-4-2", "claude-3")
GEMINI_WINDOW = 1048576  # agy's context_window_size for Gemini 4 models


def claude_homes():
    return [os.environ.get("CLAUDE_CONFIG_DIR") or "~/.claude"]


def codex_sessions_folder():
    return os.path.join(os.environ.get("CODEX_HOME") or "~/.codex", "sessions")


def latest_launch(terminal):
    """(kind, conversation id) recorded last for a Rex block ID, else (None, None).
    The kind comes from the newest row; the conversation from the newest row of that kind that names one."""
    rows = []
    try:
        with open(os.path.join(kit_settings.state_dir(), "launches.jsonl"), encoding="utf-8") as f:
            for line in f:
                if terminal not in line:
                    continue
                try:
                    row = json.loads(line)
                except ValueError:
                    continue
                if isinstance(row, dict) and row.get("terminal") == terminal:
                    rows.append(row)
    except OSError:
        pass
    if not rows:
        return None, None
    kind = rows[-1].get("kind")
    session = next((r["session"] for r in reversed(rows) if r.get("kind") == kind and r.get("session")), None)
    return kind, session


def newest(paths):
    paths = [p for p in paths if os.path.isfile(p)]
    return max(paths, key=os.path.getmtime) if paths else None


def claude_transcript(session):
    return newest([p for home in claude_homes() for p in glob.glob(os.path.expanduser(f"{home}/projects/*/{session}.jsonl"))])


def claude_window(model):
    model = model or ""
    if "[1m]" in model:
        return 1_000_000
    return 200_000 if model.startswith(CLAUDE_200K) else 1_000_000


def iso_seconds(stamp):
    """Epoch seconds for an ISO 8601 UTC timestamp ("2026-12-05T21:42:00.123Z"), else None."""
    try:
        base = (stamp or "").rstrip("Z").split(".")[0]
        return calendar.timegm(time.strptime(base, "%Y-%m-%dT%H:%M:%S"))
    except ValueError:
        return None


def claude_context(path):
    """{"model", "tokens", "window", "at"} from the transcript's last main-chain API call, or None before the first."""
    last = None
    with open(path, encoding="utf-8", errors="replace") as f:
        for line in f:
            if '"usage"' not in line or '"assistant"' not in line:
                continue
            try:
                entry = json.loads(line)
            except ValueError:
                continue
            message = entry.get("message") or {}
            usage = message.get("usage")
            if entry.get("type") != "assistant" or entry.get("isSidechain") or not isinstance(usage, dict):
                continue
            if message.get("model") == "<synthetic>":  # a local error/notice, not an API call
                continue
            last = (usage, message.get("model"), entry.get("timestamp"))
    if not last:
        return None
    usage, model, stamp = last
    tokens = sum(usage.get(k) or 0 for k in ("input_tokens", "cache_read_input_tokens", "cache_creation_input_tokens"))
    return {"model": model, "tokens": tokens, "window": claude_window(model), "at": iso_seconds(stamp)}


def codex_rollout(session):
    return newest(glob.glob(os.path.expanduser(f"{codex_sessions_folder()}/*/*/*/rollout-*-{session}.jsonl")))


def codex_context(path):
    """{"model", "effort", "tokens", "window", "at"} from the rollout's last token_count, or None before the first."""
    model = effort = last = None
    with open(path, encoding="utf-8", errors="replace") as f:
        for line in f:
            if '"turn_context"' not in line and '"token_count"' not in line:
                continue
            try:
                entry = json.loads(line)
            except ValueError:
                continue
            payload = entry.get("payload") or {}
            if entry.get("type") == "turn_context":
                model, effort = payload.get("model") or model, payload.get("effort") or effort
            elif payload.get("type") == "token_count" and (payload.get("info") or {}).get("last_token_usage"):
                last = (payload["info"], entry.get("timestamp"), model, effort)
    if not last:
        return None
    info, stamp, model, effort = last
    return {"model": model, "effort": effort, "tokens": info["last_token_usage"].get("input_tokens") or 0,
            "window": info.get("model_context_window"), "at": iso_seconds(stamp)}


# --- agy's conversation database: a minimal protobuf reader (no schema; field numbers found by inspection) ---

def _varint(data, i):
    result = shift = 0
    while True:
        byte = data[i]
        i += 1
        result |= (byte & 0x7F) << shift
        shift += 7
        if byte < 0x80:
            return result, i


def pb_fields(data):
    """[(field number, value)] of one protobuf message (ints for varints, bytes for length-delimited), or None when
    data doesn't parse as one."""
    out, i = [], 0
    try:
        while i < len(data):
            key, i = _varint(data, i)
            field, wire = key >> 3, key & 7
            if field == 0:
                return None
            if wire == 0:
                value, i = _varint(data, i)
            elif wire == 1:
                value, i = data[i:i + 8], i + 8
            elif wire == 5:
                value, i = data[i:i + 4], i + 4
            elif wire == 2:
                length, i = _varint(data, i)
                if i + length > len(data):
                    return None
                value, i = data[i:i + length], i + length
            else:
                return None
            out.append((field, value))
    except IndexError:
        return None
    return out


def pb_get(data, path, default=None):
    """The first value at a field path such as (1, 4, 2), else default."""
    current = [data]
    for number in path:
        current = [v for c in current if isinstance(c, bytes) for f, v in (pb_fields(c) or []) if f == number]
    return current[0] if current else default


def agy_database(conversation):
    path = os.path.expanduser(f"{AGY_CONVERSATIONS}/{conversation}.db")
    return path if os.path.isfile(path) else None


def _agy_rows(path, query):
    with closing(sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=2)) as db:
        return db.execute(query).fetchall()


def agy_calls(path):
    """One dict per model call, oldest first: model display name, new (uncached) input, cached input, output
    (thinking included) and the context agy reports after the call."""
    calls = []
    for (data,) in _agy_rows(path, "SELECT data FROM gen_metadata ORDER BY idx"):
        name = pb_get(data, (1, 21), b"")
        calls.append({"model": name.decode(errors="replace") if isinstance(name, bytes) else None,
                      "input": pb_get(data, (1, 4, 2), 0), "cached": pb_get(data, (1, 4, 5), 0),
                      "output": pb_get(data, (1, 4, 3), 0), "context": pb_get(data, (1, 9, 10, 1), 0)})
    return calls


def agy_last_step(path):
    """Epoch seconds of the conversation's newest step event (steps.metadata field 1 = created, 8 = ended)."""
    newest_at = None
    for (meta,) in _agy_rows(path, "SELECT metadata FROM steps ORDER BY idx DESC LIMIT 4"):
        for field in (1, 8):
            seconds = pb_get(meta or b"", (field, 1))
            if isinstance(seconds, int) and (newest_at is None or seconds > newest_at):
                newest_at = seconds
    return newest_at


def gemini_context(path):
    """{"model", "tokens", "window", "at"} from the last model call, or None before the first."""
    calls = agy_calls(path)
    if not calls:
        return None
    last = calls[-1]
    return {"model": last["model"], "tokens": last["context"], "window": GEMINI_WINDOW,
            "at": agy_last_step(path) or os.path.getmtime(path)}


def gemini_price(display_name):
    """(input, cached input, output) USD per 1M tokens from the settings' `prices.gemini`, else None."""
    rates = kit_settings.load()["prices"]["gemini"].get(re.sub(r"\s*\(.*\)$", "", display_name or "").strip().lower())
    return (rates.get("input", 0), rates.get("cache_read", 0), rates.get("output", 0)) if rates else None


def gemini_cost(path):
    """(USD, partial) at list price, summed over every model call of the conversation: new input, cached input and
    output each at its own rate. partial is True when some call's model has no known price. None without calls."""
    calls = agy_calls(path)
    if not calls:
        return None
    total, partial = 0.0, False
    for call in calls:
        price = gemini_price(call["model"])
        if not price:
            partial = True
            continue
        total += (call["input"] * price[0] + call["cached"] * price[1] + call["output"] * price[2]) / 1e6
    return total, partial


# --- formatting ---

def human(n):
    if n >= 1e6:
        return f"{n / 1e6:.1f}M"
    if n >= 1e4:
        return f"{round(n / 1e3)}k"
    if n >= 1e3:
        return f"{n / 1e3:.1f}k"
    return str(int(n))


def context_text(tokens, window):
    """"context 312k / 1.0M (30%)", or "context 312k" when the window is unknown."""
    if not window:
        return f"context {human(tokens)}"
    return f"context {human(tokens)} / {human(window)} ({round(100 * tokens / window)}%)"


def agy_statusline_text(status):
    """The context item for agy's status line (its default line has none), from its status JSON."""
    usage = (status.get("context_window") if isinstance(status, dict) else None) or {}
    tokens = usage.get("total_input_tokens")
    if not isinstance(tokens, int) or not tokens:
        return ""
    return context_text(tokens, usage.get("context_window_size"))


def read_context(kind, session):
    """{"model", "effort"?, "tokens", "window", "at", "source"} for a recorded conversation, or a dict with only
    "source" (possibly None) when the agent has made no model call yet."""
    if not session:
        return {"source": None}
    if kind == "claude":
        path, read = claude_transcript(session), claude_context
    elif kind == "codex":
        path, read = codex_rollout(session), codex_context
    elif kind == "gemini":
        path, read = agy_database(session), gemini_context
    else:
        raise ValueError(f"unknown agent kind {kind!r}")
    found = read(path) if path else None
    return dict(found or {}, source=path)
