"""Selection and the width lever.

These tests guard ADR 0005's three-row table and the absolute rule:
`CLAUDE_CODE_MAX_CONTEXT_TOKENS` never appears without `DISABLE_COMPACT`.
"""

from __future__ import annotations

import json
from dataclasses import replace

import pytest

from lane.config import NARROW_BUDGET, AllowanceCap, Role
from lane.guidance import GuidanceAnswer, Route, parse_guidance
from pathlib import Path

from lane import ledger, runs
from tests.conftest import (
    FakeHost,
    guidance_document,
    guidance_route,
    guidance_row,
)

from lane.config import DeclaredModel, Profile
from lane.selection import (
    candidate_for_named_model,
    candidates_for_named_models,
    Candidate,
    NoRoute,
    build_candidate,
    candidate_at,
    describe_candidate,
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
        not_callable_because=None,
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
        schema_version="3.0",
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


def test_an_iterative_reasoning_role_selects_and_gets_no_width_lever() -> None:
    """ADR 0010. Reasoning does not imply a single pass.

    `axis` and `single_pass` are independent, and only `single_pass` gates the
    second width lever. A consuming project read `single_pass = true` on the
    one reasoning Role in the example Map and reported this combination as
    inexpressible.

    It selects. It forgoes the lever, which is the correct result for work
    that reads a file more than once, so the window stays narrow.
    """
    role = Role(name="analyst", axis="reasoning", single_pass=False)
    route = _route(context_tokens=500_000)
    candidates = select_candidates(_answer([route], axis="reasoning"), role)
    assert [c.route.alias for c in candidates] == ["claude-route-a"]
    assert candidates[0].env == {}
    assert candidates[0].window == NARROW_BUDGET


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
    exclude_allowances: tuple[str, ...] = (),
    allowance_caps: tuple[AllowanceCap, ...] = (),
    requires_capabilities: tuple[str, ...] = (),
    fair_use_allowances: tuple[str, ...] = (),
) -> Role:
    return Role(
        name="spender",
        axis="coding",
        cost_bases=bases,
        min_context=min_context,
        needs_width=needs_width,
        single_pass=single_pass,
        exclude_allowances=exclude_allowances,
        allowance_caps=allowance_caps,
        requires_capabilities=requires_capabilities,
        fair_use_allowances=fair_use_allowances,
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
    document = guidance_document(
        [
            guidance_row(
                "model-1",
                [
                    guidance_route(
                        "claude-<provider>-<model>",
                        "provider-a",
                        cost_basis="metered",
                    )
                ],
            )
        ]
    )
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


# --- the allowance guard --------------------------------------------------


def _two_allowances() -> GuidanceAnswer:
    """One row offering the same model on two Allowances, cheapest first."""
    return parse_guidance(
        guidance_document(
            [
                guidance_row(
                    "model-1",
                    [
                        guidance_route("route-on-a", "provider-a"),
                        guidance_route("route-on-b", "provider-b"),
                    ],
                )
            ]
        )
    )


def test_an_excluded_allowance_is_never_a_candidate() -> None:
    """Cost Basis cannot single out a fair-use host from a subscription seat.

    Both read `flat_rate`, so a Role that accepts the basis accepts the host.
    That is the gap this filter closes. See ADR 0008.
    """
    answer = _two_allowances()
    candidates = select_candidates(
        answer, _role_with(("free",), exclude_allowances=("provider:provider-b",))
    )
    assert [c.alias for c in candidates] == ["route-on-a"]


def test_excluding_every_allowance_names_the_filter_and_warns_on_the_key() -> None:
    answer = _two_allowances()
    with pytest.raises(NoRoute) as caught:
        select_candidates(
            answer,
            _role_with(("free",), exclude_allowances=("provider:provider-a", "provider:provider-b")),
        )
    record = caught.value.as_dict()
    assert record["filter"] == "allowance_excluded"
    assert record["offered_allowances"] == ["provider:provider-a", "provider:provider-b"]
    assert record["filter"] == "allowance_excluded"


def test_a_pinned_allowance_keeps_only_its_routes_and_keeps_failover() -> None:
    """Pinning is not the same as Model mode.

    Model mode used to be the only way to choose the Allowance, and it
    dispatched once. Pinning keeps every Route inside the Allowance, so the walk
    survives a refusal.
    """
    answer = parse_guidance(
        guidance_document(
            [
                guidance_row(
                    "model-1",
                    [
                        guidance_route("first-on-a", "provider-a"),
                        guidance_route("route-on-b", "provider-b"),
                        guidance_route("second-on-a", "provider-a"),
                    ],
                )
            ]
        )
    )
    candidates = select_candidates(
        answer, _role_with(("free",)), allowance="provider:provider-a"
    )
    assert [c.alias for c in candidates] == ["first-on-a", "second-on-a"]


def test_pinning_an_allowance_nothing_offers_names_it() -> None:
    answer = _two_allowances()
    with pytest.raises(NoRoute) as caught:
        select_candidates(answer, _role_with(("free",)), allowance="provider:provider-z")
    assert caught.value.as_dict()["filter"] == "allowance"
    assert "provider:provider-z" in str(caught.value)


def test_a_required_capability_a_route_does_not_state_drops_it() -> None:
    answer = parse_guidance(
        guidance_document(
            [
                guidance_row(
                    "model-blind",
                    [guidance_route("no-vision", "provider-a")],
                    capabilities=("chat", "tool_use"),
                ),
                guidance_row(
                    "model-seeing",
                    [guidance_route("has-vision", "provider-b")],
                    capabilities=("chat", "tool_use", "vision"),
                ),
            ]
        )
    )
    candidates = select_candidates(
        answer, _role_with(("free",), requires_capabilities=("vision",))
    )
    assert [c.alias for c in candidates] == ["has-vision"]

    with pytest.raises(NoRoute) as caught:
        select_candidates(
            answer, _role_with(("free",), requires_capabilities=("telepathy",))
        )
    assert caught.value.as_dict()["filter"] == "capabilities"


def test_money_is_filtered_before_the_allowance() -> None:
    """Order matters. A Route the Role may not spend on is never a Candidate.

    Were the allowance filter first, an excluded-allowance refusal could name a
    Route the Role could never have used anyway.
    """
    answer = parse_guidance(
        guidance_document(
            [
                guidance_row(
                    "model-1",
                    [
                        guidance_route(
                            "paid-on-a", "provider-a", cost_basis="metered"
                        ),
                        guidance_route("free-on-b", "provider-b"),
                    ],
                )
            ]
        )
    )
    with pytest.raises(NoRoute) as caught:
        select_candidates(
            answer, _role_with(("free",), exclude_allowances=("provider:provider-b",))
        )
    record = caught.value.as_dict()
    assert record["filter"] == "allowance_excluded"
    assert record["offered_allowances"] == ["provider:provider-b"], (
        "the metered Route on provider-a was dropped on money first, so the"
        " allowance refusal must not offer it as an alternative"
    )


def test_a_dropped_candidate_reports_its_rate_and_where_the_rate_came_from(
    guidance_doc: dict[str, object],
) -> None:
    """A caller replanning needs to know what each dropped Route would draw."""
    answer = parse_guidance(guidance_doc)
    with pytest.raises(NoRoute) as caught:
        select_candidates(answer, _role_with(("free",), min_context=99_000_000))
    dropped = caught.value.as_dict()["dropped"]
    assert isinstance(dropped, list) and dropped
    first = dropped[0]
    assert set(
        (
            "alias",
            "allowance",
            "allowance_source",
            "cost_basis",
            "output_usd_per_1m_tokens",
            "rate_source",
            "rate_is_list_price",
            "score",
            "score_source",
        )
    ) <= set(first)


def test_a_direct_profile_is_one_allowance_named_by_the_profile() -> None:
    """A direct Profile holds one credential, so its name is a true key."""
    profile = Profile(
        name="lane-direct",
        path=Path("/tmp/does-not-matter"),
        kind="direct",
        models=(DeclaredModel(id="a-model", context_tokens=300_000, cost_basis="flat_rate"),),
    )
    candidate = candidate_for_named_model(
        model_id="a-model",
        role=_role_with(("flat_rate",)),
        profile=profile,
        answer=None,
    )
    assert candidate.route.allowance == "lane-direct"
    assert candidate.route.allowance_source == "profile"


def test_a_named_model_on_an_excluded_allowance_is_refused() -> None:
    """Naming a model bypasses scoring, never a guard."""
    answer = _two_allowances()
    with pytest.raises(NoRoute) as caught:
        candidate_for_named_model(
            model_id="route-on-b",
            role=_role_with(("free",), exclude_allowances=("provider:provider-b",)),
            profile=Profile(name="lane-proxy", path=Path("/tmp/x")),
            answer=answer,
        )
    assert caught.value.as_dict()["filter"] == "allowance_excluded"


# --- the model chain -----------------------------------------------------


def test_a_named_chain_keeps_the_callers_order() -> None:
    answer = _two_allowances()
    chain = candidates_for_named_models(
        model_ids=["route-on-b", "route-on-a"],
        role=_role_with(("free",)),
        profile=Profile(name="lane-proxy", path=Path("/tmp/x")),
        answer=answer,
    )
    assert [c.alias for c in chain.candidates] == ["route-on-b", "route-on-a"], (
        "the caller stated the failover order; nothing here re-sorts it"
    )
    assert chain.dropped == ()


def test_a_gone_member_is_dropped_and_the_chain_walks_on() -> None:
    """The reported incident, in one call.

    Measured 2026-07-31, run `…-ja8po2`: a two-model chain resolved `no_route`
    on the first member with 79 Routes on offer, and the fallback was never
    built. A withdrawn model is the event a chain exists for. See ADR 0012.
    """
    answer = _two_allowances()
    chain = candidates_for_named_models(
        model_ids=["never-served", "route-on-a"],
        role=_role_with(("free",)),
        profile=Profile(name="lane-proxy", path=Path("/tmp/x")),
        answer=answer,
    )
    assert [c.alias for c in chain.candidates] == ["route-on-a"]
    assert [d.model_id for d in chain.dropped] == ["never-served"]
    assert chain.dropped[0].filter_name == "model_not_offered"


def test_a_dropped_member_is_never_silent() -> None:
    """The rule ADR 0007 was protecting: a caller that named three models and
    silently received two has lost the fact it most needed."""
    answer = _two_allowances()
    chain = candidates_for_named_models(
        model_ids=["route-on-a", "never-served"],
        role=_role_with(("free",)),
        profile=Profile(name="lane-proxy", path=Path("/tmp/x")),
        answer=answer,
    )
    assert len(chain.dropped) == 1
    assert "never-served" in chain.dropped[0].detail


def test_a_chain_of_only_gone_members_refuses() -> None:
    answer = _two_allowances()
    with pytest.raises(NoRoute) as caught:
        candidates_for_named_models(
            model_ids=["never-served", "also-never-served"],
            role=_role_with(("free",)),
            profile=Profile(name="lane-proxy", path=Path("/tmp/x")),
            answer=answer,
        )
    detail = caught.value.as_dict()
    assert detail["filter"] == "model_not_offered"
    assert "never-served" in str(caught.value)
    assert "also-never-served" in str(caught.value)


def test_a_barred_member_still_refuses_the_whole_chain() -> None:
    """A Role invariant is never routed around, however many models are named.

    The model is served and callable. The Role may not spend on it, which is a
    deterministic fact, so re-dispatching with a corrected chain costs nothing.
    See ADR 0012.
    """
    answer = _two_allowances()
    with pytest.raises(NoRoute) as caught:
        candidates_for_named_models(
            model_ids=["route-on-a", "route-on-b"],
            role=_role_with(("free",), exclude_allowances=("provider:provider-b",)),
            profile=Profile(name="lane-proxy", path=Path("/tmp/x")),
            answer=answer,
        )
    assert caught.value.as_dict()["filter"] == "allowance_excluded"


def test_a_repeated_model_is_refused() -> None:
    answer = _two_allowances()
    with pytest.raises(NoRoute) as caught:
        candidates_for_named_models(
            model_ids=["route-on-a", "route-on-a"],
            role=_role_with(("free",)),
            profile=Profile(name="lane-proxy", path=Path("/tmp/x")),
            answer=answer,
        )
    assert caught.value.as_dict()["filter"] == "model_repeated"


# --- the Reading: reported, never decided on --------------------------------


def test_describe_candidate_carries_headroom_and_tier_unchanged() -> None:
    """The opaque copy. A sub-key this build does not name must survive it."""
    answer = parse_guidance(
        guidance_document(
            [
                guidance_row(
                    "model-1",
                    [
                        guidance_route(
                            "a-route",
                            "provider-a",
                            headroom={
                                "used_percent": 61.0,
                                "an_unnamed_future_subkey": "keep-me",
                            },
                            tier="<seat-tier>",
                        )
                    ],
                )
            ]
        )
    )
    described = describe_candidate(build_candidate(answer.routes[0], PLAIN))
    assert described["headroom"] == {
        "used_percent": 61.0,
        "an_unnamed_future_subkey": "keep-me",
    }
    assert described["tier"] == "<seat-tier>"


def test_describe_candidate_carries_draw_note_and_scale_note_unchanged() -> None:
    """Both notes survive verbatim, the same as `headroom` and `tier`."""
    answer = parse_guidance(
        guidance_document(
            [
                guidance_row(
                    "model-1",
                    [
                        guidance_route(
                            "a-route",
                            "provider-a",
                            draw_note="Preview: draws 10% of the normal rate.",
                            scale_note="Individual/Pro. One quota, no levels.",
                        )
                    ],
                )
            ]
        )
    )
    described = describe_candidate(build_candidate(answer.routes[0], PLAIN))
    assert described["draw_note"] == "Preview: draws 10% of the normal rate."
    assert described["scale_note"] == "Individual/Pro. One quota, no levels."


def test_describe_candidate_reports_absence_of_either_note() -> None:
    route = _route()
    described = describe_candidate(build_candidate(route, PLAIN))
    assert described["draw_note"] is None
    assert described["scale_note"] is None


def test_route_from_declared_states_both_notes_as_none() -> None:
    """A declared model has no Guidance row, so it states no note at all."""
    from lane.selection import _route_from_declared

    declared = DeclaredModel(id="direct-model", context_tokens=100_000, cost_basis="flat_rate")
    profile = Profile(
        name="direct-profile", path=Path("/dev/null"), kind="direct", models=(declared,)
    )
    route = _route_from_declared(declared, profile)
    assert route.draw_note is None
    assert route.scale_note is None


def test_describe_candidate_reports_absence_when_the_route_has_no_reading() -> None:
    route = _route()
    described = describe_candidate(build_candidate(route, PLAIN))
    assert described["headroom"] is None
    assert described["tier"] is None


def test_describe_candidate_reports_a_kept_demotion_so_it_never_looks_ordinary() -> None:
    """A demoted Route survived `parse_guidance`; `describe_candidate` must say why."""
    answer = parse_guidance(
        guidance_document(
            [
                guidance_row(
                    "model-1",
                    [
                        guidance_route(
                            "demoted-route",
                            "provider-a",
                            recommendable=False,
                            not_recommended_because="headroom",
                        )
                    ],
                )
            ]
        )
    )
    described = describe_candidate(build_candidate(answer.routes[0], PLAIN))
    assert described["recommendable"] is False
    assert described["not_recommended_because"] == "headroom"


def test_describe_candidate_reports_the_row_reason_beside_the_route_reason() -> None:
    """`not_callable_because` names why the ROW was kept; report it too."""
    document = guidance_document(
        [
            guidance_row(
                "model-1",
                [
                    guidance_route(
                        "demoted-route",
                        "provider-a",
                        recommendable=False,
                        not_recommended_because="headroom",
                    )
                ],
                callable_now=False,
            )
        ]
    )
    document["rows"][0]["not_callable_because"] = "headroom"
    answer = parse_guidance(document)
    described = describe_candidate(build_candidate(answer.routes[0], PLAIN))
    assert described["not_callable_because"] == "headroom"


def test_the_candidate_order_holds_a_demoted_route_in_place_in_the_middle() -> None:
    """A kept demotion changes no order: it keeps its position in failover order."""
    document = guidance_document(
        [
            guidance_row(
                "model-1",
                [
                    guidance_route("claude-route-a", "provider-a"),
                    guidance_route(
                        "claude-route-b",
                        "provider-b",
                        recommendable=False,
                        not_recommended_because="headroom",
                    ),
                    guidance_route("claude-route-c", "provider-c"),
                ],
            )
        ]
    )
    answer = parse_guidance(document)
    candidates = select_candidates(answer, PLAIN)
    assert [c.alias for c in candidates] == [
        "claude-route-a",
        "claude-route-b",
        "claude-route-c",
    ]


def test_the_candidate_order_is_identical_with_without_and_reversed_readings() -> None:
    """The refusal this feature rests on: Selection never sorts on a Reading.

    Three Guidance answers offer the same three Routes, in the same Guidance
    order, differing only in what each Route's Reading says. The Candidate
    order must be the Guidance order every time.
    """
    aliases = ["claude-route-a", "claude-route-b", "claude-route-c"]

    def _routes(headrooms: list[dict[str, object] | None]) -> list[dict[str, object]]:
        return [
            guidance_route(alias, f"provider-{alias[-1]}", headroom=headroom)
            for alias, headroom in zip(aliases, headrooms)
        ]

    no_readings = parse_guidance(
        guidance_document([guidance_row("model-1", _routes([None, None, None]))])
    )
    ascending = parse_guidance(
        guidance_document(
            [
                guidance_row(
                    "model-1",
                    _routes(
                        [
                            {"used_percent": 10.0},
                            {"used_percent": 50.0},
                            {"used_percent": 90.0},
                        ]
                    ),
                )
            ]
        )
    )
    reversed_readings = parse_guidance(
        guidance_document(
            [
                guidance_row(
                    "model-1",
                    _routes(
                        [
                            {"used_percent": 90.0},
                            {"used_percent": 50.0},
                            {"used_percent": 10.0},
                        ]
                    ),
                )
            ]
        )
    )

    order_none = [c.alias for c in select_candidates(no_readings, PLAIN)]
    order_ascending = [c.alias for c in select_candidates(ascending, PLAIN)]
    order_reversed = [c.alias for c in select_candidates(reversed_readings, PLAIN)]

    assert order_none == aliases
    assert order_ascending == aliases
    assert order_reversed == aliases


def test_a_rejected_cost_basis_stays_rejected_whatever_the_reading_says() -> None:
    """A Reading never overrides the spend guard. See ADR 0006."""
    document = guidance_document(
        [
            guidance_row(
                "model-1",
                [
                    guidance_route(
                        "wide-open-but-metered",
                        "provider-a",
                        cost_basis="metered",
                        headroom={"used_percent": 0.0},
                        tier="<seat-tier>",
                    )
                ],
            )
        ]
    )
    answer = parse_guidance(document)
    with pytest.raises(NoRoute) as caught:
        select_candidates(answer, _role_with(("free", "flat_rate")))
    assert caught.value.as_dict()["filter"] == "cost_basis"


def test_describe_candidate_marks_a_burn_rate_as_a_burn_rate() -> None:
    """A flat-rate rate states relative draw, never a bill.

    One reader builds both the dry run and the `no_route` detail, so the flag
    that stops a caller summing a burn rate into an invoice cannot go missing
    from one of them.
    """
    answer = parse_guidance(
        guidance_document(
            [
                guidance_row(
                    "model-1",
                    [
                        guidance_route(
                            "a-route",
                            "provider-a",
                            cost_basis="flat_rate",
                            output_usd_per_1m_tokens=15,
                            rate_source="reference",
                            rate_is_list_price=True,
                        )
                    ],
                )
            ]
        )
    )
    described = describe_candidate(build_candidate(answer.routes[0], PLAIN))
    assert described["output_usd_per_1m_tokens"] == 15
    assert described["rate_is_list_price"] is True
    assert described["rate_source"] == "reference"
    assert described["allowance"] == "provider:provider-a"
    assert described["allowance_source"] == "guidance"
    assert described["fair_use"] is False


# --- the per-Allowance caps ------------------------------------------------


def test_an_attempt_cap_drops_the_allowance_and_says_the_count_is_partial(
    host: FakeHost, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The cap holds, and the refusal states what the count cannot see.

    A Subagent and a plain `claude` session draw on the same credential and are
    invisible to the ledger. A message that reported the count as the
    provider's ceiling would be a lie. See ADR 0008.
    """
    monkeypatch.setenv("CLAUDE_LANES_STATE_HOME", str(tmp_path / "state"))
    run_dir = runs.runs_root() / "20260728-aaaaaa"
    run_dir.mkdir(parents=True)
    run = runs.Run(
        run_id="20260728-aaaaaa",
        directory=run_dir,
        role="bulk",
        cwd=tmp_path,
        profile="proxy",
        created=host.clock,
    )
    ledger.record_run(run, pid=None)
    ledger.record_attempt_cost(
        run.run_id, 0.0, allowance="provider:provider-a", at=host.clock - 10.0
    )

    answer = _two_allowances()
    capped = _role_with(
        ("free",),
        allowance_caps=(
            AllowanceCap(
                allowance="provider:provider-a",
                max_attempts=1,
                window="24h",
                window_seconds=86_400.0,
            ),
        ),
    )
    candidates = select_candidates(answer, capped, host=host)
    assert [c.alias for c in candidates] == ["route-on-b"], (
        "provider-a reached its Attempt cap, so the walk falls to provider-b"
    )

    both_capped = replace(
        capped,
        allowance_caps=capped.allowance_caps
        + (AllowanceCap(allowance="provider:provider-b", max_concurrency=1),),
    )
    # Occupy provider-b with a live Lane, so both caps are reached at once.
    (run_dir / "meta.json").write_text(
        json.dumps(
            {
                "run_id": run.run_id,
                "role": run.role,
                "cwd": str(run.cwd),
                "profile": run.profile,
                "options": {},
                "created": run.created,
                "pid": 4100,
            }
        ),
        encoding="utf-8",
    )
    host.alive_pids.add(4100)
    ledger.record_attempt_cost(
        run.run_id, 0.0, allowance="provider:provider-b", at=host.clock - 5.0
    )
    with pytest.raises(NoRoute) as caught:
        select_candidates(answer, both_capped, host=host)
    detail = str(caught.value)
    assert caught.value.as_dict()["filter"] == "allowance_cap"
    assert "cap on `lane`" in detail
    assert "never the provider's ceiling" in detail


def test_a_cap_is_skipped_when_no_host_is_given() -> None:
    """A count needs a clock and the ledger, so a pure call cannot apply one."""
    answer = _two_allowances()
    capped = _role_with(
        ("free",),
        allowance_caps=(AllowanceCap(allowance="provider:provider-a", max_concurrency=1),),
    )
    candidates = select_candidates(answer, capped)
    assert [c.alias for c in candidates] == ["route-on-a", "route-on-b"]


# --- fair use --------------------------------------------------------------
#
# Guidance marks an Allowance `fair_use` when it is unmetered with no number
# stating the line. Its `cost_basis` stays truthful about who bills, so money
# alone cannot express the risk. Selection must never fail over into one.


def _with_fair_use() -> GuidanceAnswer:
    """A fair-use Route ranked first, and an ordinary one behind it."""
    return parse_guidance(
        guidance_document(
            [
                guidance_row(
                    "model-1",
                    [
                        guidance_route(
                            "on-the-fair-use-host",
                            "declared",
                            allowance_id="credential:A_KEY",
                            fair_use=True,
                            cost_basis="flat_rate",
                        ),
                        guidance_route("ordinary", "provider-b"),
                    ],
                )
            ]
        )
    )


def test_a_fair_use_route_is_never_failed_over_into() -> None:
    answer = _with_fair_use()
    candidates = select_candidates(answer, _role_with(("free", "flat_rate")))
    assert [c.alias for c in candidates] == ["ordinary"], (
        "the fair-use Route outranked the ordinary one and must still be"
        " dropped: its cost_basis is accepted, and that is not the point"
    )


def test_naming_the_fair_use_allowance_reaches_it() -> None:
    answer = _with_fair_use()
    named = _role_with(
        ("free", "flat_rate"), fair_use_allowances=("credential:A_KEY",)
    )
    assert [c.alias for c in select_candidates(answer, named)] == [
        "on-the-fair-use-host",
        "ordinary",
    ]


def test_pinning_a_fair_use_allowance_names_it() -> None:
    """Pinning is unambiguous, so it is the shortest way to say "run it there"."""
    answer = _with_fair_use()
    candidates = select_candidates(
        answer, _role_with(("free", "flat_rate")), allowance="credential:A_KEY"
    )
    assert [c.alias for c in candidates] == ["on-the-fair-use-host"]


def test_a_fair_use_only_answer_refuses_and_explains_the_flag() -> None:
    answer = parse_guidance(
        guidance_document(
            [
                guidance_row(
                    "model-1",
                    [
                        guidance_route(
                            "only-route",
                            "declared",
                            allowance_id="credential:A_KEY",
                            fair_use=True,
                            cost_basis="flat_rate",
                        )
                    ],
                )
            ]
        )
    )
    with pytest.raises(NoRoute) as caught:
        select_candidates(answer, _role_with(("free", "flat_rate")))
    detail = str(caught.value)
    assert caught.value.as_dict()["filter"] == "fair_use"
    assert "credential:A_KEY" in detail
    assert "cost_basis reads what bills it" in detail, (
        "a caller reading money alone would take this refusal for a mistake"
    )


def test_naming_a_model_is_not_naming_its_allowance() -> None:
    """A caller can know it wants this model and not know the host is fair-use.

    That is the same ignorance the spend guard exists for, so this guard holds
    in Model mode too.
    """
    answer = _with_fair_use()
    profile = Profile(name="lane-proxy", path=Path("/tmp/x"))
    with pytest.raises(NoRoute) as caught:
        candidate_for_named_model(
            model_id="on-the-fair-use-host",
            role=_role_with(("free", "flat_rate")),
            profile=profile,
            answer=answer,
        )
    assert caught.value.as_dict()["filter"] == "fair_use"

    allowed = candidate_for_named_model(
        model_id="on-the-fair-use-host",
        role=_role_with(("free", "flat_rate"), fair_use_allowances=("credential:A_KEY",)),
        profile=profile,
        answer=answer,
    )
    assert allowed.alias == "on-the-fair-use-host"


def test_a_route_reports_fair_use_so_a_caller_can_see_it() -> None:
    answer = _with_fair_use()
    described = describe_candidate(build_candidate(answer.routes[0], PLAIN))
    assert described["fair_use"] is True
    assert described["allowance"] == "credential:A_KEY"
    assert described["allowance_source"] == "guidance"
    assert described["cost_basis"] == "flat_rate", (
        "the basis stays truthful about who bills; the flag carries the risk"
    )


def test_an_older_document_without_the_field_reads_as_not_fair_use() -> None:
    """The sibling adds a field without raising `schema_version`.

    So a new field must be optional here, or `lane` breaks on a document its
    own version pin called supported.
    """
    document = guidance_document(
        [guidance_row("model-1", [guidance_route("only-route", "provider-a")])]
    )
    del document["rows"][0]["routes"][0]["fair_use"]
    del document["rows"][0]["routes"][0]["allowance_id"]
    route = parse_guidance(document).routes[0]
    assert route.fair_use is False
    assert route.allowance == "provider-a"
    assert route.allowance_source == "provider_id"


def test_the_coarse_key_warning_fires_only_where_the_key_is_coarse() -> None:
    """Guidance names the credential now, so most refusals are exact.

    Warning about `provider_id` on an exact key would teach a caller to
    distrust a key that is right.
    """
    exact = parse_guidance(
        guidance_document(
            [
                guidance_row(
                    "model-1",
                    [
                        guidance_route(
                            "only-route", "declared", allowance_id="credential:A_KEY"
                        )
                    ],
                )
            ]
        )
    )
    with pytest.raises(NoRoute) as named:
        select_candidates(
            exact, _role_with(("free",), exclude_allowances=("credential:A_KEY",))
        )
    assert "provider_id names a provider" not in str(named.value)

    document = guidance_document(
        [guidance_row("model-1", [guidance_route("only-route", "provider-a")])]
    )
    del document["rows"][0]["routes"][0]["allowance_id"]
    with pytest.raises(NoRoute) as coarse:
        select_candidates(
            parse_guidance(document),
            _role_with(("free",), exclude_allowances=("provider-a",)),
        )
    assert "provider_id names a provider" in str(coarse.value), (
        "an older proxy still publishes no key, and the fallback must say so"
    )


def test_a_chain_re_derives_when_a_gone_member_returns() -> None:
    """Selection runs per Attempt, so a drop is never permanent.

    A model Gone at Attempt 1 and offered again at Attempt 2 is back in the
    chain, because nothing caches the earlier answer.
    """
    role = _role_with(("free",))
    profile = Profile(name="lane-proxy", path=Path("/tmp/x"))

    first = candidates_for_named_models(
        model_ids=["route-on-b", "route-on-a"],
        role=role,
        profile=profile,
        answer=_two_allowances(),
    )
    assert [c.alias for c in first.candidates] == ["route-on-b", "route-on-a"]

    # The world changes: `route-on-b` is no longer offered.
    without_b = parse_guidance(
        guidance_document(
            [guidance_row("model-a", [guidance_route("route-on-a", "provider-a")])]
        )
    )
    second = candidates_for_named_models(
        model_ids=["route-on-b", "route-on-a"],
        role=role,
        profile=profile,
        answer=without_b,
    )
    assert [c.alias for c in second.candidates] == ["route-on-a"]
    assert [d.model_id for d in second.dropped] == ["route-on-b"]

    # And back again. Nothing remembers the drop.
    third = candidates_for_named_models(
        model_ids=["route-on-b", "route-on-a"],
        role=role,
        profile=profile,
        answer=_two_allowances(),
    )
    assert [c.alias for c in third.candidates] == ["route-on-b", "route-on-a"]
    assert third.dropped == ()


def test_an_all_gone_chain_still_names_every_member_it_dropped() -> None:
    """A caller that named three models and lost all three learns which."""
    with pytest.raises(NoRoute) as caught:
        candidates_for_named_models(
            model_ids=["gone-one", "gone-two"],
            role=_role_with(("free",)),
            profile=Profile(name="lane-proxy", path=Path("/tmp/x")),
            answer=_two_allowances(),
        )

    assert [entry.model_id for entry in caught.value.dropped_models] == [
        "gone-one",
        "gone-two",
    ]
    dropped = caught.value.as_dict()["dropped_models"]
    assert isinstance(dropped, list) and len(dropped) == 2
