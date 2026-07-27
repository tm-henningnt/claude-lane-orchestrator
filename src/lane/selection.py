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

from lane.errors import LaneError
from dataclasses import dataclass
from typing import Sequence

from lane.config import NARROW_BUDGET, Role
from lane.guidance import GuidanceAnswer, Route, fetch_guidance
from lane.host import Host


class NoRoute(LaneError):
    """No Candidate survived Selection.

    The message names the filter that emptied the list. Selection never
    relaxes the Role's requirement to find something.
    """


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


def select_candidates(answer: GuidanceAnswer, role: Role) -> list[Candidate]:
    """Filter Guidance Routes to the ordered Candidate list for a Role.

    Build a Candidate per Route, in Guidance order. When the Role needs
    width, drop a Candidate that cannot hold above `NARROW_BUDGET`. When
    the Role states a minimum context, drop a Candidate below it. Raise
    `NoRoute`, naming the filter, when a stage empties the list. Never
    relax the Role's requirement to keep a Candidate alive.
    """
    candidates = [build_candidate(route, role) for route in answer.routes]
    if not candidates:
        raise NoRoute(
            "no route: Guidance named "
            f"{answer.routes_stated} route(s) for axis {answer.axis!r}, "
            f"of which {answer.dropped_not_callable} were not callable; "
            "none remained callable and available."
        )

    if role.needs_width:
        callable_count = len(candidates)
        wide_enough = [c for c in candidates if _can_hold_width(c.route, role)]
        if not wide_enough:
            raise NoRoute(
                f"no route: {callable_count} route(s) were callable for "
                f"axis {answer.axis!r}, but none can hold a window above "
                f"{NARROW_BUDGET}. Role {role.name!r} needs width; a Route "
                "needs a wide_alias, or single_pass plus a context_tokens "
                "above the narrow budget."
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
                f"min_context={floor} for role {role.name!r}."
            )
        candidates = met_floor

    return candidates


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
) -> list[Candidate]:
    """Fetch Guidance for a Role and return its ordered Candidate list.

    This is the one function in this module that calls the Host. It asks
    Guidance for the Role's axis, cost preference and minimum context,
    then applies `select_candidates`. Guidance is called per Attempt and
    never cached; re-derive it fresh every time this runs.
    """
    answer = fetch_guidance(
        host, role.axis, prefer=role.prefer, min_context=role.min_context
    )
    return select_candidates(answer, role)
