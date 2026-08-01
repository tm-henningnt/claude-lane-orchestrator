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
  "lane-proxy":  { "kind": "proxy",  "models": [], "allowance": null,
                   "selects_model": "role or caller" },
  "lane-<prov>": { "kind": "direct", "selects_model": "caller",
                   "allowance": "lane-<prov>",
                   "models": [ { "id": "<a-model-id>",
                                 "context_tokens": 983616,
                                 "cost_basis": "flat_rate",
                                 "cost_basis_source": "operator" } ] }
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

`cost_basis_source` reads `operator` on every declared model. Compare a basis
only against another from the same source. Guidance can report a different basis
for an Alias of the same name, and both are right: they describe two Routes to
one model, and the strings coincide because the proxy mints passthrough Aliases
matching the real model ids. That difference is never an error to chase.

`allowance` names the credential a direct Lane bills to. It is null for a proxy
Lane, because Guidance answers that per Route.

**A proxy Lane in Role mode.** Pass `--role` and no model. `lane` asks Guidance
for that Role's axis, then walks the callable Routes in Guidance order. It
filters on Cost Basis, then the Allowance, then capabilities, then width, then
minimum context. Failover is automatic. A Role's `prefer` re-sorts by cost tier;
nothing else changes the order.

**A proxy Lane in Model mode.** Pass `--role` and `--model <alias>`, or
`--model a,b,c` for a chain in your own failover order. Nothing is scored: you
chose. `lane` checks Guidance still offers each Alias and that the Role permits
each Cost Basis, then walks the chain.

A member splits by cause, and neither case is ever silent. A model Guidance no
longer offers is **gone**: it is dropped, named in `chain_dropped`, and the walk
continues on the rest. That is the event a chain exists for. A model the Role
forbids, or one too narrow for the work, is **barred**: it refuses the whole
Dispatch, naming the model. Routing around a Role invariant would hide that your
own instruction was refused, and re-dispatching with a corrected chain costs
nothing.

Read `chain_unreachable` beside them. A chain longer than `--max-attempts` has
members the walk can never reach. An unset cap covers the whole chain; a cap you
stated is honoured, because capping Attempts is a spend decision.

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
`lane` starts the Driver either way; there is no second command to run.

### Name the files the sandbox must already hold

A Briefing names its files and never carries them. So a Briefing pointing at a
file the sandbox does not have produces a Lane that reads nothing, works from
its own guesses, and reports success.

Pass `--require <path>` for each one, repeatable. It resolves against `--cwd`,
runs before the Run exists, and names every missing path rather than the first.
A dry run checks it too, which is where a fan-out should catch it.

```
lane dispatch --role bulk --brief brief.md --cwd . \
  --require inputs/spec.md --require gates/check.py
```

It checks presence, never content. An empty file passes: judging what is in a
file is the acceptance command's job.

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

## Which of your allowances a Dispatch draws on

Cost Basis answers "may I spend?". It does not answer "which credential does this
drain?". When every paid Route is a flat-rate subscription, the second question
is the one that matters: the limit is headroom per credential, not money.

An **Allowance** is the credential a draw bills to. Two subscriptions with one
vendor are two Allowances, and one running dry says nothing about the other.

`lane` reports one per Route and per Attempt, with `allowance_source` beside it.

Guidance names it per Route since 2026-07-28. The forms are `provider:<id>`,
`pool:<name>`, `credential:<VARIABLE>` and `alias:<alias>`. Use the whole string
as a key and never parse inside it. Two Routes sharing one share one ceiling.

| `allowance_source` | What the key is |
| --- | --- |
| `guidance` | A credential. Act on it. This is the normal case. |
| `profile` | A direct Lane, which is one credential. Act on it. |
| `provider_id` | An older proxy that publishes no key. Read below. |

### Warning: `provider_id` means the key is coarse

A key from `provider_id` names a provider, not a credential, so it collapses
every Route the operator declared into one bucket, and excluding that bucket
excludes every credential inside it. Measured 2026-07-28 against a proxy that
predated the field: excluding it took an ordinary Role from 58 Routes to 42 and
removed two subscription seats along with the host it was meant to protect. With
the key published, refusing that host costs 4 Routes of 70 and both seats
survive.

