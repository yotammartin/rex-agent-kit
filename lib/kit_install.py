"""rex-agent-kit install | uninstall | doctor | publish. Every write is planned read-only first, journaled, then made."""
import argparse
import json
import os
from pathlib import Path
import re
import shutil
import sys

import kit_env
import kit_settings
from kit_install_env import FEATURES, LABEL, MARKDOWN_BUNDLE_ID, Env, Fail, Journal, Lock, atomic_write, default_handler
from kit_install_env import handler_tool, observe, read_raw, remove_dirs
from kit_install_env import run, secret_env_keys
from kit_install_features import PLANNERS, Item, find_rex, launchctl, read_settings, remove_hook


def say(args, text):
    print(text, file=sys.stderr if getattr(args, "json", False) else sys.stdout)


def emit(items):
    print(json.dumps([item.public() for item in items], indent=2))


def show(args, items):
    for item in items:
        say(args, f"  [{item.status}] {item.feature}: {item.action} {item.path}")
        for line in (item.detail or "").splitlines()[:8]:
            say(args, f"      {line}")
        if item.next:
            say(args, f"      next: {item.next}")


def plan_install(env, journal, features):
    items = []
    for feature in features:
        for item in PLANNERS[feature](env, journal):
            if item.key and journal.stuck(item.key, env):
                item.status, item.op, item.prepare = "conflict", None, None
                item.next = "an interrupted install left this in an unexpected state; fix or remove it by hand, then rerun"
            items.append(item)
    return items


def parse_features(only):
    if only is None:
        return list(FEATURES)
    names = [name for name in only.split(",") if name]
    unknown = [name for name in names if name not in FEATURES]
    if unknown or not names:
        print(f"rex-agent-kit: {'unknown feature ' + ','.join(unknown) if unknown else '--only is empty'}; "
              f"choose from {', '.join(FEATURES)}", file=sys.stderr)
        raise SystemExit(2)
    return [name for name in FEATURES if name in names]


def confirm_features(args, items, question):
    chosen = []
    for feature in dict.fromkeys(item.feature for item in items):
        group = [item for item in items if item.feature == feature]
        show(args, group)
        if any(item.status == "will-change" for item in group):
            if input(f"{question} {feature}? [y/N] ").strip().lower() in ("y", "yes"):
                chosen.append(feature)
    return chosen


SUGGESTED = {"claude": {"model": "opus", "effort": "medium"}}
CHOICE = re.compile(r"[A-Za-z0-9._:/ ()\[\]-]*")


def ask_value(label, suggested):
    hint = f" [{suggested}, `-` for the agent's own]" if suggested else " [the agent's own]"
    while True:
        answer = input(f"{label}{hint}: ").strip()
        if answer == "-":
            return ""
        if CHOICE.fullmatch(answer):
            return answer or suggested
        print("letters, digits, spaces and . _ : / ( ) [ ] - only")


def ask_agents():
    """The model and effort to start each installed agent with; empty leaves the agent's own default."""
    choices = {}
    for kind in kit_env.AGENT_COMMANDS:
        try:
            kit_env.agent_binary(kind)
        except kit_env.MissingExecutable:
            continue
        suggested = SUGGESTED.get(kind, {})
        choices[kind] = {name: ask_value(f"{kind} {name}", suggested.get(name, "")) for name in ("model", "effort")}
    return choices


def execute(env, journal, item):
    entry = dict(item.entry, status="pending")
    old = journal.get(entry["key"])
    if old and observe(old, env) == "after":
        entry["prev"] = {k: v for k, v in old.items() if k != "prev"}
    journal.put(entry)
    journal.save()
    item.op()
    entry["status"] = "done"
    entry.pop("prev", None)
    journal.save()


