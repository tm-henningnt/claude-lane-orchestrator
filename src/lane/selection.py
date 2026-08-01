"""Choose a Route and choose the width lever.

Selection turns a Guidance answer and a Role into an ordered Candidate list.
Route order is failover order. Nothing here re-sorts it. See ADR 0005 and
the spec section "Selection".

Warning: `CLAUDE_CODE_MAX_CONTEXT_TOKENS` alone is silent. It does not
widen the Lane and it reports no error. This module sets it only together
with `DISABLE_COMPACT`, in one function, so the two can never diverge.

Everything here is a pure function over data except `select_for_role`,
which calls Guidance through the Host.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from typing import Sequence

from lane.config import NARROW_BUDGET, DeclaredModel, Profile, Role
from lane.errors import LaneError
from lane.guidance import GuidanceAnswer, Route, fetch_guidance
from lane.host import Host

# The harness reads its context budget from the model name, and this suffix is
# what tells it to use the model's full window. It is a harness convention, so it
# works against any endpoint. The proxy mints Aliases carrying it; it does not own
# it. Measured 2026-07-27: a session straight to Anthropic on a model id ending in
# this suffix held a 1,000,000-token window.
WIDE_SUFFIX = "[1m]"

# Appended to a fair-use refusal. The Cost Basis of such a Route is truthful and
# says nothing about the risk, so a caller reading money alone would take the
# refusal for a mistake.
_FAIR_USE_NOTE = (
    "A fair-use Allowance is unmetered with no number stating the line, so its "
    "cost_basis reads what bills it and is not the part that matters. Name it "
    "in the Role's fair_use_allowances, or pin it with --allowance, the way "
    "`metered` and `passthrough` must each be named. Pace bulk work there."
)

# Appended to an allowance refusal when the key came from `provider_id` rather
# than from Guidance. Such a key names a provider and not a credential, so it
# collapses every declared Route into one bucket, and excluding the bucket
# excludes every credential inside it. A caller must be told, or it will read a
# coarse refusal as a precise one. See ADR 0008.
#
# Measured 2026-07-28: the sibling now publishes `allowance_id` on every Route,
# so this note is unreachable against a current proxy. It stays for an older one.
_COARSE_KEY_NOTE = (
    "Warning: read allowance_source before you act on this. A key from "
    "provider_id names a provider, not a credential, so it collapses every "
    "Route the operator declared into one bucket."
)


class NoRoute(LaneError):
    """No Route satisfies the Role.

    This is a fact about the world, not a broken tool. It carries the filter
    that emptied the list and the withdrawal facts a caller needs to replan
    its other queued work. See ADR 0006.
    """

    def __init__(
        self,
        message: str,
        *,
        filter_name: str = "unknown",
        answer: GuidanceAnswer | None = None,
        accepted_cost_bases: tuple[str, ...] = (),
        offered_cost_bases: tuple[str, ...] = (),
        dropped: tuple[Candidate, ...] = (),
        dropped_models: tuple["DroppedModel", ...] = (),
    ) -> None:
        super().__init__(message)
        self.filter_name = filter_name
        # Named chain members the world took away before the refusal. A caller
        # that named three models and lost all three must still learn which.
        self.dropped_models = dropped_models
        self.accepted_cost_bases = accepted_cost_bases
        self.offered_cost_bases = offered_cost_bases
        # What the emptying filter threw away. A caller replanning needs to know
        # which Allowances were on offer and what each would have drawn.
        self.dropped = dropped
        self.withdrawn = answer.withdrawn if answer else ()
        self.warnings = answer.warnings if answer else ()
        self.removed_last_run = answer.removed_last_run if answer else ()
        self.derived_at = answer.derived_at if answer else None
        self.routes_stated = answer.routes_stated if answer else 0

    def as_dict(self) -> dict[str, object]:
        """The document a caller reads to replan."""
        refills = sorted(
            {
                str(entry["refills_at"])
                for entry in self.withdrawn
                if entry.get("refills_at")
            }
        )
        return {
            "filter": self.filter_name,
            "detail": str(self),
            "routes_stated": self.routes_stated,
            "accepted_cost_bases": list(self.accepted_cost_bases),
            "offered_cost_bases": list(self.offered_cost_bases),
            "offered_allowances": sorted(
                {candidate.route.allowance for candidate in self.dropped}
            ),
            "dropped": [describe_candidate(c) for c in self.dropped],
            "withdrawn": list(self.withdrawn),
            "earliest_refill_at": refills[0] if refills else None,
            "dropped_models": [entry.as_dict() for entry in self.dropped_models],
            "removed_last_run": list(self.removed_last_run),
            "guidance_warnings": list(self.warnings),
            "guidance_derived_at": self.derived_at,
        }


# The one filter that means "the world changed", rather than "you may not have
# this". A member failing it is a Gone Model: dropped, named and walked past. A
# member failing anything else is a Barred Model and refuses the whole chain.
# See ADR 0012 and the two entries in CONTEXT.md.
GONE_FILTER = "model_not_offered"


@dataclass(frozen=True)
class DroppedModel:
    """One member a chain could not build, and why.

    `stage` and `refills_at` come from Guidance's `routeless` list, where it
    names the Alias. `stage` names what blocked the Offering; `refills_at`
    states when a recorded quota exhaustion clears. Both are `None` where
    Guidance lists no entry for the Alias, which happens for an id a bulk
    filter dropped. `litellm-maintainer explain <offering-or-alias>` answers
    for one this list omits.

    Warning: `refills_at: null` never means "it returns immediately". It means
    no reset time was stated.
    """

    model_id: str
    filter_name: str
    detail: str
    stage: str | None = None
    refills_at: str | None = None

    def as_dict(self) -> dict[str, str | None]:
        return {
            "model": self.model_id,
            "filter": self.filter_name,
            "detail": self.detail,
            "stage": self.stage,
            "refills_at": self.refills_at,
        }


def routeless_entry(
    model_id: str, answer: GuidanceAnswer | None
) -> dict[str, object] | None:
    """The `routeless` entry naming this Alias, or None.

    Read by Alias. An entry states no Alias where none can be derived, and a
    bulk-dropped Offering is left out of the list by design, so a miss here is
    never proof the Offering is unknown.
    """
    if answer is None:
        return None
    for entry in answer.routeless:
        if entry.get("alias") == model_id:
            return entry
    return None


@dataclass(frozen=True)
class NamedChain:
    """What a named chain resolved to: the survivors, and what was dropped.

    `dropped` is never silent and never inferred. A caller reads it to learn
    that the walk it is about to watch is shorter than the one it asked for.
    """

    candidates: list[Candidate]
    dropped: tuple[DroppedModel, ...] = ()


@dataclass(frozen=True)
class Candidate:
    """One Route, with the Alias to dispatch to and the environment to add.

    `window` is the number of tokens this Candidate can actually hold. It
    is `NARROW_BUDGET` unless a Wide Alias or the compaction-off pair
    raises it. Read `window`, not `route.context_tokens`, to judge a
    Candidate; a Route can claim a large window it cannot deliver.
    """

    route: Route
    alias: str
    env: dict[str, str]
    window: int | None


def describe_candidate(candidate: Candidate) -> dict[str, object]:
    """One Candidate, as the dict a caller reads before it spends.

    Warning: a rate whose `rate_is_list_price` is true is a burn rate, never a
    bill. On a flat-rate Route it states the relative draw on an allowance that
    is already paid for. Rank on it; never sum it into an invoice.

    `headroom` is copied from the Route unchanged: an opaque mapping, or
    `None` when the Route stated no Reading. Never read a key inside it here
    beyond what the caller does on its own; this function does not parse it.
    `tier` is the scale label beside it, and is absent on most Routes that do
    carry a Reading.

    `scale_note` and `draw_note` are copied unchanged too, both prose, both
    usually `None`. `scale_note` says how big the Allowance is, where the
    vendor sells no level for `tier` to name. `draw_note` says how fast this
    Offering empties the Allowance, which is the field that tells two
    Offerings on one pool apart when every rate field reads `null`. Print
    both verbatim; rank nothing by either.

    `recommendable` and `not_recommended_because` are copied unchanged too.
    Most Candidates carry `recommendable: true` and no reason. A Candidate
    carrying `recommendable: false` survived `parse_guidance` only because its
    `not_recommended_because` read `"headroom"` — a demotion kept, not a fault
    fixed. Reporting the two fields here is what tells a caller and a later
    reviewer that a kept Candidate was demoted, not ordinary.

    `excluded` and `not_served_at` are copied unchanged too. An Excluded
    Offering stays in the proxy's config and stops being recommended, so
    `available` no longer moves for it. `not_served_at` is the time the running
    proxy last refused this Alias as one it does not serve; `None` there means
    no such refusal was recorded, never that the Alias is known good. Nothing
    measures the positive. Judge its age as a Reading's age is judged, and
    decide nothing from it.

    `not_callable_because` is the same report at the ROW level: a Candidate
    carrying `callable_now: false` survived only because its row's
    `not_callable_because` read `"headroom"`, meaning every Route in that row
    was demoted by a Reading and none was measured and refused.
    """
    route = candidate.route
    return {
        "alias": candidate.alias,
        "allowance": route.allowance,
        "allowance_source": route.allowance_source,
        "fair_use": route.fair_use,
        "cost_basis": route.cost_basis,
        "headroom": route.headroom,
        "tier": route.tier,
        "scale_note": route.scale_note,
        "draw_note": route.draw_note,
        "recommendable": route.recommendable,
        "excluded": route.excluded,
        "not_served_at": route.not_served_at,
        "not_recommended_because": route.not_recommended_because,
        "not_callable_because": route.not_callable_because,
        "input_usd_per_1m_tokens": route.input_usd_per_1m_tokens,
        "output_usd_per_1m_tokens": route.output_usd_per_1m_tokens,
        "rate_source": route.rate_source,
        "rate_is_list_price": route.rate_is_list_price,
        "score": route.score,
        "score_source": route.score_source,
        "capabilities": list(route.capabilities),
        "context_tokens": route.context_tokens,
        "max_output_tokens": route.max_output_tokens,
        "window": candidate.window,
        "compaction": "off" if candidate.env else "on",
    }


def _width_lever_applies(route: Route, role: Role) -> bool:
    """Whether rule 2 of ADR 0005 applies to this Route and Role.

    Rule 2 needs no Wide Alias, a stated width above `NARROW_BUDGET`, and
    a single-pass Role. Compaction removal is safe only for a Role that
    reads once and answers once.
    """
    return (
        route.wide_alias is None
        and role.single_pass
        and route.context_tokens is not None
        and route.context_tokens > NARROW_BUDGET
    )


def _can_hold_width(route: Route, role: Role) -> bool:
    """Whether this Route can hold a window above `NARROW_BUDGET`.

    True when the Route has a Wide Alias, or when rule 2 applies. A large
    `context_tokens` on a plain Alias with a non-single-pass Role cannot
    deliver, so it does not count.
    """
    return route.wide_alias is not None or _width_lever_applies(route, role)


def holdable_window(route: Route, role: Role) -> int | None:
    """The window this Route and Role combination can actually hold.

    A Wide Alias holds the Route's stated `context_tokens`. The
    compaction-off case holds the same field. Everything else holds
    `NARROW_BUDGET`, whatever `context_tokens` claims.
    """
    if route.wide_alias is not None:
        return route.context_tokens
    if _width_lever_applies(route, role):
        return route.context_tokens
    return NARROW_BUDGET


def _env_for(route: Route, role: Role) -> dict[str, str]:
    """The environment a Candidate adds.

    A Wide Alias needs no environment; the Alias alone carries the width.
    Rule 2 sets `DISABLE_COMPACT` and `CLAUDE_CODE_MAX_CONTEXT_TOKENS`
    together, in this one place, so neither is ever set alone.
    """
    if route.wide_alias is not None:
        return {}
    if _width_lever_applies(route, role):
        assert route.context_tokens is not None
        return {
            "DISABLE_COMPACT": "1",
            "CLAUDE_CODE_MAX_CONTEXT_TOKENS": str(route.context_tokens),
        }
    return {}


def build_candidate(route: Route, role: Role) -> Candidate:
    """Build one Candidate from one Route, per the ADR 0005 table."""
    alias = route.wide_alias if route.wide_alias is not None else route.alias
    return Candidate(
        route=route,
        alias=alias,
        env=_env_for(route, role),
        window=holdable_window(route, role),
    )


def select_candidates(
    answer: GuidanceAnswer,
    role: Role,
    *,
    host: Host | None = None,
    allowance: str | None = None,
) -> list[Candidate]:
    """Filter Guidance Routes to the ordered Candidate list for a Role.

    Build a Candidate per Route, in Guidance order, then apply each filter in
    this order: Cost Basis, the pinned Allowance, excluded Allowances, the
    per-Allowance caps, required capabilities, width, minimum context.

    Money stays first. A Route the Role may not spend on is never a Candidate,
    whatever else it offers.

    Raise `NoRoute`, naming the filter, when a stage empties the list. Never
    relax the Role's requirement to keep a Candidate alive.

    Pass `host` to apply the per-Allowance caps; without it the cap stage is
    skipped, because a count needs a clock and the ledger. Pass `allowance` to
    pin one Allowance, which the caller chose. Nothing here re-sorts: `lane`
    never spreads load across Allowances. See ADR 0006.
    """
    candidates = [build_candidate(route, role) for route in answer.routes]
    if not candidates:
        if answer.routes_stated == 0:
            raise NoRoute(
                f"no route: Guidance offered no Route at all for axis "
                f"{answer.axis!r}. Every Route is withdrawn, or the proxy "
                "serves none for this axis. Read "
                "`litellm-maintainer entitlements --json` for what is "
                "withheld and when it refills.",
                filter_name="guidance_offered_nothing",
                answer=answer,
            )
        raise NoRoute(
            f"no route: Guidance named {answer.routes_stated} route(s) for "
            f"axis {answer.axis!r}, and all {answer.dropped_not_callable} "
            "were withdrawn: not callable now, or unavailable. Read "
            "`litellm-maintainer entitlements --json` for when they refill.",
            filter_name="all_routes_withdrawn",
            answer=answer,
        )

    # Money first. A Route the Role may not spend on is never a Candidate,
    # whatever else it offers. See ADR 0006.
    allowed = set(role.cost_bases)
    affordable = [c for c in candidates if c.route.cost_basis in allowed]
    if not affordable:
        offered = sorted({c.route.cost_basis for c in candidates})
        raise NoRoute(
            f"no route: {len(candidates)} route(s) were callable for axis "
            f"{answer.axis!r}, but none has a Cost Basis role {role.name!r} "
            f"accepts. The Role accepts {', '.join(sorted(allowed))}; the "
            f"callable Routes offer {', '.join(offered)}. Widen cost_bases, "
            "or wait for a refill.",
            filter_name="cost_basis",
            answer=answer,
            accepted_cost_bases=tuple(sorted(allowed)),
            offered_cost_bases=tuple(offered),
            dropped=tuple(candidates),
        )
    candidates = affordable

    if allowance is not None:
        pinned = [c for c in candidates if c.route.allowance == allowance]
        if not pinned:
            raise NoRoute(
                f"no route: {len(candidates)} affordable route(s) were callable "
                f"for axis {answer.axis!r}, and none is on allowance "
                f"{allowance!r}. The callable Routes are on "
                f"{_allowances_of(candidates)}.",
                filter_name="allowance",
                answer=answer,
                dropped=tuple(candidates),
            )
        candidates = pinned

    if role.exclude_allowances:
        barred = set(role.exclude_allowances)
        permitted = [c for c in candidates if c.route.allowance not in barred]
        if not permitted:
            raise NoRoute(
                f"no route: every affordable Route for axis {answer.axis!r} is "
                f"on an allowance role {role.name!r} excludes. It excludes "
                f"{', '.join(sorted(barred))}; the callable Routes are on "
                f"{_allowances_of(candidates)}. "
                + _coarse_note_for(candidates),
                filter_name="allowance_excluded",
                answer=answer,
                dropped=tuple(candidates),
            )
        candidates = permitted

    named = _named_fair_use(role, allowance)
    unnamed = [c for c in candidates if c.route.fair_use and c.route.allowance not in named]
    if unnamed:
        kept = [c for c in candidates if c not in unnamed]
        if not kept:
            raise NoRoute(
                f"no route: every remaining Route for axis {answer.axis!r} is on "
                f"a fair-use allowance role {role.name!r} has not named: "
                f"{', '.join(sorted({c.route.allowance for c in unnamed}))}. "
                + _FAIR_USE_NOTE,
                filter_name="fair_use",
                answer=answer,
                dropped=tuple(unnamed),
            )
        candidates = kept

    if host is not None and role.allowance_caps:
        candidates = _apply_caps(candidates, role, answer, host)

    if role.requires_capabilities:
        required = set(role.requires_capabilities)
        capable = [
            c for c in candidates if required.issubset(set(c.route.capabilities))
        ]
        if not capable:
            offered_caps = sorted(
                {cap for c in candidates for cap in c.route.capabilities}
            )
            raise NoRoute(
                f"no route: {len(candidates)} route(s) survived the allowance "
                f"filters for axis {answer.axis!r}, but none states every "
                f"capability role {role.name!r} requires. It requires "
                f"{', '.join(sorted(required))}; the callable Routes state "
                f"{', '.join(offered_caps) or 'none'}. Guidance reports a "
                "capability per model, and a Route the operator declared may "
                "state none at all.",
                filter_name="capabilities",
                answer=answer,
                dropped=tuple(candidates),
            )
        candidates = capable

    if role.needs_width:
        callable_count = len(candidates)
        wide_enough = [c for c in candidates if _can_hold_width(c.route, role)]
        if not wide_enough:
            raise NoRoute(
                f"no route: {callable_count} route(s) were callable for "
                f"axis {answer.axis!r}, but none can hold a window above "
                f"{NARROW_BUDGET}. Role {role.name!r} needs width; a Route "
                "needs a wide_alias, or single_pass plus a context_tokens "
                "above the narrow budget.",
                filter_name="needs_width",
                answer=answer,
                dropped=tuple(candidates),
            )
        candidates = wide_enough

    if role.min_context is not None:
        floor = role.min_context
        met_floor = [
            c for c in candidates if c.window is not None and c.window >= floor
        ]
        if not met_floor:
            raise NoRoute(
                f"no route: {len(candidates)} route(s) survived the width "
                f"filter for axis {answer.axis!r}, but none holds at least "
                f"min_context={floor} for role {role.name!r}.",
                filter_name="min_context",
                answer=answer,
                dropped=tuple(candidates),
            )
        candidates = met_floor

    return candidates


def _coarse_note_for(candidates: Sequence[Candidate]) -> str:
    """The coarse-key warning, but only where a key is actually coarse.

    Guidance publishes `allowance_id` now, so most refusals name a real
    credential. Warning about `provider_id` there would teach a caller to
    distrust a key that is exact.
    """
    if any(c.route.allowance_source == "provider_id" for c in candidates):
        return _COARSE_KEY_NOTE
    return ""


def _named_fair_use(role: Role, allowance: str | None) -> set[str]:
    """The fair-use Allowances this Dispatch has named, so may reach.

    A Role names one in `fair_use_allowances`. Pinning with `--allowance` names
    one too: pinning is unambiguous, and it is the shortest way to say "run this
    one there". Nothing else counts, because failing over into a fair-use host
    is exactly what the flag exists to stop.
    """
    named = set(role.fair_use_allowances)
    if allowance is not None:
        named.add(allowance)
    return named


def _allowances_of(candidates: Sequence[Candidate]) -> str:
    """The Allowances a Candidate list covers, with each key's source."""
    seen = {
        f"{c.route.allowance} (from {c.route.allowance_source})"
        for c in candidates
    }
    return ", ".join(sorted(seen))


