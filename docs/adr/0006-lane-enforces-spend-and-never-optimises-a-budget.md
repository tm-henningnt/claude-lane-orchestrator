# `lane` enforces spend, and never optimises a budget

A Role may declare which Cost Bases it accepts. `lane` filters candidates on
that declaration, refuses a Dispatch it cannot satisfy, and reports what each
Attempt actually cost. It does nothing else about money.

It never chooses to spend more so that work can continue. It never sequences
work to drain one allowance before another. It never reads how much credit
remains.

## The operator's goal, and why it does not belong here

The goal is not free inference. It is to drain paid-for capacity first, then
free capacity, so a fixed budget reaches further.

That is a decision across tasks. It needs to know what remains this month, which
tasks are queued, which ones matter most, and which allowance refills soonest.
`lane` sees one Dispatch. It has no view of any of that, and giving it one would
duplicate the orchestrator and the ledger while being worse than both.

So the work divides three ways.

| Who | Owns |
| --- | --- |
| `litellm-maintainer entitlements` | Budget state: what is withheld, what answers, when it refills |
| The orchestrator | The plan: which task, in what order, on what spend, and when to widen it |
| `lane` | One Dispatch under the declared constraint, and an honest report of what it cost |

`lane` contributes honesty, not optimisation. It refuses what the caller said it
would not spend, and it states the Cost Basis and the cost of every Attempt, so
the orchestrator can track burn against its own plan.

## Why the Role set does not carry spend

A Role states what the work is: the quality axis, whether the work needs width,
whether it may lose compaction. Those are properties of the task.

Spend is a property of the moment, not of the task. The same review is worth
metered capacity in the first week of a billing period and worth waiting for a
refill in the last.

So a Role carries a spend *default*, and a Dispatch overrides it. Splitting the
Roles instead, into a free variant and a cheap variant, would write a budget
state into a Role name. The name would then go stale, and an operator would
manage money by editing the Role Map.

## Read Cost Basis, never Entitlement

Guidance reports both, and they answer different questions.

`cost_basis` is money: `free`, `flat_rate`, `metered`, `passthrough` or
`unknown`. `entitlement` is how an allowance is held, such as a shared pool.
A shared pool says nothing about price.

The operator's goal maps onto Cost Basis alone. `free` and `flat_rate` both cost
nothing at the margin, which is the sibling project's own phrasing: its `why`
field reads "no marginal cost, drains a flat-rate window". Those two are the
capacity to drain. `metered` and `passthrough` cost real money per call.

## Warning: `--prefer` is a sort, not a filter

Guidance documents `--prefer` as "Sort models into cost tiers before score". It
does not remove a Route.

Measured 2026-07-27, with `--prefer free`: the live walk order read free,
flat_rate, free, flat_rate, free, free. Guidance sorts models into tiers, and a
model's own `routes` list still mixes Cost Bases. So the second Attempt of a
failover walk can reach a paid Route while nineteen free Routes are untried.

This is why the filter must exist in `lane`. A preference cannot hold a spend
constraint, and the walk makes that visible on any ordinary quota refusal, not
only when a tier drains.

## Warning: `passthrough` is the direct-bill tier

Measured 2026-07-27. The four Claude Aliases the proxy serves report
`cost_basis: passthrough` with `entitlement: declared`. Passthrough means the
provider bills the call straight through at its own rate.

One trivial Dispatch to a passthrough Route cost 2.93 USD. That run happened by
accident, while testing the filter with the Cost Basis that sounded least
likely to be offered.

So the default set holds `free` and `flat_rate` only. An earlier draft of this
record included `passthrough`, which would have let a Role that declared
nothing spend at list price. Real money must be named, never inherited from a
default.

## `unknown` is excluded unless a Role names it

Of 61 live Routes measured 2026-07-27, 14 report `cost_basis: unknown`.

A Route whose cost nobody knows cannot be reviewed against a budget. So the
default excludes it, and a Role must name `unknown` to reach one. This is the
one case where refusing the work is plainly better than doing it.

## Amendment, 2026-07-28: an Allowance guard enforces; it still does not schedule

An orchestrating agent asked `lane` to round-robin across two subscription seats
with one vendor, so a fan-out would spread its draw. That is refused, and the
line this record draws is why.

Spreading load is a decision across tasks. It needs to know which tasks are
queued, which matter most, and which allowance refills soonest. `lane` sees one
Dispatch. Reordering a Candidate list to spread a draw would make this tool a
scheduler, competing with the orchestrator that already holds the plan.

So the split is unchanged, and one column gains a row.

| Who | Owns |
| --- | --- |
| `litellm-maintainer entitlements` | Budget state, per provider |
| The orchestrator | The plan, including which Allowance each task draws on |
| `lane` | One Dispatch under the declared constraint, and an honest report |

What `lane` gained is enforcement, not optimisation. A Role may refuse an
Allowance, hold one to N concurrent Lanes, or hold one to N Attempts in a
window. `--allowance` pins the Allowance the caller chose, and Selection keeps
every Route inside it so failover still walks. Each of those refuses; none
chooses.

Nothing re-sorts a Candidate list. Guidance order is still failover order.

Cost Basis alone could not express the constraint that prompted this. A fair-use
host and a subscription seat both report `flat_rate`, so a Role accepting the
basis accepted the host. See ADR 0008, and read its warning on the coarse key
before acting on any Allowance name.

## Consequences

Work stops when a Role's Cost Bases are all withheld. That is the intended
outcome. The orchestrator widens the constraint when it decides the work is
worth the money, and that choice is explicit and recorded.

A `no_route` answer names the Cost Bases it excluded, so the caller learns that
free capacity is gone rather than that no Route exists.

Every Attempt reports its Cost Basis and its cost. A Dispatch that spent on a
basis the Role did not ask for is impossible, because Selection filtered it out
before launch.

`lane` grows no budget command. `entitlements` already answers what is withheld
and when it refills, and it answers per provider rather than per Route, which is
the shape a plan needs. Reach for the sibling, not for this tool.

Re-measure the `--prefer` behaviour if the sibling changes it to filter. This
record turns on it being a sort.

## Amendment, 2026-07-29: `lane` reads a Reading, and still decides nothing with it

The sibling now publishes a Reading per Route: how drawn its Allowance is,
read from a source the operator mapped by hand. `lane` reads the figure and
reports it, on the resolved Route of a dry run, on every Route in the failover
order, and on every Attempt a Run records.

The three-column split above is unchanged. `lane` still enforces a declared
constraint and reports what it drew; it does not sort, demote or refuse a
Dispatch on a Reading. See ADR 0009 for the full record and the measurements.