Read the `allowances` rollup in a dry run before you commit an exclusion.

### Warning: `fair_use: true` means name it, do not fail over into it

A fair-use Allowance is unmetered under a clause with no number stating the
line. Its `cost_basis` still reads what bills it, usually `flat_rate`, because
that is truthful about the money — so Cost Basis cannot protect it and reading
money alone will make a refusal here look like a mistake.

`lane` drops such a Route unless you name the Allowance, exactly as `metered`
and `passthrough` must each be named. Name it with `--allow-fair-use <id>`, or
pin it with `--allowance <id>`. Naming holds in Model mode too: `--model` on a
fair-use host is refused until you name the Allowance, because you can know you
want the model without knowing the host is fair-use.

Then pace the work. A fair-use host has a line; nothing states where.

### The three levers

- `--exclude-allowance a,b` — never draw on these. Use it to keep a bulk batch
  off a capped provider that Cost Basis cannot single out.
- `--allow-fair-use a,b` — reach a fair-use Allowance this Dispatch names.
- `--allowance <id>` — draw on this one only. Failover still walks the remaining
  Routes inside it, so pinning costs you nothing.
- `--max-concurrency <id>=N` — hold at most N Lanes on one Allowance. Repeatable.

`lane` never spreads load across Allowances by itself. Choosing which credential
to drain is a decision across your queued tasks, and you hold that plan; `lane`
sees one Dispatch. Pin the Allowance yourself when you want the draw spread.

### Warning: an allowance cap counts `lane` Dispatches only

A Subagent, a plain `claude` session and any other client draw on the same
credential and are invisible to `lane`. So a cap that is not reached does not
prove headroom, and a count is a floor on the real draw rather than the
provider's ceiling.

Never pace a plan against one of these numbers as if it were authoritative. Read
`litellm-maintainer entitlements --json` for what is withheld and when it
refills.

## Check a Dispatch before you launch it

`lane dispatch --role <r> --dry-run` runs Selection and stops. It writes no
Run, launches nothing and spends nothing. `--brief` is not required: a dry run
reads no Briefing, so it needs none.

Read four things:

- `resolved` — the Route that would serve, with its Allowance, both rates, its
  score and the window it would hold.
- `allowances` — a rollup: how many Routes each credential holds, and where in
  the failover order each one first appears. This is the answer to "which of my
  allowances would this draw on?". Three further keys carry the Reading:
  `headroom_used_percent_seen` (the distinct shares its Routes reported),
  `routes_without_headroom` (how many reported none) and
  `headroom_oldest_age_seconds` (the age of the oldest reading). No single
  figure is stated per Allowance, because a Sub-allowance can bind tighter than
  its parent.
- `failover` — the next few Routes. `failover_not_shown` counts the rest, so a
  truncated list never reads as the whole order.
- `no_route`, when Selection emptied the list. A dry run reports it rather than
  raising, so the same reading applies.

### Warning: a rate with `rate_is_list_price` true is a burn rate, never a bill

