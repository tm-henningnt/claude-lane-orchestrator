"""Picks a model per Role and dispatches the work.

This package states no model name, no price and no context window. Every one
comes from `litellm-maintainer guidance --json` at dispatch time. See
`docs/adr/0001-guidance-json-is-the-only-contract.md`.

The one exception is 200,000, which is a measured behaviour of the harness
rather than a fact about any model. See `docs/adr/0005-two-levers-widen-a-lane.md`.
"""

__all__ = ["__version__"]

__version__ = "0.1.0"