def _apply_caps(
    candidates: list[Candidate],
    role: Role,
    answer: GuidanceAnswer,
    host: Host,
) -> list[Candidate]:
    """Drop a Candidate whose Allowance has reached one of the Role's caps.

    Read each cap against the ledger. A concurrency cap counts Lanes in flight
    on the Allowance now. An Attempt cap counts Attempts inside the cap's own
    window.

    Warning: both counts cover this tool's own Dispatches only. Anything else
    drawing on the same credential is invisible here, so a cap that is not
    reached does not prove headroom. See ADR 0008.
    """
    from lane import ledger

    kept: list[Candidate] = []
    reasons: list[str] = []
    for candidate in candidates:
        allowance = candidate.route.allowance
        cap = role.cap_for(allowance)
        if cap is None:
            kept.append(candidate)
            continue
        if cap.max_concurrency is not None:
            in_flight = ledger.lanes_in_flight_on(host, allowance)
            if in_flight >= cap.max_concurrency:
                reasons.append(
                    f"{allowance}: {in_flight} Lane(s) in flight, cap "
                    f"{cap.max_concurrency}"
                )
                continue
        if cap.max_attempts is not None and cap.window_seconds is not None:
            made = ledger.attempts_on(host, allowance, cap.window_seconds)
            if made >= cap.max_attempts:
                reasons.append(
                    f"{allowance}: {made} Attempt(s) in the last "
                    f"{cap.window}, cap {cap.max_attempts}"
                )
                continue
        kept.append(candidate)

    if not kept:
        raise NoRoute(
            f"no route: every remaining Route for axis {answer.axis!r} is on an "
            f"allowance that has reached a cap role {role.name!r} declares. "
            + "; ".join(reasons)
            + ". Warning: a cap counts this tool's own Dispatches only, so it "
            "is a cap on `lane` and never the provider's ceiling. Wait for the "
            "window to clear, raise the cap, or name another allowance.",
            filter_name="allowance_cap",
            answer=answer,
            dropped=tuple(candidates),
        )
    return kept


