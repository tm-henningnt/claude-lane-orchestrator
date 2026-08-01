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
import re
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

# A cap, in characters, on the provider text carried into a refusal detail.
# A provider can answer with a whole HTML error page, and the detail travels
# in every Attempt record and every result document. The full text stays in
# the Attempt's own file, which `paths` names.
REFUSAL_TAIL_CAP = 300

_QUOTA_MARKERS = ("quota", "rate limit", "rate_limit")
# `invalid model name` is what the proxy actually says. Measured 2026-07-31:
# 10 Attempts refused with `Invalid model name passed in model=<alias>` and
# every one recorded `api_error_status=400`, because no marker here matched
# and the sentence naming the cause was discarded.
_UNKNOWN_MODEL_MARKERS = (
    "unknown model",
    "model not found",
    "no such model",
    "invalid model name",
)
_OVERSIZED_MARKERS = (
    "too long",
    "maximum context length",
    "context length",
    "context_length_exceeded",
    "request too large",
    "prompt is too long",
)
_THRASHING_MARKER = "autocompact is thrashing"

# Warning: a provider's error body is not this tool's text, and a provider can
# echo the request that failed. So a body can carry the credential that sent
# it. The detail travels into every Attempt record and every result document,
# and a credential written there is disclosed: it cannot be unsaid, only
# rotated. Every shape below is removed before a body is stored.
#
# This redacts a shape and never a value: nothing here reads a real credential
# to compare against, because a comparison would need the secret in hand.
_SECRET_PATTERNS = (
    # `Bearer <token>`, and the same after an `Authorization:` header name.
    re.compile(r"(?i)\b(bearer|basic)\s+\S+"),
    re.compile(r"(?i)\b(authorization|x-api-key|api-key|proxy-authorization)\b\s*[:=]\s*\S+"),
    # A named key in a query string, a JSON body or a shell environment.
    re.compile(r"(?i)\b([a-z0-9_]*(?:api[_-]?key|token|secret|password))\b\s*[:=]\s*\"?[^\s\"',}]+"),
    # A vendor key prefix followed by a long run. `sk-`, `sk-ant-`, `ghp_`.
    re.compile(r"\b(sk|pk|rk|ghp|gho|github_pat)[-_][A-Za-z0-9_-]{12,}"),
)
_REDACTED = "[redacted]"


def redact_secrets(text: str) -> str:
    """Remove every credential shape from provider text before it is stored.

    Warning: this is a net, not a proof. It removes the shapes a provider is
    known to echo. A body that carries a secret in an unrecognised shape still
    reaches the record, so never widen what is stored here on the assumption
    that this function will catch it.
    """
    for pattern in _SECRET_PATTERNS:
        text = pattern.sub(_REDACTED, text)
    return text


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
    """Parse the Lane's output into its result document, or None.

    Two shapes reach here, and both are read. One JSON object is what
    `--output-format json` returned, and what every Run directory written
    before ADR 0011 holds. A stream is one JSON event per line, and its result
    document is the last event whose `type` reads `result`.

    Warning: a stream whose final event never arrived returns None, and the
    caller reads that as `launch_failed`. That is the killed-mid-flight case,
    and it must never read as success. A truncated last line is not a result.
    """
    text = raw_stdout.strip()
    if not text:
        return None
    try:
        document = json.loads(text)
    except json.JSONDecodeError:
        return _result_event(text)
    if not isinstance(document, dict):
        return None
    # A one-event stream parses as a single object too. A `type` that is not
    # `result` means the Lane stopped before it finished, so this is not a
    # result document however well it parses. A document with no `type` at all
    # predates the stream and is read as a result, which is what it is.
    kind = document.get("type")
    if kind is not None and kind != "result":
        return None
    return document


def _result_event(text: str) -> dict[str, Any] | None:
    """The final `type: "result"` event in a stream, or None.

    Scan from the end: the result event is the last one a Lane emits, and a
    stream can be long.
    """
    for line in reversed(text.splitlines()):
        stripped = line.strip()
        if not stripped:
            continue
        try:
            event = json.loads(stripped)
        except json.JSONDecodeError:
            # A truncated final line. Keep scanning: an earlier event may
            # still be the result, and a partial line is never one.
            continue
        if isinstance(event, dict) and event.get("type") == "result":
            return event
    return None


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


def _refusal_label(result_text: str) -> str | None:
    """Name the kind of refusal from the provider's text, or None."""
    lowered = result_text.lower()
    if any(marker in lowered for marker in _QUOTA_MARKERS):
        return "quota"
    if any(marker in lowered for marker in _OVERSIZED_MARKERS):
        return "oversized request"
    if any(marker in lowered for marker in _UNKNOWN_MODEL_MARKERS):
        return "unknown model"
    return None


def _with_provider_words(label: str, result_text: str) -> str:
    """Join a label to the provider's own words, capped.

    Warning: a label is a guess from a substring match, and the provider's
    sentence is the evidence. So the sentence is always carried, whether or
    not a label was found. Discarding it cost ten Attempts their diagnosis.

    Warning: the text is the provider's own body, and a provider can echo the
    request that failed. So it is redacted before it is stored. See
    `redact_secrets`, and never widen what is kept here on the assumption that
    the net catches everything.
    """
    text = redact_secrets(" ".join(result_text.split()))
    if not text:
        return label
    return f"{label}: {text[:REFUSAL_TAIL_CAP]}"


def _provider_refusal_detail(document: dict[str, Any], result_text: str) -> str | None:
    """Detect a provider refusal. Return the detail string, or None."""
    label = _refusal_label(result_text)
    status = document.get("api_error_status")
    if status is not None:
        return _with_provider_words(
            label if label is not None else f"api_error_status={status}",
            result_text,
        )
    if label is None:
        return None
    return _with_provider_words(label, result_text)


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
