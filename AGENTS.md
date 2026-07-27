# AGENTS.md

Conventions for agent tools working in this repository.

## Agent skills

### Issue tracker

Local markdown under `.scratch/`, which is gitignored. See
`docs/agents/issue-tracker.md`.

### Triage labels

The five canonical roles with their default strings, recorded as a
`Status:` line in each issue file. See `docs/agents/triage-labels.md`.

### Domain docs

Single-context: `CONTEXT.md` and `docs/adr/` at the root. See
`docs/agents/domain.md`.

## Never state a model here

No model name, no price and no context window belongs in this repository.
Every one comes from `litellm-maintainer guidance --json` at dispatch
time. See `docs/adr/0001-guidance-json-is-the-only-contract.md`.

An Alias names a subscription, and this repository becomes public. So
redact an Alias even in a measurement record. Write the shape instead, for
example `claude-<provider>-<model>`.

Two exceptions, both narrow.

The four harness tier names, `opus`, `sonnet`, `haiku` and `fable`, may
appear where the subject is the harness itself. The Agent tool accepts
exactly those four, no Guidance answer owns that list, and the fact is the
whole finding of `docs/adr/0004-a-subagent-cannot-run-a-proxy-alias.md`.

The number 200,000 may appear as the harness's default context budget. It
is a measured behaviour of Claude Code, not a fact about any model. In code
it is `config.NARROW_BUDGET` and nothing else.