def candidate_at(candidates: Sequence[Candidate], index: int) -> Candidate:
    """The Candidate for one attempt, by failover index.

    Ticket 07's failover walk indexes this list directly. Raise `NoRoute`
    when the walk runs past the last Candidate.
    """
    try:
        return candidates[index]
    except IndexError:
        raise NoRoute(
            f"no route: attempt index {index} has no Candidate; "
            f"only {len(candidates)} route(s) survived Selection."
        ) from None


def select_for_role(
    host: Host,
    role: Role,
    *,
    allowance: str | None = None,
) -> list[Candidate]:
    """Fetch Guidance for a Role and return its ordered Candidate list.

    This is the one function in this module that calls the Host. It asks
    Guidance for the Role's axis, cost preference and minimum context,
    then applies `select_candidates`. Guidance is called per Attempt and
    never cached; re-derive it fresh every time this runs.
    """
    answer = fetch_guidance(
        host, role.axis, prefer=role.prefer
    )
    return select_candidates(answer, role, host=host, allowance=allowance)


def candidate_for_named_model(
    *,
    model_id: str,
    role: Role,
    profile: Profile,
    answer: GuidanceAnswer | None,
    max_context: int | None = None,
    allowance: str | None = None,
) -> Candidate:
    """Build the one Candidate for a model the caller named.

    Model mode. This performs no scoring and no ranking: the caller chose. It
    still applies every guard that is not about choosing. See ADR 0007.

    Warning: naming a model bypasses scoring, never the spend guard. A model
    whose Cost Basis the Role does not accept is refused here.

    The window comes from the first source that answers: `max_context` from the
    caller, then Guidance for a proxy Alias, then the Profile's declaration for
    a direct model, then the harness default.
    """
    if profile.is_direct:
        declared = profile.model(model_id)
        if declared is None:
            known = ", ".join(entry.id for entry in profile.models)
            raise NoRoute(
                f"no route: profile {profile.name!r} declares no model "
                f"{model_id!r}. It declares: {known}. A direct Profile is "
                "never scored by Guidance, so a model must be declared to be "
                "used.",
                filter_name="model_not_declared",
            )
        route: Route = _route_from_declared(declared, profile)
    else:
        found = _find_route(model_id, answer)
        if found is None:
            raise NoRoute(
                f"no route: Guidance offers no callable Route for model "
                f"{model_id!r} on profile {profile.name!r}. It is withdrawn, "
                "or the proxy no longer serves it.",
                filter_name="model_not_offered",
                answer=answer,
            )
        route = found

    if route.cost_basis not in set(role.cost_bases):
        raise NoRoute(
            f"no route: model {model_id!r} has cost_basis "
            f"{route.cost_basis!r}, which role {role.name!r} does not accept. "
            f"The Role accepts {', '.join(sorted(role.cost_bases))}. Widen "
            "cost_bases for this Dispatch to spend on it.",
            filter_name="cost_basis",
            answer=answer,
            accepted_cost_bases=tuple(sorted(role.cost_bases)),
            offered_cost_bases=(route.cost_basis,),
        )

    if route.allowance in set(role.exclude_allowances):
        raise NoRoute(
            f"no route: model {model_id!r} is on allowance "
            f"{route.allowance!r} (from {route.allowance_source}), which role "
            f"{role.name!r} excludes. "
            + (
                _COARSE_KEY_NOTE
                if route.allowance_source == "provider_id"
                else ""
            ),
            filter_name="allowance_excluded",
            answer=answer,
        )

    # Naming a model is not naming its Allowance. A caller can know it wants
    # this model and not know the host is fair-use, exactly as it can not know
    # what the model costs. So this guard holds in Model mode, like the spend
    # guard beside it.
    if route.fair_use and route.allowance not in _named_fair_use(role, allowance):
        raise NoRoute(
            f"no route: model {model_id!r} is on fair-use allowance "
            f"{route.allowance!r}, which role {role.name!r} has not named. "
            + _FAIR_USE_NOTE,
            filter_name="fair_use",
            answer=answer,
        )

    missing = set(role.requires_capabilities) - set(route.capabilities)
    if missing:
        raise NoRoute(
            f"no route: model {model_id!r} states no "
            f"{', '.join(sorted(missing))} capability, and role {role.name!r} "
            f"requires it. The model states "
            f"{', '.join(route.capabilities) or 'none'}.",
            filter_name="capabilities",
            answer=answer,
        )

    candidate = build_candidate(route, role)
    if max_context is not None:
        candidate = _with_stated_window(candidate, max_context, role)

    window = candidate.window or 0
    floor = role.min_context
    if role.needs_width and window <= NARROW_BUDGET:
        raise NoRoute(
            f"no route: model {model_id!r} holds only {window} tokens, and "
            f"role {role.name!r} needs width. Pass --max-context when the "
            "window is known but unreadable, or name a wider model.",
            filter_name="needs_width",
            answer=answer,
        )
    if floor is not None and window < floor:
        raise NoRoute(
            f"no route: model {model_id!r} holds {window} tokens, below the "
            f"min_context={floor} that role {role.name!r} requires.",
            filter_name="min_context",
            answer=answer,
        )
    return candidate


