"""Decide whether a failed Attempt earns another one.

Guidance orders Routes cheapest first, and its advisory says to read that
order as a failover order. This module decides when to walk it.

Warning: a Lane can fail after it writes files. A second Attempt then runs
the Briefing against a tree the first Attempt already changed. The Artifact
becomes a mixture of two Dispatches. So an Attempt that wrote anything ends
the walk. Salvage is a decision about the repository, and the orchestrator
owns it.

Every function here is pure. The caller runs Selection again per Attempt,
because a later Route can differ in width from an earlier one.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Sequence

from lane.classify import OutcomeClass
from lane.selection import Candidate

# A refusal, a timeout and a failed launch are faults of the Route or the
# provider. Another Route can answer, so the walk advances.
ADVANCING_CLASSES: tuple[OutcomeClass, ...] = (
    "provider_refusal",
    "timeout",
    "launch_failed",
)

# A Cold Result and a denied permission follow the Dispatch, not the Route.
# Advancing on either burns Routes on a fault that repeats.
STICKY_CLASSES: tuple[OutcomeClass, ...] = (
    "cold_result",
    "permission_denied",
)


@dataclass(frozen=True)
class Decision:
    """Whether to make another Attempt, and why."""

    advance: bool
    reason: str
    next_index: int | None = None


def _window_of(candidate: Candidate) -> int:
    """The window a Candidate can hold. Treat an unknown window as narrow."""
    return candidate.window or 0


def wider_index(
    candidates: Sequence[Candidate], current_index: int
) -> int | None:
    """Find the next Candidate that holds more than the current one.

    Keep Guidance order. Return the first wider Candidate after the current
    one, or None when none is wider.
    """
    if current_index >= len(candidates):
        return None
    current = _window_of(candidates[current_index])
    for index in range(current_index + 1, len(candidates)):
        if _window_of(candidates[index]) > current:
            return index
    return None


def decide(
    *,
    outcome_class: OutcomeClass,
    artifact_empty: bool,
    candidates: Sequence[Candidate],
    current_index: int,
    attempts_made: int,
    max_attempts: int,
) -> Decision:
    """Decide whether a failed Attempt earns another one.

    Read the rules in this order. Each one can end the walk on its own.
    """
    if outcome_class == "ok":
        return Decision(False, "the Attempt succeeded")

    if not artifact_empty:
        return Decision(
            False,
            "the Attempt wrote files, so a second Attempt would mix two Dispatches",
        )

    if attempts_made >= max_attempts:
        return Decision(False, f"the Attempt cap of {max_attempts} is reached")

    if outcome_class in STICKY_CLASSES:
        return Decision(
            False, f"{outcome_class} follows the Dispatch, not the Route"
        )

    if outcome_class == "thrashing":
        # The input did not fit. A cheaper Route of the same width fails the
        # same way, so only a wider Route is worth an Attempt.
        target = wider_index(candidates, current_index)
        if target is None:
            return Decision(
                False, "no remaining Route is wider than the one that thrashed"
            )
        return Decision(True, "a wider Route may hold the input", target)

    if outcome_class in ADVANCING_CLASSES:
        target = current_index + 1
        if target >= len(candidates):
            return Decision(False, "no Route remains untried")
        return Decision(True, f"{outcome_class} is a fault of the Route", target)

    return Decision(False, f"{outcome_class} does not earn another Attempt")


def routes_untried(candidates: Sequence[Candidate], tried: int) -> int:
    """How many Candidates the walk never reached."""
    return max(0, len(candidates) - tried)
