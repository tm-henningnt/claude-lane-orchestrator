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
