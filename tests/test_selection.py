"""Selection and the width lever.

These tests guard ADR 0005's three-row table and the absolute rule:
`CLAUDE_CODE_MAX_CONTEXT_TOKENS` never appears without `DISABLE_COMPACT`.
"""

from __future__ import annotations

from dataclasses import replace

import pytest

from lane.config import NARROW_BUDGET, Role
from lane.guidance import GuidanceAnswer, Route, parse_guidance
from pathlib import Path

from lane.config import Profile
from lane.selection import (
    candidate_for_named_model,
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
    allowed = set(PLAIN.cost_bases)
    expected = [r.alias for r in answer.routes if r.cost_basis in allowed]
    assert [c.route.alias for c in candidates] == expected
    assert expected, "the fixture must leave some affordable Route"
    assert len(expected) < len(answer.routes), (
        "the fixture must also hold a Route the default Cost Bases exclude,"
        " so this test proves the filter keeps Guidance order rather than"
        " merely passing everything through"
    )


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


# --- Cost Basis: money outranks fit (ADR 0006) -------------------------------


def _role_with(
    bases: tuple[str, ...],
    *,
    min_context: int | None = None,
    needs_width: bool = False,
    single_pass: bool = False,
) -> Role:
    return Role(
        name="spender",
        axis="coding",
        cost_bases=bases,
        min_context=min_context,
        needs_width=needs_width,
        single_pass=single_pass,
    )


def test_a_route_the_role_may_not_pay_for_is_never_a_candidate(
    guidance_doc: dict[str, object],
) -> None:
    answer = parse_guidance(guidance_doc)
    candidates = select_candidates(answer, _role_with(("free",)))
    assert candidates, "the fixture holds free Routes"
    assert {c.route.cost_basis for c in candidates} == {"free"}


def test_the_default_role_reaches_no_marginal_cost_only() -> None:
    """Regression. The first default included passthrough, the direct-bill tier.

    Measured 2026-07-27: one trivial Dispatch to a passthrough Route cost
    2.93 USD. Real money must be named, never inherited from a default.
    """
    from lane.config import DEFAULT_COST_BASES

    assert set(DEFAULT_COST_BASES) == {"free", "flat_rate"}
    assert "passthrough" not in DEFAULT_COST_BASES
    assert "metered" not in DEFAULT_COST_BASES
    assert "unknown" not in DEFAULT_COST_BASES


def test_no_route_names_the_cost_basis_filter() -> None:
    """The message must say money, not "no route".

    An inline document keeps this deterministic: the real fixture offers every
    Cost Basis, so no request to it can empty the list on cost alone.
    """
    document = {
        "schema_version": "2",
        "axis": "coding",
        "derived_at": "2026-07-27T00:00:00+00:00",
        "warnings": [],
        "client_advisory": {"removed_last_run": []},
        "rows": [
            {
                "canonical_model_id": "vendor-a/model-1",
                "display_name": "Model 1",
                "score": 50.0,
                "callable_now": True,
                "routes": [
                    {
                        "alias": "claude-<provider>-<model>",
                        "wide_alias": None,
                        "context_tokens": 200000,
                        "available": True,
                        "cost_basis": "metered",
                        "entitlement": "per_model",
                        "provider_id": "provider-a",
                        "offering_id": "provider-a:model-1",
                        "reason": None,
                        "refills_at": None,
                    }
                ],
            }
        ],
    }
    answer = parse_guidance(document)
    with pytest.raises(NoRoute) as caught:
        select_candidates(answer, _role_with(("free", "flat_rate")))
    detail = str(caught.value)
    record = caught.value.as_dict()
    assert record["filter"] == "cost_basis"
    assert record["accepted_cost_bases"] == ["flat_rate", "free"]
    assert record["offered_cost_bases"] == ["metered"]
    assert "Cost Basis" in detail
    assert "wait for a refill" in detail


def test_the_no_route_document_carries_what_a_replan_needs(
    guidance_doc: dict[str, object],
) -> None:
    """The caller must be able to invalidate its other queued work."""
    answer = parse_guidance(guidance_doc)
    with pytest.raises(NoRoute) as caught:
        select_candidates(answer, _role_with(("free",), min_context=99_000_000))
    document = caught.value.as_dict()
    assert document["filter"] == "min_context"
    assert document["withdrawn"], "withdrawn Routes reach the caller"
    assert document["earliest_refill_at"], "so does the soonest refill"
    assert document["guidance_derived_at"], "and when Guidance was read"
    assert "accepted_cost_bases" in document


# --- Model mode: the caller chooses, the guards remain (ADR 0007) ------------


def _direct_profile(tmp: Path) -> Profile:
    from lane.config import DeclaredModel

    return Profile(
        name="direct-a",
        path=tmp,
        kind="direct",
        models=(
            DeclaredModel(id="native-wide", context_tokens=983_616, cost_basis="flat_rate"),
            DeclaredModel(id="native-narrow", context_tokens=32_768, cost_basis="metered"),
        ),
    )


def _proxy_profile(tmp: Path) -> Profile:
    return Profile(name="proxy", path=tmp, kind="proxy")


def test_a_direct_model_needs_no_guidance(tmp_path: Path) -> None:
    """Guidance never heard of it, so Model mode must not consult Guidance."""
    candidate = candidate_for_named_model(
        model_id="native-wide",
        role=_role_with(("flat_rate",), single_pass=True),
        profile=_direct_profile(tmp_path),
        answer=None,
    )
    assert candidate.alias == "native-wide"
    assert candidate.window == 983_616
    assert candidate.env.get("DISABLE_COMPACT") == "1"
    assert candidate.env.get("CLAUDE_CODE_MAX_CONTEXT_TOKENS") == "983616"


def test_a_direct_model_that_is_not_declared_is_refused(tmp_path: Path) -> None:
    with pytest.raises(NoRoute) as caught:
        candidate_for_named_model(
            model_id="never-declared",
            role=_role_with(("flat_rate",)),
            profile=_direct_profile(tmp_path),
            answer=None,
        )
    assert caught.value.filter_name == "model_not_declared"
    assert "native-wide" in str(caught.value), "the message lists what is declared"


def test_naming_a_model_never_bypasses_the_spend_guard(tmp_path: Path) -> None:
    """ADR 0007. A caller may pin a model, not pin its way onto real money."""
    with pytest.raises(NoRoute) as caught:
        candidate_for_named_model(
            model_id="native-narrow",  # declared as metered
            role=_role_with(("free", "flat_rate")),
            profile=_direct_profile(tmp_path),
            answer=None,
        )
    assert caught.value.filter_name == "cost_basis"
    assert caught.value.offered_cost_bases == ("metered",)


def test_a_named_proxy_alias_is_validated_against_guidance(
    guidance_doc: dict[str, object], tmp_path: Path
) -> None:
    answer = parse_guidance(guidance_doc)
    wanted = next(r for r in answer.routes if r.cost_basis == "free")
    candidate = candidate_for_named_model(
        model_id=wanted.alias,
        role=_role_with(("free",)),
        profile=_proxy_profile(tmp_path),
        answer=answer,
    )
    assert candidate.route.alias == wanted.alias


def test_a_named_proxy_alias_guidance_does_not_offer_is_refused(
    guidance_doc: dict[str, object], tmp_path: Path
) -> None:
    answer = parse_guidance(guidance_doc)
    with pytest.raises(NoRoute) as caught:
        candidate_for_named_model(
            model_id="claude-<provider>-<withdrawn>",
            role=_role_with(("free",)),
            profile=_proxy_profile(tmp_path),
            answer=answer,
        )
    assert caught.value.filter_name == "model_not_offered"
    assert "withdrawn" in str(caught.value)


def test_a_stated_window_beats_what_the_tool_can_read(tmp_path: Path) -> None:
    """The caller may know a window this tool cannot."""
    candidate = candidate_for_named_model(
        model_id="native-narrow",
        role=_role_with(("metered",), single_pass=True),
        profile=_direct_profile(tmp_path),
        answer=None,
        max_context=400_000,
    )
    assert candidate.window == 400_000
    assert candidate.env["CLAUDE_CODE_MAX_CONTEXT_TOKENS"] == "400000"
    assert "DISABLE_COMPACT" in candidate.env, "the pair still moves together"


def test_a_named_model_too_narrow_for_the_role_is_refused(tmp_path: Path) -> None:
    with pytest.raises(NoRoute) as caught:
        candidate_for_named_model(
            model_id="native-narrow",
            role=_role_with(("metered",), needs_width=True),
            profile=_direct_profile(tmp_path),
            answer=None,
        )
    assert caught.value.filter_name == "needs_width"


def test_the_pair_never_appears_half_set_in_model_mode(tmp_path: Path) -> None:
    """The ADR 0005 invariant must hold on this path too."""
    profile = _direct_profile(tmp_path)
    for model in profile.models:
        for single_pass in (True, False):
            for stated in (None, 500_000):
                try:
                    candidate = candidate_for_named_model(
                        model_id=model.id,
                        role=_role_with(
                            (model.cost_basis,), single_pass=single_pass
                        ),
                        profile=profile,
                        answer=None,
                        max_context=stated,
                    )
                except NoRoute:
                    continue
                assert ("CLAUDE_CODE_MAX_CONTEXT_TOKENS" in candidate.env) == (
                    "DISABLE_COMPACT" in candidate.env
                ), f"{model.id}, single_pass={single_pass}, stated={stated}"


def test_a_declared_wide_id_is_its_own_wide_alias(tmp_path: Path) -> None:
    """Regression. The suffix is a harness convention, not a proxy invention.

    Measured 2026-07-27: a session straight to Anthropic, on a model id ending in
    the wide suffix, held a 1,000,000-token window. Treating such a model as
    narrow made a Single-Pass Role add the variable pair, and the pair turns
    compaction off — so a model that already had its full window with compaction
    would have lost it for nothing.
    """
    from lane.config import DeclaredModel

    profile = Profile(
        name="direct-b",
        path=tmp_path,
        kind="direct",
        models=(
            DeclaredModel(
                id="a-model[1m]", context_tokens=1_000_000, cost_basis="flat_rate"
            ),
        ),
    )
    candidate = candidate_for_named_model(
        model_id="a-model[1m]",
        role=_role_with(("flat_rate",), single_pass=True),
        profile=profile,
        answer=None,
    )
    assert candidate.alias == "a-model[1m]"
    assert candidate.window == 1_000_000
    assert candidate.env == {}, (
        "a model that is already wide must not lose compaction to the pair"
    )
