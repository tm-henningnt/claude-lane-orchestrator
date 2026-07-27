"""The failover walk. Every rule is one assertion over a returned Decision."""

from __future__ import annotations

from lane.classify import OutcomeClass
from lane.failover import (
    ADVANCING_CLASSES,
    STICKY_CLASSES,
    Decision,
    decide,
    routes_untried,
    wider_index,
)
from lane.guidance import Route
from lane.selection import Candidate


def _route(alias: str, context_tokens: int | None, wide: bool) -> Route:
    return Route(
        alias=alias,
        wide_alias=f"{alias}[1m]" if wide else None,
        context_tokens=context_tokens,
        callable_now=True,
        available=True,
        cost_basis="flat_rate",
        entitlement="per_model",
        provider_id="provider-a",
        offering_id=f"provider-a:{alias}",
        canonical_model_id="vendor-a/model-1",
        display_name="Model 1",
        score=70.0,
        reason=None,
        refills_at=None,
    )


def _candidate(alias: str, window: int | None, wide: bool = False) -> Candidate:
    return Candidate(
        route=_route(alias, window, wide),
        alias=alias,
        env={},
        window=window,
    )


def _three() -> list[Candidate]:
    return [
        _candidate("narrow-a", 200_000),
        _candidate("narrow-b", 200_000),
        _candidate("wide-c", 1_000_000, wide=True),
    ]


def _decide(
    klass: OutcomeClass,
    *,
    empty: bool = True,
    index: int = 0,
    attempts: int = 1,
    cap: int = 3,
    candidates: list[Candidate] | None = None,
) -> Decision:
    return decide(
        outcome_class=klass,
        artifact_empty=empty,
        candidates=candidates if candidates is not None else _three(),
        current_index=index,
        attempts_made=attempts,
        max_attempts=cap,
    )


def test_a_success_never_advances() -> None:
    assert _decide("ok").advance is False


def test_a_refusal_with_an_empty_artifact_advances() -> None:
    decision = _decide("provider_refusal")
    assert decision.advance is True
    assert decision.next_index == 1


def test_a_refusal_that_wrote_files_stops_the_walk() -> None:
    """A retry would build on the first Attempt's half-finished work."""
    decision = _decide("provider_refusal", empty=False)
    assert decision.advance is False
    assert "wrote files" in decision.reason


def test_a_cold_result_never_advances() -> None:
    """The Route works. Advancing burns Routes on a fault that repeats."""
    decision = _decide("cold_result")
    assert decision.advance is False
    assert "cold_result" in decision.reason


def test_a_denied_permission_never_advances() -> None:
    assert _decide("permission_denied").advance is False


def test_thrashing_advances_only_to_a_wider_route() -> None:
    decision = _decide("thrashing", index=0)
    assert decision.advance is True
    assert decision.next_index == 2, "index 1 is the same width, so it is skipped"


def test_thrashing_stops_when_nothing_is_wider() -> None:
    decision = _decide("thrashing", index=2)
    assert decision.advance is False
    assert "wider" in decision.reason


def test_the_attempt_cap_ends_the_walk() -> None:
    decision = _decide("provider_refusal", attempts=3, cap=3)
    assert decision.advance is False
    assert "cap" in decision.reason


def test_the_walk_ends_when_no_route_remains() -> None:
    decision = _decide("provider_refusal", index=2)
    assert decision.advance is False
    assert "no Route remains" in decision.reason


def test_a_timeout_and_a_failed_launch_advance() -> None:
    for klass in ("timeout", "launch_failed"):
        assert _decide(klass).advance is True


def test_every_advancing_class_advances_and_every_sticky_class_does_not() -> None:
    for klass in ADVANCING_CLASSES:
        assert _decide(klass).advance is True, klass
    for klass in STICKY_CLASSES:
        assert _decide(klass).advance is False, klass


def test_an_unknown_window_counts_as_narrow() -> None:
    candidates = [_candidate("unknown", None), _candidate("wide", 1_000_000)]
    assert wider_index(candidates, 0) == 1


def test_wider_index_keeps_guidance_order() -> None:
    candidates = [
        _candidate("a", 200_000),
        _candidate("b", 500_000),
        _candidate("c", 1_000_000),
    ]
    assert wider_index(candidates, 0) == 1, "the first wider Route wins"


def test_untried_routes_are_counted() -> None:
    assert routes_untried(_three(), 1) == 2
    assert routes_untried(_three(), 3) == 0
    assert routes_untried(_three(), 9) == 0
