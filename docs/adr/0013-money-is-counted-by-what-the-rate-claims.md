# Money is counted by what the rate claims, not by Cost Basis

Status: accepted. Extends ADR 0006, which made `lane` enforce spend and never
optimise a budget.

The ledger summed every Attempt's `total_cost_usd` into one figure and compared
it to a soft ceiling in dollars. The harness computes that figure from token
counts and a price table, so a subscription call reports a price nobody is
billed. The advice then read as an invoice.

A draw is now classified by `rate_is_list_price`, which Guidance publishes per
Route. A **Billed Draw** becomes an invoice and is the only thing compared to
the ceiling. A **Reference Burn** is reported per Allowance and per Cost Basis,
labelled as burn. The two are never added.

## Why not Cost Basis

Cost Basis says who bills, and that is not the same question. Measured
2026-08-01 over 101 Attempt records: 2,822 turns read `flat_rate`, 261 read
`free`, and 12 read `passthrough`. Those 12 drew on a `pool:` Allowance that is
itself a subscription seat. A rule reading "passthrough is the direct-bill
tier, so passthrough is money" would have billed them.

A Route stating no rate counts as a Billed Draw. An unstated cost is treated as
spend.

## Consequences

`Draw` gains `cost_basis` and `rate_is_list_price`, so the ledger can answer
per credential and per basis. A row written before this change has neither, and
reads as unknown rather than as zero.

On the night measured, Billed would have read `$0.00`. The ledger reported
`$227.10` and passed a `$20.00` ceiling by eleven times.
