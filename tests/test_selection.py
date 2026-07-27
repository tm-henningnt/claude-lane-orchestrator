"""Selection and the width lever.

These tests guard ADR 0005's three-row table and the absolute rule:
`CLAUDE_CODE_MAX_CONTEXT_TOKENS` never appears without `DISABLE_COMPACT`.
"""

from __future__ import annotations

from dataclasses import replace

import pytest

from lane.config import NARROW_BUDGET, Role
from lane.guidance import GuidanceAnswer, Route, parse_guidance
from lane.selection import (
    Candidate,
    NoRoute,
    build_candidate,
    candidate_at,
    holdable_window,
    select_candidates,
)

ITERATIVE = Role(name="implementer", axis="coding", needs_width=True)
SINGLE_PASS = Role(name="planner", axis="coding", needs_width=True, single_pass=True)
PLAIN = Role(name="quick", axis="coding")


def _route(
    *,
    alias: str = "claude-route-a",
    wide_alias: str | None = None,
    context_tokens: int | None = 200_000,
) -> Route:
    return Route(
        alias=alias,
        wide_alias=wide_alias,
        context_tokens=context_tokens,
        callable_now=True,
        available=True,
        cost_basis="flat_rate",
        entitlement="per_model",
        provider_id="provider-x",
        offering_id="provider-x:route",
        canonical_model_id="vendor-x/model",
        display_name="Model X",
        score=50.0,
        reason=None,
        refills_at=None,
    )


def _answer(routes: list[Route], *, axis: str = "coding") -> GuidanceAnswer:
    return GuidanceAnswer(
        schema_version="2.0",
        axis=axis,
        derived_at="2026-07-27T00:00:00Z",
        warnings=(),
        removed_last_run=(),
        routes=tuple(routes),
        routes_stated=len(routes),
        dropped_not_callable=0,
    )


# --- required assertion 1 --------------------------------------------------


def test_a_wide_alias_route_selects_it_and_adds_no_environment() -> None:
    route = _route(wide_alias="claude-route-a[1m]", context_tokens=1_000_000)
    candidate = build_candidate(route, ITERATIVE)
    assert candidate.alias == "claude-route-a[1m]"
    assert candidate.env == {}
    assert candidate.window == 1_000_000


# --- required assertion 2 ---------------------------------------------------


def test_single_pass_role_on_a_wide_plain_route_sets_both_variables() -> None:
    route = _route(context_tokens=500_000)
    candidate = build_candidate(route, SINGLE_PASS)
    assert candidate.alias == "claude-route-a"
    assert candidate.env == {
        "DISABLE_COMPACT": "1",
        "CLAUDE_CODE_MAX_CONTEXT_TOKENS": "500000",
    }
    assert candidate.window == 500_000


# --- required assertion 3 ---------------------------------------------------


def test_non_single_pass_role_on_the_same_route_adds_neither_variable() -> None:
    role = Role(name="implementer", axis="coding", single_pass=False)
    route = _route(context_tokens=500_000)
    candidate = build_candidate(route, role)
    assert candidate.env == {}
    assert candidate.window == NARROW_BUDGET


# --- required assertion 4 ---------------------------------------------------


def test_large_context_no_wide_alias_non_single_pass_is_excluded_when_width_required() -> (
    None
):
    role = Role(name="implementer", axis="coding", needs_width=True, single_pass=False)
    excluded = _route(alias="claude-huge", context_tokens=1_000_000)
    survivor = _route(alias="claude-wide", wide_alias="claude-wide[1m]")
    answer = _answer([excluded, survivor])
    candidates = select_candidates(answer, role)
    assert [c.route.alias for c in candidates] == ["claude-wide"]


# --- required assertion 5: the absolute invariant ---------------------------