def candidates_for_named_models(
    *,
    model_ids: Sequence[str],
    role: Role,
    profile: Profile,
    answer: GuidanceAnswer | None,
    max_context: int | None = None,
    allowance: str | None = None,
) -> NamedChain:
    """Build the ordered Candidate list for the models the caller named.

    Model mode with failover. Keep the caller's order: it stated the failover
    order, and nothing here scores or re-sorts.

    A member splits by cause. A **Gone Model** — one Guidance no longer offers
    a callable Route for — is dropped, recorded in `dropped`, and the chain
    walks on without it. A **Barred Model** — one a Role forbids, or one whose
    own properties fail the work — refuses the whole Dispatch.

    Warning: nothing here is ever dropped in silence. A caller that named three
    models and silently received two has lost the fact it most needed, and
    would read a walk over two Routes as a walk over three. That is what
    `dropped` is for, and it is why a Barred Model still refuses: routing
    around a Role invariant would hide that the Role refused the caller's own
    instruction.

    Controlling which Allowance drains no longer costs failover. Before this,
    naming a model was the only way to choose the Allowance, and a named model
    dispatched once. See ADR 0007 and ADR 0012.
    """
    if not model_ids:
        raise NoRoute(
            "no route: --model was given no model id.",
            filter_name="model_not_named",
            answer=answer,
        )
    seen: set[str] = set()
    candidates: list[Candidate] = []
    dropped: list[DroppedModel] = []
    for model_id in model_ids:
        if model_id in seen:
            raise NoRoute(
                f"no route: --model names {model_id!r} twice. A repeated model "
                "is not a second Route, so the walk would retry one refusal.",
                filter_name="model_repeated",
                answer=answer,
            )
        seen.add(model_id)
        try:
            candidates.append(
                candidate_for_named_model(
                    model_id=model_id,
                    role=role,
                    profile=profile,
                    answer=answer,
                    max_context=max_context,
                    allowance=allowance,
                )
            )
        except NoRoute as exc:
            if exc.filter_name != GONE_FILTER:
                # Barred. The Role forbids this model, or the model lacks a
                # property the work needs. Both are deterministic, so the
                # caller must learn its own instruction was refused.
                raise
            listed = routeless_entry(model_id, answer)
            dropped.append(
                DroppedModel(
                    model_id=model_id,
                    filter_name=exc.filter_name,
                    detail=str(exc),
                    stage=(
                        None if listed is None else str(listed.get("stage"))
                    ),
                    refills_at=(
                        None
                        if listed is None or listed.get("refills_at") is None
                        else str(listed.get("refills_at"))
                    ),
                )
            )

    if not candidates:
        raise NoRoute(
            "no route: every model --model named is gone. "
            + "; ".join(entry.detail for entry in dropped),
            filter_name=GONE_FILTER,
            answer=answer,
            dropped_models=tuple(dropped),
        )
    return NamedChain(candidates=candidates, dropped=tuple(dropped))