def apply_install(env, features):
    with Lock(env):
        journal = Journal(env)
        journal.reconcile(env, features)
        items = plan_install(env, journal, features)
        blocked = [item for item in items if item.status == "conflict"]
        if blocked:
            raise Fail("changed since the plan was shown; conflict at " + ", ".join(i.path for i in blocked))
        todo = [item for item in items if item.status == "will-change" and item.op]
        try:
            for item in todo:
                if item.prepare:
                    item.prepare()
            for item in todo:
                execute(env, journal, item)
        except Fail as error:
            raise Fail(f"{error}; rerun `rex-agent-kit install --only={','.join(features)}` to resume") from None


def cmd_install(args, env):
    if args.yes and args.only is None:
        print("rex-agent-kit: --yes needs --only=<features>, so unattended runs name what they change", file=sys.stderr)
        return 2
    features = parse_features(args.only)
    items = plan_install(env, Journal(env), features)
    if args.plan:
        emit(items)
        return 0
    if not args.yes and not sys.stdin.isatty():
        emit(items)
        print("rex-agent-kit: not a terminal; pass --yes --only=<features> to apply this plan", file=sys.stderr)
        return 2
    if args.yes:
        conflicts = [item for item in items if item.status == "conflict"]
        if conflicts:
            show(args, conflicts)
            raise Fail("conflicts found; nothing was changed")
        chosen = [f for f in features if any(i.feature == f and i.status == "will-change" for i in items)]
    else:
        chosen = confirm_features(args, items, "Install")
        if "init" in chosen and not env.options_path.exists():
            env.agent_choices = ask_agents()
    if chosen or (args.yes and Journal(env).pending(features)):
        apply_install(env, features if args.yes else chosen)
    final = plan_install(env, Journal(env), features)
    emit(final) if args.json else show(args, [i for i in final if i.feature in chosen])
    return 1 if any(i.status == "conflict" for i in final) else 0


def remove_block(entry, env):
    path = Path(entry["path"])
    text = read_raw(path)
    exact = text.count(entry["inserted"]) == 1
    new = text.replace(entry["inserted"] if exact else entry["block"], "", 1)
    env.backup(path)
    if entry["created"] and not new.strip():
        path.unlink()
    else:
        atomic_write(path, new.encode())
    kit_settings.invalidate()


def remove_handler(entry, env):
    """Give Markdown back to the app that was the default before install, unless the default is no longer this app
    (checked just before the change; exit 3 means the previous app is gone). The app is unregistered either way."""
    app, failure = Path(entry["path"]), None
    try:
        tool = handler_tool(env, build=True)
        if default_handler(env) == MARKDOWN_BUNDLE_ID and entry["previous"]:
            result = run([str(tool), "--set-default", entry["previous"]])
            if result is None or result.returncode not in (0, 3):
                failure = (f"could not make {entry['previous']} the default Markdown app again: "
                           + ((result.stderr or result.stdout).strip() if result else "the handler helper did not run"))
    except Fail as error:
        failure = str(error)
    run([env.lsregister, "-u", str(app)])
    if failure:
        raise Fail(failure)


REMOVERS = {"handler": remove_handler, "block": remove_block, "hook": remove_hook,
            "job": lambda entry, env: launchctl("bootout", f"gui/{os.getuid()}/{LABEL}"),
            "link": lambda entry, env: os.unlink(entry["path"]),
            "file": lambda entry, env: os.unlink(entry["path"]),
            "tree": lambda entry, env: shutil.rmtree(entry["path"])}


def plan_uninstall(env, journal):
    items = []
    for entry in reversed(journal.entries):
        state = observe(entry, env)
        item = Item(entry["feature"], "remove-" + entry["kind"], entry["path"], entry.get("event", ""), "will-change",
                    key=entry["key"], entry=entry, op=lambda e=entry: REMOVERS[e["kind"]](e, env))
        if state == "before":
            item.status = "already-done"
            if entry["kind"] != "handler":
                item.op = None
        elif entry["kind"] == "hook" and secret_env_keys(read_settings(Path(entry["path"]))[0]):
            item.status, item.op = "conflict", None
            item.next = (f"{entry['path']} now keeps credentials in its env block, so the kit leaves it alone; remove "
                         "its handlers by hand (and move the credentials to your shell environment or the Keychain)")
        elif state == "other" and entry["kind"] == "handler":
            item.next = "kept: the default Markdown app was changed since install; only the app is unregistered"
        elif state == "other" and entry.get("keep_edited"):
            item.status, item.op, item.next = "satisfied-by-user", None, "kept: you edited it since install"
        elif state == "other":
            item.status, item.op = "conflict", None
            item.next = "changed since install, so it was left alone; undo it by hand, then rerun uninstall"
        items.append(item)
    return items


