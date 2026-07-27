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
- Does the work need a model the current Profile's four tier names do not reach,
  or a specific model by name?

Either answer yes: use a Lane. Both answers no: use a Subagent. See ADR 0002
(a Subagent cannot be widened) and ADR 0004 (a Subagent cannot run a proxy
Alias), under `docs/adr/` in the claude-lane-orchestrator repository.

A Subagent starts warm. It inherits the session's tools. It costs no cold
start. Prefer it whenever both answers are no.

You choose a tier; the Profile chose the model. The Agent tool's `model`
parameter accepts four tier names — `sonnet`, `opus`, `haiku` and `fable` — and
nothing else. Which model each name reaches is set in the Profile's environment,
so the same request gives a different model under a different Profile. Under one
pointed at Anthropic, `opus` is Claude Opus. Under one pointed at another
provider, `opus` is whatever that Profile maps it to.

So a Subagent runs a model the caller did not pick, out of four slots the
operator filled in advance. A Lane is the only way to name a model.

One case overrides size. Work that must run on a specific model, or on capacity
chosen by cost, is Lane work whatever its size. Only a Lane can name a model.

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

## The three kinds of Lane, and who picks the model

Run `lane profiles` first. It lists what this machine has, because another
machine has different Lanes. Read it once when you plan, not per Dispatch: it
reports static configuration and does not change under you.

It returns one entry per Lane:

```json
{
  "lane-proxy":  { "kind": "proxy",  "models": [], "selects_model": "role or caller" },
  "lane-<prov>": { "kind": "direct", "selects_model": "caller",
                   "models": [ { "id": "<a-model-id>",
                                 "context_tokens": 983616,
                                 "cost_basis": "flat_rate" } ] }
}
```

Act on it like this.

`selects_model` says who chooses. `role or caller` means you may pass `--role`
alone and let Guidance pick, or add `--model`. `caller` means `--model` is
required, and a Dispatch without it is refused.

`models` is empty for a proxy Lane, because Guidance answers that live. For a
direct Lane it is the whole set you may name; anything else is refused.

`context_tokens` is the window that id yields, so compare it against the input
you intend to send. A null value means nobody stated it, and the Lane will
budget the narrow default unless you pass `--max-context`.

`cost_basis` says what spending there means. Check it against the Role you plan
to use: a Role refuses a Cost Basis it does not list, before anything launches.

**A proxy Lane in Role mode.** Pass `--role` and no model. `lane` asks Guidance
for that Role's axis, then walks the callable Routes in Guidance order. It
filters on Cost Basis, then width, then minimum context. Failover is automatic.
A Role's `prefer` re-sorts by cost tier; nothing else changes the order.

**A proxy Lane in Model mode.** Pass `--role` and `--model <alias>`. Nothing is
scored: you chose. `lane` checks Guidance still offers that Alias and that the
Role permits its Cost Basis, then dispatches once. There is no failover, because
there is no order to walk.

**A direct Lane.** A Profile whose `kind` is `direct` talks to one provider
without the proxy. Guidance has never heard of its models, so `--model` is
required and the model must be declared in the operator's configuration. Use
this when you know the provider's own model ids and have capability information
`lane` does not.

Use Model mode when you know which model you want. Use Role mode when you want
the best callable model for a kind of work and do not care which.

## The command

Run `lane roles` alongside `lane profiles`: it prints the Role Map, and
`--role` is required on every Dispatch. A complete Dispatch looks like this:

```
lane dispatch \
  --role reviewer \
  --profile lane-proxy \
  --brief /path/to/briefing.md \
  --cwd /path/to/worktree \
  --accept "pytest tests/billing -x" \
  --wait
```

Pass `--profile` whenever more than one Lane is registered; `lane` refuses to
guess between them. `--brief` takes a path, or `-` to read the Briefing from
stdin. `--accept` is optional; without it nothing is verified.

Omit `--wait` to detach. A detached Dispatch returns `status: running` and a
run id at once, and `lane result <run-id>` returns the finished Result later.

## Warning: a wide model without the `[1m]` suffix needs a Single-Pass Role

Some models hold far more than 200,000 tokens and carry no Wide Alias. The
harness reads its budget from the model name, so it gives such a model 200,000
by default.

`lane` can raise that, but only by turning compaction off, and only for a Role
whose work reads once and answers once. So:

- The Role is single-pass, and `lane` sets both width variables together. The
  Lane gets the stated window and no compaction.
- The Role is iterative, and `lane` leaves the window at 200,000. It will not
  disable compaction for work that needs many turns, because that moves the
  failure to a later and more expensive turn.
- The Role is iterative **and** demands width, and `lane` refuses with
  `no_route`. It will not pretend to a window it cannot deliver.

State `--max-context <n>` when you know a window `lane` cannot read.

A model the harness already recognises cannot be widened by the variable pair:
it knows the real window and clamps the override. Use the `[1m]` suffix instead.

The `[1m]` suffix is a harness convention, not a proxy invention. The harness reads
it from the model name and widens the budget whatever endpoint answers, so it
works on a direct Profile too. Measured 2026-07-27: a session straight to
Anthropic, on a model id ending in that suffix, held a 1,000,000-token window.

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

## Warning: a Dispatch spends only what its Role allows

A Role names the Cost Bases it may spend on, and `lane` drops every other Route
before launch. The default is `free` and `flat_rate`: capacity that costs
nothing at the margin.

So a `no_route` with `filter: cost_basis` does not mean no model exists. It
means the free capacity is gone. Read `accepted_cost_bases` against
`offered_cost_bases`, then decide. Pass `--cost-basis` to widen one Dispatch
when the work is worth real money. Never widen it by reflex: `passthrough` is
the direct-bill tier.

Read `earliest_refill_at` before you widen. Waiting is often cheaper than
paying, and the field tells you how long the wait is.

## 4. How to read `lane` output

Judge `artifact` and `accept`. Do not judge the Lane's own text. A Result
is a claim; the Artifact is the evidence.

`status` is `ok`, `failed` or `no_route`; the exit code is 0 for all three. A
detached Dispatch reports `running` first — read the final status from
`lane result <run-id>`.

`verified: false` means one of two things: no acceptance command ran, or one
ran and failed. Read `accept` to tell them apart. Either way nothing was
proven, so it is not a pass. Treat it as an open question, not a green light.

An empty `artifact` next to a reported success usually means a Cold
Result: the Dispatch returned fast and did no work. See below.

Bulk content, such as the full diff, sits on disk behind the `paths`
field. Read a file there only when the summary in the JSON is not enough
to decide.

### A `no_route` result asks you to replan, not to retry

It carries the facts for that. `withdrawn` lists every Route that went, with
its reason. `earliest_refill_at` says when the soonest one returns.
`removed_last_run` names Aliases the proxy no longer serves at all.

Use those to invalidate the *other* work you queued against the same capacity.
A withdrawal that broke this Dispatch has probably broken your next three.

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
