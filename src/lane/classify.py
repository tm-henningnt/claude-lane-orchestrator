"""Classify an Attempt from the Lane's JSON.

`claude -p --output-format json` reports `is_error`, `num_turns`,
`api_error_status`, `permission_denials`, `total_cost_usd`, `usage` and
`modelUsage`. This module reads those fields and returns an `Outcome`. It
never runs a process, never sleeps and never reads the clock. It takes no
`Host`, because classification is pure data in, data out.

Classify from structured fields first. Fall back to the result text only
where no field carries the signal: Thrashing and some kinds of provider
refusal name themselves in prose, not in a field.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any, Literal

OutcomeClass = Literal[
    "ok",
    "provider_refusal",
    "cold_result",
    "thrashing",
    "permission_denied",
    "timeout",
    "launch_failed",
]

# A Cold Result shows a low turn count. No field in the harness output
# counts tool calls, so the turn count is the only usable signal: each tool
# call costs another round trip and so another turn. A run at or under this
# count, which exited cleanly, counts as cold.
#
# Warning: the cache token counts are not a tool signal. The harness caches
# its own system prompt, so a no-tool reply still reports a large
# `cache_creation_input_tokens`. See `_no_tool_use`.
COLD_RESULT_MAX_TURNS = 2

_QUOTA_MARKERS = ("quota", "rate limit", "rate_limit")
_UNKNOWN_MODEL_MARKERS = ("unknown model", "model not found", "no such model")
_OVERSIZED_MARKERS = (
    "too long",
    "maximum context length",
    "context length",
    "context_length_exceeded",
    "request too large",
    "prompt is too long",
)
_THRASHING_MARKER = "autocompact is thrashing"


@dataclass(frozen=True)
class Outcome:
    """What classification learned about one Attempt."""

    klass: OutcomeClass
    detail: str
    context_window_seen: int | None
    cost_usd: float | None
    num_turns: int | None
    alias_reported: str | None
    permission_denials: list[str] = field(default_factory=list)
    is_error: bool | None = None
    session_id: str | None = None
    width_shortfall: bool = False


def _parse(raw_stdout: str) -> dict[str, Any] | None:
    """Parse the Lane's stdout. Return None on anything but a JSON object."""
    text = raw_stdout.strip()
    if not text:
        return None
    try:
        document = json.loads(text)
    except json.JSONDecodeError:
        return None
    if not isinstance(document, dict):
        return None
    return document


def _model_usage_entry(document: dict[str, Any]) -> tuple[str | None, dict[str, Any] | None]:
    """Return the Alias and its usage record from `modelUsage`."""
    usage = document.get("modelUsage")
    if not isinstance(usage, dict) or not usage:
        return None, None
    alias, record = next(iter(usage.items()))
    if not isinstance(record, dict):
        return alias, None
    return alias, record


def _context_window_seen(document: dict[str, Any]) -> int | None:
    """Read `modelUsage.<alias>.contextWindow`. A width claim is evidence."""
    _, record = _model_usage_entry(document)
    if record is None:
        return None
    window = record.get("contextWindow")
    return window if isinstance(window, int) else None


def _permission_denials(document: dict[str, Any]) -> list[str]:
    entries = document.get("permission_denials")
    if not isinstance(entries, list):
        return []
    names: list[str] = []
    for entry in entries:
        if isinstance(entry, dict) and isinstance(entry.get("tool_name"), str):
            names.append(entry["tool_name"])
    return names


def _names_thrashing(result_text: str) -> bool:
    return _THRASHING_MARKER in result_text.lower()


def _provider_refusal_detail(document: dict[str, Any], result_text: str) -> str | None:
    """Detect a provider refusal. Return the detail string, or None."""
    if document.get("api_error_status") is not None:
        lowered = result_text.lower()
        if any(marker in lowered for marker in _QUOTA_MARKERS):
            return "quota"
        if any(marker in lowered for marker in _OVERSIZED_MARKERS):
            return "oversized request"
        if any(marker in lowered for marker in _UNKNOWN_MODEL_MARKERS):
            return "unknown model"
        return f"api_error_status={document['api_error_status']}"
    lowered = result_text.lower()
    if any(marker in lowered for marker in _QUOTA_MARKERS):
        return "quota"
    if any(marker in lowered for marker in _UNKNOWN_MODEL_MARKERS):
        return "unknown model"
    if any(marker in lowered for marker in _OVERSIZED_MARKERS):
        return "oversized request"
    return None


def _no_tool_use(document: dict[str, Any]) -> bool:
    """Whether the Attempt shows no sign of a tool call.

    Warning: do not read the cache token counts as a tool signal. The harness
    caches its own system prompt, so `cache_creation_input_tokens` is large
    even on one text-only turn. Measured 2026-07-27: a single no-tool reply
    reported 40,828 cache-creation tokens and one turn.

    No field in the harness output counts tool calls. The turn count is the
    only usable signal, because each tool call costs another round trip and
    so another turn. `server_tool_use` counts web search and web fetch only,
    so it cannot see a file read or a command.
    """
    num_turns = _as_int(document, "num_turns")
    return num_turns is not None and num_turns <= COLD_RESULT_MAX_TURNS