def cmd_uninstall(args, env):
    items = plan_uninstall(env, Journal(env))
    if args.plan:
        emit(items)
        return 0
    if not items:
        print("rex-agent-kit: nothing recorded to uninstall")
        return 0
    if args.yes:
        chosen = list(dict.fromkeys(item.feature for item in items))
    elif sys.stdin.isatty():
        chosen = confirm_features(args, items, "Remove")
    else:
        emit(items)
        print("rex-agent-kit: not a terminal; pass --yes to apply this plan", file=sys.stderr)
        return 2
    if not chosen:
        return 0
    with Lock(env):
        journal = Journal(env)
        journal.reconcile(env, chosen)
        for item in plan_uninstall(env, journal):
            if item.feature in chosen and item.status != "conflict":
                if item.op:
                    item.op()
                remove_dirs(item.entry.get("created_dirs"))
                journal.drop(item.key)
    final = plan_uninstall(env, Journal(env))
    show(args, [i for i in final if i.status == "conflict"])
    return 1 if any(i.status == "conflict" for i in final) else 0


def cmd_publish(env):
    rex = find_rex()
    if rex is None:
        print("rex-agent-kit: the rex command was not found\nfix: install Rex or set $REX_CLI (`rex-agent-kit doctor`)",
              file=sys.stderr)
        return 1
    result = run([rex, "--autostart=false", "do", "kit_publish_settings"])
    if result is not None and result.returncode == 0:
        print("published the active config's settings")
        return 0
    print("rex-agent-kit: the kit_publish_settings action did not run: "
          + ((result.stderr or result.stdout).strip() if result else "rex did not start"), file=sys.stderr)
    print("fix: add the loader block with `rex-agent-kit install --only=init` if it is missing, then "
          "`rex config reload`, then rerun `rex-agent-kit publish`", file=sys.stderr)
    return 1


def main(argv=None):
    parser = argparse.ArgumentParser(prog="rex-agent-kit", description="Install, check and remove the kit's changes "
                                     "outside its checkout. Nothing is changed without --yes or an answer of y.")
    sub = parser.add_subparsers(dest="command", required=True)
    install = sub.add_parser("install", help="add the chosen features")
    install.add_argument("--plan", action="store_true", help="print the changes as JSON and write nothing")
    install.add_argument("--yes", action="store_true", help="apply without asking; needs --only")
    install.add_argument("--only", help="comma-separated features: " + ", ".join(FEATURES))
    install.add_argument("--json", action="store_true", help="print the result as JSON")
    uninstall = sub.add_parser("uninstall", help="remove exactly what install recorded")
    uninstall.add_argument("--plan", action="store_true", help="print the changes as JSON and write nothing")
    uninstall.add_argument("--yes", action="store_true", help="apply without asking")
    doctor = sub.add_parser("doctor", help="check the setup and say how to fix each problem")
    doctor.add_argument("--json", action="store_true")
    doctor.add_argument("--check-config", action="store_true",
                        help="also run `rex config check`, which loads your init.lua and anything it does on load")
    sub.add_parser("publish", help="publish the active config's settings (`rex do kit_publish_settings`)")
    args = parser.parse_args(argv)
    env = Env()
    try:
        if args.command == "publish":
            return cmd_publish(env)
        if args.command == "doctor":
            from kit_install_doctor import cmd_doctor
            return cmd_doctor(args, env)
        return {"install": cmd_install, "uninstall": cmd_uninstall}[args.command](args, env)
    except Fail as error:
        print(f"rex-agent-kit: {error}", file=sys.stderr)
        return 1
    finally:
        env.cleanup()
