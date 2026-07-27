# Every Lane goes through the proxy

**Superseded in part by ADR 0007, 2026-07-27.** A Lane may now run under a
direct Profile. What survives here is the reason a *Role* cannot pick a model
there: Guidance states no native model name, so nothing can score a model the
proxy does not serve. ADR 0007 resolves that by having the caller name the
model, and by having the operator declare its window and Cost Basis. Read that
record with this one.

A Lane reaches a model through the LiteLLM proxy. It never calls a
provider directly. Version 1 supports one endpoint.

## Why not a direct endpoint

A direct Profile needs the provider's native model id. Guidance does not
supply one.

Guidance names an Alias, in the form `claude-<provider>-<model>`. It also
names a `canonical_model_id`, in the form `<vendor>/<model>`. A provider
that serves the same model directly names it something else again, and no
Guidance field holds that third name. So a direct Profile must construct
it.

Alias names are redacted throughout this repository. An Alias names a
subscription, and the repository is public.

ADR 0001 forbids that construction. It states that this project must not
work around a missing Guidance field by string manipulation. A native
model id is exactly such a field.

So a direct endpoint costs more than one extra Profile. It reopens the
seam that keeps this project small.

## What the proxy gives instead

One Profile reaches every model. The Profile sets `ANTHROPIC_BASE_URL` at
the proxy, so `--model <alias>` reaches every Alias the proxy serves,
Wide Aliases included.

Measured 2026-07-27. Three Lanes ran at once under one Profile. All three
returned the correct Result. The Profile's `.claude.json` stayed valid
JSON. So one shared Profile also serves concurrent work.

## What this costs

A provider the proxy does not serve is unreachable. Adding it is the
sibling project's work, not ours.

A quota on the proxy credential applies to every Lane. A direct endpoint
would spread that load, and we give that up.

## The escape hatch stays manual

Superseded by ADR 0007. `lane` now models a direct Profile, lists it under
`lane profiles`, and dispatches to it in Model mode. The reasoning below held
only while the tool insisted on choosing the model itself.

A direct Profile such as a provider-specific one once worked by hand only.
`lane` did not model it, did not list it and did not dispatch to it.

## Consequences

The Profile registry may hold a direct Profile as well as the proxy one. ADR
0007 states how each resolves a model.

`lane` still states no provider id and no native model name. A direct Profile's
model ids live in the operator's configuration, never in this repository.

A second endpoint arrived without the Guidance field this record asked for. ADR
0007 took the other route named here: the caller states the model, so no rule
maps an Alias to a native name and nothing is guessed.