def _find_route(model_id: str, answer: GuidanceAnswer | None) -> Route | None:
    """Find a callable Route whose Alias or Wide Alias the caller named."""
    if answer is None:
        return None
    for route in answer.routes:
        if model_id in (route.alias, route.wide_alias):
            return route
    return None


def _route_from_declared(declared: DeclaredModel, profile: Profile) -> Route:
    """Present a declared model in the shape the width table already reads.

    A declared id that already carries the wide suffix is its own Wide Alias.
    The suffix is a harness convention, not a proxy invention: the harness reads
    it from the model name and widens the budget, whatever endpoint answers. So a
    direct Profile reaches a wide window the same way a proxy Profile does.

    That matters beyond tidiness. Treating such a model as narrow would make a
    Single-Pass Role add the variable pair, and the pair turns compaction off. A
    model that already had its full window *with* compaction would lose it for
    nothing.
    """
    wide = declared.id if declared.id.endswith(WIDE_SUFFIX) else None
    return Route(
        alias=declared.id,
        wide_alias=wide,
        context_tokens=declared.context_tokens,
        callable_now=True,
        # A declared model has no row: the caller named it, so it is always
        # callable and states no row-level withdrawal reason.
        not_callable_because=None,
        available=True,
        cost_basis=declared.cost_basis,
        entitlement="declared",
        provider_id=profile.name,
        offering_id=f"{profile.name}:{declared.id}",
        canonical_model_id=declared.id,
        display_name=declared.id,
        score=None,
        reason=None,
        refills_at=None,
        # A direct Profile is one credential, so the Profile name is a true
        # allowance key rather than the `provider_id` fallback.
        allowance_is_profile=True,
        # A declared model has no Guidance row, so nothing states either note.
        scale_note=None,
        draw_note=None,
    )


def _with_stated_window(
    candidate: Candidate, max_context: int, role: Role
) -> Candidate:
    """Apply a window the caller stated, rebuilding the width lever for it."""
    route = replace(candidate.route, context_tokens=max_context)
    return build_candidate(route, role)
