"""Reads an agent's input line off a styled terminal screen, so rex-send never submits over a person's draft.

Claude and Codex draw suggestions and hints dim, and agy draws its placeholder gray, so plain text can't tell a draft
from a hint: typed_after_prompt() keeps only the text after the prompt character that is neither dim nor gray.
"""
import re

# Claude, Codex, Antigravity (agy). The last prompt line on screen is the input box: agy also echoes past turns as "> ...".
PROMPTS = ("❯", "›", ">")
SGR = re.compile(r"\x1b\[([0-9;:]*)m")
OTHER_ESCAPE = re.compile(r"\x1b(\[[0-9;:?]*[A-Za-ln-z@`]|\][^\x07\x1b]*(\x07|\x1b\\)|[()][A-Za-z0-9]|[=>78])")


def sgr_hint(params, state):
    """state is (dim, gray). Claude and Codex draw hints dim; agy draws its placeholder ("Accept-edits mode: ...")
    in gray (38;5;8 or 90). 38/48/58 carry a color (5;n or 2;r;g;b) whose numbers aren't attributes."""
    dim, gray = state
    codes = (params or "0").replace(":", ";").split(";")
    i = 0
    while i < len(codes):
        code = codes[i]
        if code in ("38", "48", "58"):
            if code == "38":
                gray = codes[i + 1:i + 3] == ["5", "8"]
            i += 3 if codes[i + 1:i + 2] == ["5"] else 5
            continue
        if code in ("0", ""):
            dim, gray = False, False
        elif code == "22":
            dim = False
        elif code == "2":
            dim = True
        elif code == "90":
            gray = True
        elif code == "39" or code in [str(n) for n in range(30, 38)] + [str(n) for n in range(91, 98)]:
            gray = False
        i += 1
    return dim, gray


def typed_after_prompt(line):
    """The line's text after its prompt character, minus hint text, or None if it isn't an input line."""
    line = OTHER_ESCAPE.sub("", line)
    plain = SGR.sub("", line).lstrip()
    if not plain.startswith(PROMPTS):
        return None
    hint, seen_prompt, typed = (False, False), False, []
    pos = 0
    for m in list(SGR.finditer(line)) + [None]:
        chunk = line[pos:m.start()] if m else line[pos:]
        for ch in chunk:
            if not seen_prompt:
                seen_prompt = ch in PROMPTS
            elif not any(hint):
                typed.append(ch)
        if m is None:
            break
        hint = sgr_hint(m.group(1), hint)
        pos = m.end()
    return "".join(typed).replace("\xa0", " ").strip()