def width_shortfall(context_window_seen: int | None, claimed_window: int) -> bool:
    """Warn when the observed window is below the window the Route claimed.

    Take the claimed number as an argument. Never hardcode a window here.
    """
    if context_window_seen is None:
        return False
    return context_window_seen < claimed_window


def classify(
    raw_stdout: str,
    *,
    timed_out: bool = False,
    launch_error: str | None = None,
    claimed_context_window: int | None = None,
) -> Outcome:
    """Classify one Attempt's harness output into an `Outcome`.

    `raw_stdout` may be empty, truncated or not JSON. This function never
    raises; a bad document classifies as `launch_failed`. `timed_out` and
    `launch_error` are signals the caller derived from the wall clock and
    the process exit, not from parsed text.
    """
    if timed_out:
        document = _parse(raw_stdout)
        window = _context_window_seen(document) if document else None
        return Outcome(
            klass="timeout",
            detail="the caller reported a timeout",
            context_window_seen=window,
            cost_usd=_as_float(document, "total_cost_usd") if document else None,
            num_turns=_as_int(document, "num_turns") if document else None,
            alias_reported=_model_usage_entry(document)[0] if document else None,
            permission_denials=_permission_denials(document) if document else [],
            is_error=_as_bool(document, "is_error") if document else None,
            session_id=_as_str(document, "session_id") if document else None,
            width_shortfall=_width_shortfall_or_false(window, claimed_context_window),
        )

    if launch_error is not None:
        return Outcome(
            klass="launch_failed",
            detail=launch_error,
            context_window_seen=None,
            cost_usd=None,
            num_turns=None,
            alias_reported=None,
            permission_denials=[],
            is_error=None,
            session_id=None,
            width_shortfall=False,
        )

    document = _parse(raw_stdout)
    if document is None:
        return Outcome(
            klass="launch_failed",
            detail="the document is empty, truncated or not JSON",
            context_window_seen=None,
            cost_usd=None,
            num_turns=None,
            alias_reported=None,
            permission_denials=[],
            is_error=None,
            session_id=None,
            width_shortfall=False,
        )

    alias, _ = _model_usage_entry(document)
    window = _context_window_seen(document)
    cost = _as_float(document, "total_cost_usd")
    num_turns = _as_int(document, "num_turns")
    is_error = _as_bool(document, "is_error")
    session_id = _as_str(document, "session_id")
    denials = _permission_denials(document)
    result_text = _as_str(document, "result") or ""
    shortfall = _width_shortfall_or_false(window, claimed_context_window)

    def outcome(klass: OutcomeClass, detail: str) -> Outcome:
        return Outcome(
            klass=klass,
            detail=detail,
            context_window_seen=window,
            cost_usd=cost,
            num_turns=num_turns,
            alias_reported=alias,
            permission_denials=denials,
            is_error=is_error,
            session_id=session_id,
            width_shortfall=shortfall,
        )

    if denials:
        return outcome("permission_denied", f"denied: {', '.join(denials)}")

    if _names_thrashing(result_text):
        return outcome("thrashing", "autocompact thrashing")

    refusal_detail = _provider_refusal_detail(document, result_text)
    if refusal_detail is not None:
        return outcome("provider_refusal", refusal_detail)

    if (
        is_error is False
        and num_turns is not None
        and num_turns <= COLD_RESULT_MAX_TURNS
        and _no_tool_use(document)
    ):
        return outcome("cold_result", "exited clean, low turn count, no tool use")

    if is_error:
        # The harness reported an error and no rule above recognised it.
        # Never read that as success. Treat it as a fault of the Route: the
        # walk then tries another one, and the empty-Artifact gate stops a
        # second Attempt from building on half-finished work.
        return outcome(
            "provider_refusal", "the harness reported an error it did not name"
        )

    return outcome("ok", "completed")


def _width_shortfall_or_false(
    context_window_seen: int | None, claimed_window: int | None
) -> bool:
    if claimed_window is None:
        return False
    return width_shortfall(context_window_seen, claimed_window)


def _as_float(document: dict[str, Any], key: str) -> float | None:
    value = document.get(key)
    return float(value) if isinstance(value, (int, float)) else None


def _as_int(document: dict[str, Any], key: str) -> int | None:
    value = document.get(key)
    return value if isinstance(value, int) else None


def _as_bool(document: dict[str, Any], key: str) -> bool | None:
    value = document.get(key)
    return value if isinstance(value, bool) else None


def _as_str(document: dict[str, Any], key: str) -> str | None:
    value = document.get(key)
    return value if isinstance(value, str) else None
