# Agent workflows

Recipes for an agent running in a Rex terminal (`$REX_BLOCK` is set) with the kit installed. The commands and their
flags are in the README and AGENTS.md; this page is how they fit together. A "child" is the block `rex-spawn` starts;
`<child>` is its block ID, label or a reference like `fixer [3c62d1]`.

## One child, start to finish

```sh
rex-spawn fixer codex -m gpt-6.2-sol -c model_reasoning_effort=high "<task>"   # prints block:…
rex-watch --once                      # returns on the first change worth acting on; run it again for the next
rex capture -b <child> --trim | tail -n 200            # read what it did
```

`rex-spawn` accepts any flag of the agent after its kind. Without a model or effort flag the child gets the defaults
from the options file. Read the finished child's output and report it; the child is never told how to reply.

## Several children

Spawn them all, then run one `rex-watch`. Each line it prints is a change: a child blocked on a prompt, resumed, done,
gone, and finally `all N children stopped`. A child that stays blocked is reported once, until it changes. Don't
chain `rex-wait a; rex-wait b`: while you wait on `a`, `b` can block unseen.

## Messaging a child

```sh
rex-send fixer "From planner [9a1b2c]: also cover the empty-input case."
rex-wait --next fixer                 # waits for the turn that message starts
```

Start the message with who wrote it and your own reference (`rex-ref` prints it). `rex-send` waits until the child's
input box is empty on two checks in a row and the agent isn't on a dialog, for up to 3 minutes, so it never submits
the user's half-typed draft; on exit 1 nothing was sent. Avoid typing in that pane while a send is pending.

## A blocked child

`blocked` in a `rex-watch` or `rex-wait` line means a permission prompt, a folder-trust or startup modal, a question or
an error. The kit never answers one. Read the screen with `rex capture -b <child> --trim`, then tell the user, or, if
they told you which answer to give, send the key: `rex send-key -b <child> 1`. Whether a prompt may be answered is the
user's decision, per agent and per action.

## Nested children

A child can run `rex-spawn` too. Its children are recorded under it and listed indented in the panel, in ⌘⇧A and in
`rex-children`. Each parent watches its own children with `rex-watch`; a parent doesn't see its grandchildren's lines.

## Checking cost and context

`rex-context <child>` prints the context size of a Claude, Codex or Gemini child. The sub-agents panel shows each
child's estimated cost; the prices are the options file's `prices` table.

## Opening a file for the user

Markdown in a viewer tab that re-wraps when the pane resizes (`rex-md`, on `PATH` with the `cli` feature, uses `glow` when installed, else `less`; it joins wrapped paragraph lines, and `REX_MD_STYLE` names a glow style or a JSON style file):

```sh
rex window new notes.md --focus=false -- rex-md /abs/path/notes.md
```

Any other file: `-- less /abs/path`. The user can also copy a path and press ⌘⇧O.

## Gotchas

- `rex-children --json` lists every child's block ID, label, reference and state.
- `rex-*` tools use the local Rex server; with a remote `REX_SERVER` they stop with an error. Use `rex -S <host>` for
  remote hosts, and check it with `rex -S <host> whoami` first.
- Credentials come from the agent's own environment variable, or from a Keychain item named in
  `credentials.keychain`; pass no secret on a command line.