On a flat-rate Route the rate states the relative draw on capacity you already
paid for. Rank on it; never sum it into a total. `rate_source` says where the
figure came from: `feed`, `reference` (another vendor's price for the same model)
or `operator`.

Guidance derives this flag from Cost Basis: it is true for `free` and
`flat_rate`. So it is Cost Basis restated under a name that says what to do
with the figure, and the two can never disagree. Measured 2026-08-01: 75 of 79
Routes read true, so nearly all capacity here is burn rather than money.

Sort on the rate inside one Allowance where the flag is true. That is the
signal for choosing between models on one subscription, and it is published:
7 of 11 multi-Route Allowances carry distinct rates today, the largest spanning
a 53-fold range. Where every rate reads `null`, `draw_note` is the only signal
and it is prose — print it and rank nothing by it.

A dry run reports the Reading Guidance stated for each Route: how drawn its
Allowance is, as a hand-mapped source measured it. Read `litellm-maintainer
entitlements --json` for the window breakdown and an Allowance's own state;
`lane` does not fetch either.

### Four rules for reading a Reading

- Absence is unknown, never free. A Route reporting no Reading is unmeasured,
  not untouched.
- A share is scale-free. Read the scale label beside it, in `tier`, or
  `scale_note` where the vendor sells no level. Most measured Routes carry
  neither, so expect both to be absent.
- A Reading lags and reserves nothing. Another caller can spend from the same
  credential between the reading and your Dispatch.
- A Route's Reading binds for that Route alone. A Route capped inside a
  Sub-allowance can report a worse figure than its parent Allowance.

See the sibling's own `model-routing` skill for how a Reading is measured and
what else Guidance states beside it.

## Three prose fields, and three questions they answer

A Reading says how drawn an Allowance is. It says nothing about how big that
Allowance is, and nothing about how fast one model empties it. Three fields
answer three different questions, and conflating them costs real capacity.

| Field | Question |
| --- | --- |
| `tier` | Which subscription level the Allowance bills under |
| `scale_note` | How big the Allowance is, where the vendor sells no level |
| `draw_note` | How fast one Offering empties it |

`tier` and `scale_note` describe an Allowance. `draw_note` describes one
Offering, so it sits on a Route and nowhere else.

**`draw_note` chooses between models inside one Allowance.** The other two choose
between Allowances. Neither says anything about six models in one pool drawing at
six rates. Measured 2026-07-30: one Route drew 2% of its pool's normal rate
inside a stated window, fifty times the work per unit, while every rate field on
it read `null`. The Feed publishes no price for a subscription Offering, so its
five pool mates were indistinguishable from it.

So read `draw_note` before you send bulk work to a pool. A rate of `null` is not
evidence that two Routes cost the same.

**All three are prose. Print them verbatim. Rank nothing by them. Parse nothing
out of them.** Never take a percentage, a multiple or a time out of a note with a
pattern. The vendor states a multiple, a window and a promotion at once, and one
number cannot carry that.

**`null` means the operator stated none.** It never means the terms are ordinary,
and it never means the Offering has no special terms. Most Routes read `null`,
because most need no note. Measured 2026-07-30: one Route of 79 carried a
`draw_note`, and two Allowances carried a `scale_note`.

**Never localise a time inside a note.** One vendor stated a discount window as
"22:00 to 08:00", which is Beijing time. Read locally that names the middle of
the night. Read correctly it is 14:00 to 00:00 UTC, which is the working
afternoon and evening in Europe. An unconverted note would schedule bulk work at
exactly the wrong hours and look right. The sibling's Policy requires UTC in a
note for that reason, so pass the note through and let the reader see it.

`lane` reports all three and ranks by none of them. A `draw_note` names the
cheapest Route inside a pool, and choosing it is still the caller's decision. See
ADR 0009.

## Requiring a capability

Guidance states a capability list per model. `--requires-capability tool_use,vision`
drops a Route that does not state every one, and a `no_route` with
`filter: capabilities` names the one that was missing.

Use it when the work needs a specific strength no axis score captures. Measured
2026-07-28: requiring `vision` and `structured_output` took an ordinary Role from
58 Routes to 19, and changed which Route came first.

A Route the operator declared may state no capability at all, so a requirement
can discard a model that in fact has it. Prefer an axis when an axis will do.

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

Each Attempt also carries a `route` block: the Allowance it drew on,
`allowance_source`, both rates, `rate_source`, `rate_is_list_price`, the score and
`score_source`. Read it to attribute burn to a credential. A dollar total alone
cannot tell you which allowance you drained.

### `spend`: one figure is money, the rest are burn rates

Read `billed_usd` for money, and nothing else. Every other figure in the block
draws on an allowance already paid for: rank on it, and never add it to
`billed_usd`. A night that drew only subscriptions reports `billed_usd: 0.00`
however large the harness's own cost figure was.

`unclassified_usd` is a Run recorded before a draw stated its rate. It is
neither, and it meets no ceiling.

### Model mode states what a Role would have chosen

Against a proxy Profile, a Model-mode result carries `role_mode_would_choose`
and `cheaper_recommendable_routes`. Naming a model bypasses the cheapest-first
order Guidance publishes, so those fields state the alternative you skipped.

They decide nothing: the Route you named is the Route that ran. Read them before
you name a seat for work a free Route would have passed.

### `lane status <id>`: figures, and no verdict

While a Run is in flight, `lane status` reports `turns_so_far`,
`last_activity_at`, `last_event_kind`, `driver_alive` and `worker_alive`.

It never says stalled. `lane` cannot tell a wedged Lane from a model reading a
large diff, so compare `last_activity_at` to a clock and decide yourself. An
absent figure reads `unknown`, never `0`.

Once a Result exists, `status` states the Result and no Progress Record.

### A `no_route` result asks you to replan, not to retry

It carries the facts for that. `withdrawn` lists every Route that went, with
its reason. `earliest_refill_at` says when the soonest one returns.
`removed_last_run` names Aliases the proxy no longer serves at all.
`offered_allowances` and `dropped` say which credentials were on offer and what
each would have drawn.

Use those to invalidate the *other* work you queued against the same capacity.
A withdrawal that broke this Dispatch has probably broken your next three.

#### `not_recommended_because`: why one withdrawn Route was not recommendable

Each entry in `withdrawn` carries this field. It names the fact that made the
Route not `recommendable`, so you tell a measured refusal from a report
without opening Health State.

It holds one of four values: `null`, `"health"`, `"exhausted"`, `"headroom"`.
It is non-null exactly when `recommendable` is `false`, and `null` exactly
when `recommendable` is `true`. The two fields never disagree.

- `"health"` — the Offering is Excluded. A fact about the Offering, not a
  measurement.
- `"exhausted"` — a recorded quota exhaustion has not cleared. A MEASURED
  refusal: the sibling called the Offering and it refused.
- `"headroom"` — the sibling's `demote_at_full` setting is on, and this
  Route's Binding Window reads 100%. A REPORT, not a measurement: it travels
  through a hand-written Policy mapping and a source that documents no
  contract, and either can go stale.

The sibling checks the three in that order, so a fact always outranks a report.
An Excluded or exhausted Route names its own cause, even where a Headroom also
reads 100% for the same Route. `lane` performs no such check: it copies the
field the sibling stated.

#### Never gate on `available`

An Excluded Offering stays in the proxy's configuration and only stops being
recommended, because every write to that configuration restarts the proxy and
ends every session in flight. So `available: true` beside
`recommendable: false` is the ordinary case. Measured 2026-08-01: 6 of 78
Routes read exactly that, and no Route read `available: false` at all.

`lane` already gates on `recommendable`. This matters for anything you query
from Guidance yourself: a filter on `available` now selects Routes known to be
failing.

#### `not_served_at`: when the proxy last denied knowing the Alias

A Route carries a timestamp, or `null`. It states when the running proxy last
refused this Alias as one it does not serve — the maintainer's configuration
being stale, not the Offering failing.

There is no matching `served: true`, and there will not be. The proxy states
"not served" only on a failed call, so nothing measures the positive. Read the
age the way you read a Reading's age, and decide nothing from it. `null` means
no such refusal was recorded, never that the Alias is known good.

Two rules follow. A Reading never clears an exhaustion: a Route measured as
exhausted stays not recommendable however low a later Reading reads. And a
demoted Route stays reachable by its exact Alias, exactly like an exhausted
one, because demotion never rewrites the sibling's Generated Config.

`"headroom"` cannot appear unless the operator turns `demote_at_full` on. It
defaults off.

`lane` reads one value from this field, and only to decide whether to keep a
Route. A Route whose only reason is `"headroom"` stays a Candidate, because a
demotion is a report rather than a measured refusal, and dropping it would
refuse a Dispatch on a Reading. Such a Candidate reports `recommendable: false`
beside its reason, so it never reads as an ordinary Route. Every other reason
drops the Route, including `null` and any value this build does not know. See
ADR 0009.

Read `filter` first. It names what emptied the list:

| `filter` | What to do |
| --- | --- |
| `cost_basis` | Free capacity is gone. Wait for a refill, or widen with `--cost-basis`. |
| `allowance` | Nothing affordable sits on the Allowance you pinned. Pin another. |
| `allowance_excluded` | Every affordable Route is on an Allowance the Role bars. Check whether the key is coarse. |
| `allowance_cap` | A cap you set was reached. Wait for the window, or raise it. |
| `fair_use` | Only a fair-use host is left. Name it, or wait for other capacity. |
| `capabilities` | No Route states what the Role requires. Drop the requirement or name a model. |
| `needs_width`, `min_context` | No Route holds the window. See the width warning above. |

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
