# claude-lane-orchestrator

Picks a model per role and dispatches the work, inside the Claude Code
harness.

An orchestrator sits in one Claude Code session and hands work out. It has
two ways to do that, and they are not interchangeable:

- A **subagent** runs in the same process. Its context budget is fixed at
  200,000 tokens, whatever model it runs. Measured — see
  `docs/adr/0002-a-subagent-cannot-be-widened.md`.
- A **Lane** is a separate Claude Code process with its own environment,
  so it carries its own model, its own credential and its own context
  budget.

A Lane is the only way to reach two things. A window wider than 200,000
tokens — see `docs/adr/0002-a-subagent-cannot-be-widened.md`. And a model
that is not a Claude tier, because a Subagent's model parameter accepts
four tier names and no Alias — see
`docs/adr/0004-a-subagent-cannot-run-a-proxy-alias.md`.

This project owns the Lane: how one is launched, how it is briefed, how
its result is judged, and which role gets which.

## What it is not

**It is not a model catalogue.** It states no model name, no price and no
context window. It asks
[litellm-model-config-maintainer](https://github.com/hentol/litellm-model-config-maintainer)
instead:

```
litellm-maintainer guidance --for <axis> --json
```

That answer is the whole contract between the two projects. This one reads
JSON and dispatches; it never reaches into the other's Policy, Feed or
config. See `docs/adr/0001-guidance-json-is-the-only-contract.md`.

**It is not a proxy.** The proxy, the Aliases and the model metadata are
that project's job.

**It is not harness-agnostic.** Everything here exists because Claude Code
derives its context budget from the model name rather than from what the
proxy reports. A harness that honours the proxy's `model_info` needs none
of it.

## Warning: never commit a credential

A Lane profile carries an auth token and a base URL. Those live in the
profile directory, never here. `.scratch/` is gitignored because issue
text names private hosts and subscription state.

A Run directory holds every Attempt's output. That output can echo file
contents and host names. The Run directory lives outside the repository,
at `${XDG_STATE_HOME:-~/.local/state}/claude-lanes/runs/`, so no
`.gitignore` entry can be forgotten.

## Install

`lane` needs Python 3.13 or later. It uses the standard library only at
run time.

```
python3 -m venv .venv
source .venv/bin/activate
pip install -e .
```

The editable install adds a `lane` console script to the virtual
environment's `bin/` directory. Link it onto your PATH, for example:

```
ln -s "$(pwd)/.venv/bin/lane" ~/.local/bin/lane
```

## Warning: read this before you authenticate a Profile

A Profile must be authenticated before a Lane can use it. Authentication
is not portable. Measured 2026-07-27: a copied configuration directory
reports `Not logged in`, even with the same `.env` file. So create a
Profile once, by hand, and never at dispatch time.

## One-time Profile setup

`lane` needs one authenticated Profile before its first Dispatch.

1. Build the Profile with `aimux profile clone`. This command builds the
   symlink farm and copies the private files a Profile needs.
2. Authenticate that Profile once, by hand, through its own login flow.
3. Point `profiles.toml` at the Profile's path, as shown below.

`aimux` is needed for step 1 only. `lane` does not call `aimux` at run
time, and it does not read `aimux`'s own configuration. `lane` only reads
the path you write in `profiles.toml`.

## The redaction hook

This repository becomes public. An Alias names a subscription, so AGENTS.md
forbids one in a committed file. A hook enforces that rule.

Enable it once per clone:

```
git config core.hooksPath .githooks
```

Run the same check by hand at any time:

```
python3 scripts/check-redaction.py
```

## Configuration

Two TOML files, both read with `tomllib`.

`~/.config/claude-lanes/roles.toml` declares the Role Map: which axis and
which delivery each Role uses. It states no model, no Alias and no
provider — a model is resolved per Attempt from Guidance, so this file
cannot go stale when a provider changes. A working example lives at
`examples/roles.toml`:

```
[roles.planner]
axis = "reasoning"
needs_width = true
min_context = 500000
single_pass = true

[roles.implementer]
axis = "coding"
needs_width = false
single_pass = false
```

`~/.config/claude-lanes/profiles.toml` declares the Profile registry. One
entry is enough — every Lane goes through the proxy, so one Profile
reaches every model the proxy serves. See
`docs/adr/0003-every-lane-goes-through-the-proxy.md`. A working example
lives at `examples/profiles.toml`:

```
[profiles.proxy]
path = "~/.aimux/profiles/plaude"
```

## Warning: a Lane can run any command the operator can

A Lane runs with `bypassPermissions` by default. The print mode cannot
prompt for permission, so a narrower mode only turns a tool call into a
denied tool call; it does not make the Lane safer. A Lane can therefore
run any command the operator can run, including a command outside
`--cwd`. The worktree is the containment. The permission mode is not.

## Warning: `--accept` runs after the Lane has already edited the tree

`--accept` runs an orchestrator-supplied command in `--cwd`, after a Lane
has finished editing that tree. Choose an acceptance command that is safe
to run against a tree a Lane already changed.

## Usage

Dispatch a Lane for a Role declared in `roles.toml`:

```
lane dispatch --role implementer --brief brief.md --cwd ../work-tree --accept "pytest -x"
```

Dispatch a read-only review, and allow a second reader in the same tree:

```
lane dispatch --role reviewer --brief - --cwd . --allow-shared-cwd --wait
```

Check a Run started earlier, then list recent Runs for this path:

```
lane result <run-id>
lane list --cwd .
```

## State of the work

`lane` is implemented. Its tests live under `tests/`; run them with
`pytest`. The five ADRs record the decisions and the measurements behind
the design.

Read in this order:

1. `CONTEXT.md` for the vocabulary.
2. `docs/adr/` for the five decisions and every measurement.
3. `.scratch/lane-v1/spec.md` for the command surface and the algorithm.
4. `skill/SKILL.md` for the judgement a Dispatch still needs from you.

`.scratch/lane-design-notes.md` holds the original session notes. Three of
its claims are now wrong, and its own header says which.

The tool is called `lane`. It is Python, standard library only, and it
reads `litellm-maintainer guidance --json` per Attempt. It states no model
name.