def test_max_context_tokens_never_appears_without_disable_compact(
    guidance_doc: dict[str, object],
) -> None:
    answer = parse_guidance(guidance_doc)
    for single_pass in (True, False):
        role = Role(name="probe", axis="coding", single_pass=single_pass)
        for route in answer.routes:
            candidate = build_candidate(route, role)
            has_override = "CLAUDE_CODE_MAX_CONTEXT_TOKENS" in candidate.env
            has_disable = "DISABLE_COMPACT" in candidate.env
            assert has_override == has_disable, (
                route.alias,
                single_pass,
                candidate.env,
            )
            if has_override:
                assert candidate.env["DISABLE_COMPACT"] == "1"
                assert candidate.env["CLAUDE_CODE_MAX_CONTEXT_TOKENS"] == str(
                    route.context_tokens
                )


# --- required assertion 6 ---------------------------------------------------


def test_candidate_order_matches_guidance_order(
    guidance_doc: dict[str, object],
) -> None:
    answer = parse_guidance(guidance_doc)
    candidates = select_candidates(answer, PLAIN)
    assert [c.route.alias for c in candidates] == [r.alias for r in answer.routes]


# --- required assertion 7: no_route names its filter ------------------------


def test_no_route_names_the_not_callable_filter() -> None:
    answer = replace(_answer([]), routes_stated=5, dropped_not_callable=5)
    with pytest.raises(NoRoute, match="not callable"):
        select_candidates(answer, PLAIN)


def test_no_route_names_the_width_filter() -> None:
    narrow_only = _route(context_tokens=200_000)
    answer = _answer([narrow_only])
    with pytest.raises(NoRoute, match="hold a window above"):
        select_candidates(answer, ITERATIVE)


def test_no_route_names_the_min_context_filter() -> None:
    role = Role(name="deep", axis="coding", min_context=900_000)
    route = _route(wide_alias="claude-route-a[1m]", context_tokens=500_000)
    answer = _answer([route])
    with pytest.raises(NoRoute, match="min_context"):
        select_candidates(answer, role)


# --- required assertion 8 ---------------------------------------------------


def test_none_context_tokens_never_satisfies_a_width_requirement() -> None:
    route = _route(context_tokens=None)
    answer = _answer([route])
    with pytest.raises(NoRoute, match="hold a window above"):
        select_candidates(answer, SINGLE_PASS)


def test_none_context_tokens_never_satisfies_min_context() -> None:
    role = Role(name="deep", axis="coding", min_context=1)
    route = _route(wide_alias="claude-route-a[1m]", context_tokens=None)
    answer = _answer([route])
    with pytest.raises(NoRoute, match="min_context"):
        select_candidates(answer, role)


# --- required assertion 9 ---------------------------------------------------


def test_narrow_route_holds_only_narrow_budget_even_if_it_claims_more() -> None:
    route = _route(context_tokens=999_999)
    assert holdable_window(route, PLAIN) == NARROW_BUDGET


# --- candidate_at, for ticket 07's failover walk ----------------------------


def test_candidate_at_indexes_the_ordered_list() -> None:
    routes = [_route(alias="a"), _route(alias="b"), _route(alias="c")]
    answer = _answer(routes)
    candidates = select_candidates(answer, PLAIN)
    assert candidate_at(candidates, 1).route.alias == "b"


def test_candidate_at_past_the_end_raises_no_route() -> None:
    routes = [_route(alias="a")]
    answer = _answer(routes)
    candidates = select_candidates(answer, PLAIN)
    with pytest.raises(NoRoute, match="attempt index"):
        candidate_at(candidates, 5)


# --- min_context on the middle band, per the ticket's out-of-scope note -----


def test_min_context_is_rechecked_locally_even_though_guidance_also_filters() -> (
    None
):
    role = Role(name="deep", axis="coding", min_context=300_000, single_pass=True)
    wide_enough = _route(alias="claude-mid", context_tokens=500_000)
    too_narrow = _route(alias="claude-narrow", context_tokens=200_000)
    answer = _answer([too_narrow, wide_enough])
    candidates = select_candidates(answer, role)
    assert [c.route.alias for c in candidates] == ["claude-mid"]


def test_candidate_is_a_dataclass_with_the_expected_shape() -> None:
    route = _route(wide_alias="claude-route-a[1m]", context_tokens=1_000_000)
    candidate = build_candidate(route, PLAIN)
    assert isinstance(candidate, Candidate)
    assert candidate.route is route
