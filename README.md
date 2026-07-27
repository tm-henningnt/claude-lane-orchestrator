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

## State of the work

Seeded 2026-07-27 from a design session in the sibling project. Designed
later the same day. Nothing is implemented yet.

Read in this order:

1. `CONTEXT.md` for the vocabulary.
2. `docs/adr/` for the five decisions and every measurement.
3. `.scratch/lane-v1/spec.md` for the command surface and the algorithm.
4. `.scratch/lane-v1/issues/` for the fourteen tickets.

`.scratch/lane-design-notes.md` holds the original session notes. Three of
its claims are now wrong, and its own header says which.

The tool is called `lane`. It is Python, standard library only, and it
reads `litellm-maintainer guidance --json` per Attempt. It states no model
name.
