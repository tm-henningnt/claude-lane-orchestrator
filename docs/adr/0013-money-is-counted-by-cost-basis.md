# Money is counted by Cost Basis, and a burn is never rendered as a bill

Status: accepted. Extends ADR 0006, which made `lane` enforce spend and never
optimise a budget. Revised 2026-08-01, after the sibling project stated what
`rate_is_list_price` is derived from. The first draft of this ADR justified the
rule with a claim that is false; the rule itself did not change.

The ledger summed every Attempt's `total_cost_usd` into one figure and compared
it to a soft ceiling in dollars. The harness computes that figure from token
counts and a price table, so a subscription call reports a price nobody is
billed. The advice then read as an invoice.

A draw is now split. A **Billed Draw** becomes an invoice and is the only thing
compared to the ceiling. A **Reference Burn** draws on an allowance already paid
for, and is reported per Allowance and per Cost Basis. The two are never added.

## What decides the split

Cost Basis. `free` and `flat_rate` are a Reference Burn; `metered`,
`passthrough` and `unknown` are a Billed Draw.

`lane` reads `rate_is_list_price` to apply that rule, and the two are the same
statement. The sibling derives the field in one line:

    rate_is_list_price = cost_basis in (FREE, FLAT_RATE)

So it reads nothing about the rate. It restates Cost Basis under a name that
says what to do with the figure: rank on it, never bill from it. Reading either
field gives the same answer, and reading a second boolean built from the same
fact is how two fields come to appear to disagree.

## The claim this ADR used to make, and why it was wrong

The first draft argued that Cost Basis *cannot* decide the split, because 12
turns in the reported night were `passthrough` on a subscription seat, and
"passthrough is the direct-bill tier" would bill them. It concluded that
`rate_is_list_price` avoided that mistake.

It does not. The field is Cost Basis restated, so `passthrough` yields a Billed
Draw, and `lane` does bill those 12 turns. The behaviour was never what the
justification described.

The behaviour is still right, for a different and smaller reason. `lane` cannot
know whether the credential behind a `passthrough` Route holds a subscription or
pays per token. Nothing it reads states the caller's own plan: a Cost Basis is a
claim about the Offering, never about an entitlement to it. So `passthrough`
counts as spend because an unresolvable cost must, and the figure is knowingly
conservative rather than exact.

Recording that plainly matters more than the ADR looking clean. A future reader
comparing the old text to the code would have concluded the code was broken.

## A Route stating no rate

It still counts by its Cost Basis, and the rate's absence changes nothing. A
free or flat-rate Route with no published rate is a Reference Burn contributing
a figure the harness computed; a metered one is a Billed Draw. Measured
2026-08-01: 8 of 79 Routes publish no output rate, all 8 `free` or `flat_rate`.

## Consequences

`Draw` gains `cost_basis` and `rate_is_list_price`, so the ledger can answer per
credential and per basis. A row written before this change has neither, and
reads as unclassified rather than as zero.

Measured 2026-08-01: 75 of 79 Routes read `rate_is_list_price: true`, so 95% of
the capacity on this machine is burn. On the reported night Billed reads `$0.00`.
The ledger reported `$227.10` and passed a `$20.00` ceiling by eleven times.

A true subscription-inclusion claim is a different fact from a different source:
the Feed publishes `pricing.subscription`, non-null on 52 Offerings. The sibling
will surface it as its own field on request. It would not replace this rule, and
it is not needed until `lane` must tell a paid-for seat from a free tier.
