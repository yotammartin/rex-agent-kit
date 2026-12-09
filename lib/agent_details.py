"""Model, effort and estimated cost of a child agent, for the sub-agents panel.

Costs are list-price estimates from token counts, never billing figures:
- Claude: the conversation transcript's per-message usage (each API message counted once).
- Codex: the rollout's cumulative token counters, priced per turn at that turn's model.
- Gemini: every model call's usage in agy's conversation database, summed by lib/agent_usage.py (the status line's
  token counts are the current context, not totals); the model from the status line rex-agent saves.
Prices come from the settings (`prices`, USD per 1M tokens). Results are cached per file (path, size, mtime, prices),
so a panel refreshing every few seconds rereads only what changed, and everything when the prices change.
"""
import glob, json, os, sqlite3

import agent_usage, kit_settings
from rex_agents import LAUNCHES, STATE, safe_name

_cache = {}


def _cached(path, compute):
    try:
        stat = os.stat(path)
    except OSError:
        return None
    key = (path, stat.st_size, stat.st_mtime, kit_settings.prices_signature())
    if _cache.get(path, (None,))[0] != key:
        _cache[path] = (key, compute(path))
    return _cache[path][1]


def latest_session(block, kind):
    """The newest conversation id recorded for this block in launches.jsonl."""
    found = None
    try:
        with open(LAUNCHES, encoding="utf-8") as f:
            for line in f:
                if block not in line:
                    continue
                try:
                    row = json.loads(line)
                except ValueError:
                    continue
                if row.get("terminal") == block and row.get("kind") == kind and row.get("session"):
                    found = row["session"]
    except OSError:
        pass
    return found


def _claude_price(model):
    prices = kit_settings.load()["prices"]["claude"]
    for name in sorted(prices, key=len, reverse=True):
        if (model or "").startswith(name):
            rates = prices[name]
            return rates.get("input", 0), rates.get("output", 0), rates.get("cache_read", 0)
    return None


def _claude_transcript(path):
    seen, total, unpriced, model = set(), 0.0, False, None
    with open(path, encoding="utf-8", errors="replace") as f:
        for line in f:
            if '"usage"' not in line:
                continue
            try:
                message = json.loads(line).get("message") or {}
            except ValueError:
                continue
            usage, mid = message.get("usage"), message.get("id")
            if not isinstance(usage, dict) or mid in seen:
                continue
            seen.add(mid)
            model = message.get("model") or model
            price = _claude_price(message.get("model"))
            if not price:
                unpriced = True
                continue
            rate_in, rate_out, rate_read = price
            creation = usage.get("cache_creation") or {}
            write_1h = creation.get("ephemeral_1h_input_tokens", 0)
            write_5m = usage.get("cache_creation_input_tokens", 0) - write_1h
            total += (usage.get("input_tokens", 0) * rate_in + usage.get("output_tokens", 0) * rate_out
                      + usage.get("cache_read_input_tokens", 0) * rate_read
                      + write_5m * rate_in * 1.25 + write_1h * rate_in * 2) / 1e6
    return {"model": model, "cost": total, "partial": unpriced}


def _codex_rollout(path):
    total, unpriced, model, effort, previous = 0.0, False, None, None, {}
    codex_prices = kit_settings.load()["prices"]["codex"]
    with open(path, encoding="utf-8", errors="replace") as f:
        for line in f:
            try:
                message = json.loads(line)
            except ValueError:
                continue
            payload = message.get("payload") or {}
            if message.get("type") == "turn_context":
                model, effort = payload.get("model") or model, payload.get("effort") or effort
            usage = (payload.get("info") or {}).get("total_token_usage") if payload.get("type") == "token_count" else None
            if not usage:
                continue
            keys = ("input_tokens", "cached_input_tokens", "cache_write_input_tokens", "output_tokens")
            delta = {k: usage.get(k, 0) - previous.get(k, 0) for k in keys}
            previous = usage
            rates = codex_prices.get(model)
            if not rates:
                unpriced = unpriced or any(delta.values())
                continue
            rate_in, rate_cache, rate_write, rate_out = (rates.get(k, 0) for k in
                                                        ("input", "cache_read", "cache_write", "output"))
            fresh = delta["input_tokens"] - delta["cached_input_tokens"] - delta["cache_write_input_tokens"]
            total += (fresh * rate_in + delta["cached_input_tokens"] * rate_cache
                      + delta["cache_write_input_tokens"] * rate_write + delta["output_tokens"] * rate_out) / 1e6
    return {"model": model, "effort": effort, "cost": total, "partial": unpriced}


def _gemini_model(path):
    with open(path, encoding="utf-8") as f:
        status = json.load(f)
    return ((status.get("model") or {}).get("display_name") or "").strip() or None


def _gemini_cost(block):
    """(cost, partial) summed over the conversation's model calls, or (None, True) when it can't be read."""
    session = latest_session(block, "gemini")
    path = agent_usage.agy_database(session) if session else None
    if not path:
        return None, True
    try:  # agy writes through a WAL, so the database file alone may not change
        key = tuple((s.st_size, s.st_mtime) for s in map(os.stat, [path] + [path + "-wal"] * os.path.exists(path + "-wal")))
        key += (kit_settings.prices_signature(),)
    except OSError:
        return None, True
    if _cache.get(path, (None,))[0] != key:
        try:
            _cache[path] = (key, agent_usage.gemini_cost(path))
        except sqlite3.Error:
            return None, True
    found = _cache[path][1]
    return found if found else (None, True)


def flag_value(args, *names):
    """The value of a --flag value / --flag=value (or Codex -c model_reasoning_effort=...) in launch args."""
    for i, arg in enumerate(args or []):
        for name in names:
            if arg == name and i + 1 < len(args):
                return args[i + 1]
            if arg.startswith(name + "="):
                return arg.split("=", 1)[1]
        if arg == "-c" and i + 1 < len(args) and "model_reasoning_effort=" in args[i + 1] and "--effort" in names:
            return args[i + 1].split("=", 1)[1].strip("\"'")
    return None


def details(child):
    """{"model", "effort", "cost", "partial"} for a children.json record; values are None when unknown."""
    kind, block = child.get("kind"), child.get("block")
    found = None
    if kind == "claude":
        session = latest_session(block, "claude")
        paths = [p for home in agent_usage.claude_homes()
                 for p in glob.glob(os.path.expanduser(f"{home}/projects/*/{session}.jsonl"))] if session else []
        found = _cached(max(paths, key=os.path.getmtime), _claude_transcript) if paths else None
    elif kind == "codex":
        session = latest_session(block, "codex")
        paths = glob.glob(os.path.expanduser(
            f"{agent_usage.codex_sessions_folder()}/*/*/*/rollout-*-{session}.jsonl")) if session else []
        found = _cached(paths[0], _codex_rollout) if paths else None
    elif kind == "gemini":
        cost, partial = _gemini_cost(block)
        found = {"model": _cached(os.path.join(STATE, "agy", safe_name(block) + ".status.json"), _gemini_model),
                 "cost": cost, "partial": partial}
    found = dict(found or {})
    found["model"] = found.get("model") or child.get("model")
    found["effort"] = found.get("effort") or child.get("effort")
    found.setdefault("cost", None)
    found.setdefault("partial", False)
    return found
