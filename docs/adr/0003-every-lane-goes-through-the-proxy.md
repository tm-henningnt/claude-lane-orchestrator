# Every Lane goes through the proxy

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

A direct Profile such as `qlaude` still works by hand. `lane` does not
model it, does not list it and does not dispatch to it. An operator who
needs it runs `claude` directly.

## Consequences

The Profile registry holds one entry for version 1.

`lane` states no provider id and no native model name.

A second endpoint is a version 2 decision. It needs a native-name field
in Guidance first, or it needs a rule that says which Alias maps to which
native name. Neither exists today.
