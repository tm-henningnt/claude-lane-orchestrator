---
name: lane-dispatch
description: Choose between a Lane and a Subagent, write a Briefing, and judge a Dispatch result. Use when you must hand work to another model or process, or when you must read the JSON that `lane` returns.
---

`lane` enforces the mechanical rules of a Dispatch: the width table, the
failover order, the Attempt limits, the failure classes, and the `claude -p`
command itself. This skill does not restate any of that. It states the
judgement `lane` cannot make for you.

## 1. Lane or Subagent

Ask two questions.

- Does the work need more than 200,000 tokens of input?
- Does the work need a model that is not one of the four Claude tiers?

Either answer yes: use a Lane. Both answers no: use a Subagent. See
`docs/adr/0002-a-subagent-cannot-be-widened.md` and
`docs/adr/0004-a-subagent-cannot-run-a-proxy-alias.md`.

A Subagent starts warm. It inherits the session's tools. It costs no cold
start. Prefer it whenever both answers are no.

One case overrides size. Cheap non-Anthropic bulk work is Lane work
whatever its size, because a Subagent cannot run a proxy Alias. A
Subagent's model parameter accepts four tier names and nothing else.

## Warning: name a file, do not inline a large body

Measured 2026-07-27, ADR 0005 amendment 3. A Briefing that inlined about
348,000 tokens cost 2.08 for one answer. The same answer, found by reading a
file, cost about 0.38. An inlined body pays for every token at once, with no
cache to amortise it.

So state the path and let the Lane read it. A Briefing names the files in
scope; it does not carry them.

## Warning: width is a latency lever, not a capability lever

Measured 2026-07-27, ADR 0005 amendment 2. A task built to need a whole
336,000-token file at once succeeded at 200,000 tokens every time. A file can
be read again, so a Lane re-reads instead of holding. The wide Lane finished
about a third faster and showed no proven cost saving.

Only some Routes carry a Wide Alias, so a width requirement discards most
candidates. Ask for width only when the input cannot be read again, because it
arrives in the conversation rather than from disk.

## 2. How to write a Briefing

A Lane starts with no conversation context. State four things.

1. The goal.
2. The files in scope.
3. The acceptance command.
4. What to report.

A wide window earns nothing behind a thin Briefing. Write the Briefing as
if the reader has never seen this session.

Good Briefing, for a review Dispatch:

```
Review the diff between origin/main and HEAD in this worktree.

Scope: src/billing/ only. Ignore src/billing/legacy/, which is frozen.

Check for:
- a charge path that can run twice for one event
- a currency value stored without its unit
- a test that asserts on a mock instead of the computed value

Run `pytest tests/billing -x` and report its exit code.

Report: a list of findings, each with a file path and line number. State
which findings block a merge and which are style notes. Do not fix
anything.
```

Bad Briefing:

```
Review the billing changes and tell me if they're good.
```

The bad version names no file, no check and no acceptance command. A
model with a million-token window spends it guessing what "good" means,
instead of reading code.

## 3. Whether to make a worktree

`lane` never touches git state. It runs where it is told and passes
`--cwd` straight through.

A write Dispatch wants isolation. Create the worktree yourself, before you
dispatch, and pass its path as `--cwd`. A read-only Dispatch, such as a
review, does not need one.

`lane` refuses a second concurrent Dispatch in one `--cwd` by default,
because two Lanes in one tree make the Artifact unattributable. Pass
`--allow-shared-cwd` only for a read-only Dispatch, where two readers
cannot collide.

Integrating the Artifact — merging the worktree back, or discarding it —
is your job. `lane` does not do it.

## 4. How to read `lane` output

Judge `artifact` and `accept`. Do not judge the Lane's own text. A Result
is a claim; the Artifact is the evidence.

`verified: false` means one of two things: no acceptance command ran, or one ran and failed. Read `accept` to tell them apart, so nothing was checked. It
is not a pass. Treat it as an open question, not a green light.

An empty `artifact` next to a reported success usually means a Cold
Result: the Dispatch returned fast and did no work. See below.

Bulk content, such as the full diff, sits on disk behind the `paths`
field. Read a file there only when the summary in the JSON is not enough
to decide.

## 5. What each failure class means

- **ok** — tool calls happened and nothing failed. Read `artifact` before
  you trust it.
- **provider_refusal** — the Route rejected the request. Let `lane` walk
  to the next Route; do nothing yourself.
- **cold_result** — the Dispatch did no work. Write a better Briefing and
  dispatch again. Do not advance to another Route: the Route was fine.
- **thrashing** — the input did not fit the window. The work needs a
  wider Route or a Lane with compaction disabled; re-dispatch with
  `--needs-width`.
- **permission_denied** — the permission mode blocked a tool call. Fix the
  mode, not the Route.
- **timeout** — the wall clock ran out. Re-dispatch; consider a narrower
  Briefing or a longer `--lane-timeout`.
- **launch_failed** — `claude` itself did not start. Check the Profile
  before you dispatch again.

A Cold Result needs a better Briefing, never another Route.
