"""Read Guidance and flatten it to an ordered Route list.

Guidance is the sibling project's answer to "which model should I use". It
is the only contract between the two projects. See
`docs/adr/0001-guidance-json-is-the-only-contract.md`.

This module reads `schema_version` and fails loudly on an unsupported
major. It never guesses at a field Guidance did not send. Everything here
is a pure function over data except the one call to the Host.
"""

from __future__ import annotations

import json
from lane.errors import LaneError
from dataclasses import dataclass, field
from typing import Any, Mapping

from lane.host import Host

# The major versions of the Guidance schema this module understands.
# A document at any other major raises rather than being parsed by guess.
#
# Major 2 is not kept. It stated none of the fields below, and a build that
# accepted both would have to treat every one of them as optional. That is the
# guessing ADR 0001 forbids. An older sibling now fails loudly instead.
SUPPORTED_SCHEMA_MAJORS = ("3",)

TOOL_NAME = "litellm-maintainer"


class GuidanceError(LaneError):
    """Guidance could not be read or parsed."""


class UnsupportedSchema(GuidanceError):
    """The document's `schema_version` major is not one this module knows."""


@dataclass(frozen=True)
class Route:
    """One way to reach one model, in the order Guidance stated it.

    That order is the failover order. Nothing here re-sorts it.
    """

    alias: str
    wide_alias: str | None
    context_tokens: int | None
    callable_now: bool
    available: bool
    cost_basis: str
    entitlement: str
    provider_id: str
    offering_id: str
    canonical_model_id: str
    display_name: str
    score: float | None
    reason: str | None
    refills_at: str | None

    # Served and callable, but a recorded quota exhaustion has not cleared, so
    # the Route will refuse. Some Routes bill to the calling client's own
    # credential, so one caller draining an allowance must not remove the Alias
    # for everyone else. That is why `available` can stay true here.
    #
    # `recommendable` also goes false for a Route Guidance only demoted: its
    # `not_recommended_because` then reads `"headroom"`, a REPORT built from a
    # Reading, not a measured refusal. ADR 0009 forbids `lane` from refusing a
    # Dispatch on a Reading, so a Route demoted for that reason alone is kept.
    # See `parse_guidance` for the exact rule.
    recommendable: bool = True
    exhausted: bool = False

    # An Excluded Offering stays in the proxy's config and stops being
    # recommended. Since the sibling's ADR 0014 an exclusion no longer removes
    # an Alias, because every config write restarts the proxy and ends every
    # session in flight. So `available` stays true where it used to go false,
    # and `recommendable` is the field that moves. Read `recommendable`; never
    # gate on `available`.
    excluded: bool = False

    # When the running proxy last refused this Alias as one it does not serve.
    # `None` means no such refusal was recorded, and never that the Alias is
    # known good: nothing measures the positive, because the proxy states "not
    # served" only on a failed call and the sibling's Prober bypasses the proxy
    # entirely. Judge its age the way a Reading's age is judged. Report it and
    # decide nothing from it.
    not_served_at: str | None = None

    # What a draw on this Route costs, per million tokens.
    #
    # Warning: a rate with `rate_is_list_price` true is a burn rate, never a
    # bill. It states the relative draw on a flat-rate allowance. Never sum such
    # a rate into an invoice. `rate_source` says where the figure came from:
    # `feed`, `reference` (another vendor's price for the same model) or
    # `operator`. Rank on any of the three; bill from none of them.
    input_usd_per_1m_tokens: float | None = None
    output_usd_per_1m_tokens: float | None = None
    rate_source: str | None = None
    rate_is_list_price: bool = False
    max_output_tokens: int | None = None

    # The row's scores on every axis, and where the score came from: `feed`,
    # `reference` (the same model served elsewhere) or absent when nothing
    # scores this model. A `reference` score describes the model, so rank it
    # exactly as a `feed` score.
    scores: Mapping[str, float | None] = field(default_factory=dict)
    score_source: str | None = None
    capabilities: tuple[str, ...] = ()

    # The credential a draw on this Route bills to.
    #
    # Guidance states this on every Route now. Measured 2026-08-01: 78 of 78.
    # Where an older proxy states none, `allowance` falls back to `provider_id`,
    # which names a provider and not a credential, and collapses every Route the
    # operator declared into one bucket. Read `allowance_source` before you
    # treat the key as a credential. See ADR 0008.
    allowance_id: str | None = None
    # A direct Profile is one credential by definition, so its Profile name is
    # a true allowance key rather than a fallback.
    allowance_is_profile: bool = False

    # This Allowance is unmetered under a fair-use clause, with no number
    # stating the line. Its `cost_basis` still reads what bills it, usually
    # `flat_rate`, because that is truthful about the money. The flag is the
    # part that is not safe: a Route here must be named, never failed over into.
    fair_use: bool = False

    # A Reading: one report of how drawn this Route's Allowance is, as a
    # hand-mapped source measured it. Read defensively, the same way as
    # `allowance_id` and `fair_use` above.
    #
    # This is an opaque mapping. Copy it whole; never build a typed structure
    # over it and never read a key beyond `used_percent`. The sibling raises
    # `schema_version` when a field changes meaning or leaves, never when one
    # arrives, so a structure this build enumerates would silently drop the
    # next field it adds.
    #
    # Absence means unmeasured. It is never zero and never free capacity.
    headroom: Mapping[str, Any] | None = None
    # The scale label beside the Reading, such as a seat tier. A share is
    # scale-free on its own; this says what it is a share of. Guidance leaves
    # it absent on most Routes that do carry a Reading, so absence here is the
    # common case, not a fault.
    tier: str | None = None

    # How big the Allowance is, in prose, where the vendor sells no level for
    # `tier` to name. Some vendors sell one fixed price with one quota and no
    # levels at all, so a caller reading a share would have no scale to read
    # it against. `None` means the operator stated none, never that the
    # Allowance has no scale. Print it verbatim; parse nothing out of it.
    scale_note: str | None = None

    # How fast this Offering empties the Allowance, in prose, beside every
    # sibling Offering on the same pool. `tier` and `scale_note` say which
    # Allowance; this says which Offering inside it draws fastest. Every rate
    # field above can read `null` for a subscription Offering the Feed prices
    # at nothing, so this is sometimes the only field that tells two Offerings
    # on one pool apart. `None` means the operator stated none, never that the
    # draw is ordinary. Print it verbatim; rank nothing by it; never localise
    # a time inside it, because the operator states one in UTC for that
    # reason.
    draw_note: str | None = None

    # The coarse withdrawal category, beside the specific `reason` above. The
    # specific reason is strictly better today; the category is what a caller
    # reads the day the sibling withdraws a Route on a full Reading, because
    # that day the specific reason is absent.
    not_recommended_because: str | None = None

    # The same coarse category, one level up: why the ROW reports
    # `callable_now: false`, or `None` when it is true. Same value set as
    # `not_recommended_because`: `null`, `"health"`, `"exhausted"`,
    # `"headroom"`. `"headroom"` means every Route in this row is demoted only
    # by a Reading, and each Route is still `available` and not `exhausted`.
    # See `parse_guidance` for the exact rule.
    not_callable_because: str | None = None

    @property
    def allowance(self) -> str:
        """The key this Route's draw is counted against."""
        return self.allowance_id or self.provider_id

    @property
    def allowance_source(self) -> str:
        """Where the allowance key came from. Never report the key alone."""
        if self.allowance_id:
            return "guidance"
        if self.allowance_is_profile:
            return "profile"
        return "provider_id"


@dataclass(frozen=True)
class GuidanceAnswer:
    """A parsed Guidance document, flattened to an ordered Route list."""

    schema_version: str
    axis: str
    derived_at: str
    warnings: tuple[str, ...]
    removed_last_run: tuple[str, ...]
    routes: tuple[Route, ...]
    # Guidance stated this many Routes before any filter ran. Selection needs
    # both numbers to say which filter emptied the candidate list.
    routes_stated: int = 0
    dropped_not_callable: int = 0
    # Every withdrawn Route, with why it went and when it returns. Only
    # `quota_exhausted` carries a refill time, so only that shape says when to
    # try again. See the Withdrawn Route entry in CONTEXT.md.
    withdrawn: tuple[dict[str, object], ...] = ()
    # Every Offering the sibling holds that carries no Route, with the stage
    # that blocked it. Read it to learn why a named Alias resolved to nothing,
    # and whether it returns.
    #
    # Warning: a bulk filter is excluded from this list by design, so an id
    # absent here is not proof the Offering is unknown. Measured 2026-08-01:
    # 54 entries, against 619 had bulk drops been listed. Run
    # `litellm-maintainer explain <offering-or-alias>` for one the list omits.
    routeless: tuple[dict[str, object], ...] = ()


def build_command(axis: str, *, prefer: str | None = None) -> list[str]:
    """Build the Guidance command line for one axis.

    Add `--prefer` only when a tier is asked for.

    Warning: never pass `--min-context` here. Selection re-checks the window
    locally, because Guidance filters on `context_tokens` and the middle band
    cannot honour that number. Filtering in both places also makes an empty
    list ambiguous: the message then blames Guidance for a list this tool's
    own constraint emptied.
    """
    cmd = [TOOL_NAME, "guidance", "--for", axis, "--json"]
    if prefer is not None:
        cmd.extend(["--prefer", prefer])
    return cmd


def _major(schema_version: str) -> str:
    return str(schema_version).split(".", 1)[0]


def _field(mapping: dict[str, Any], key: str, where: str) -> Any:
    """Read a field the schema promises.

    The major version is checked before any field is read. So a field that
    is absent here means the sibling project changed the schema without
    changing the version. Report that plainly instead of raising a KeyError.
    """
    try:
        return mapping[key]
    except KeyError:
        raise GuidanceError(
            f"Guidance {where} has no {key!r} field."
            f" The schema changed without a version change."
        ) from None


def _row_routes(row: dict[str, Any]) -> list[Route]:
    canonical_model_id = _field(row, "canonical_model_id", "row")
    display_name = _field(row, "display_name", "row")
    score = _field(row, "score", "row")
    callable_now = _field(row, "callable_now", "row")
    # Read with `.get`: the sibling shipped this field additively, under the
    # same major, on 2026-07-29. A document from before that date states
    # `callable_now` and nothing beside it, so `None` here must mean "this
    # document does not say", never "this row is callable".
    not_callable_because = row.get("not_callable_because")
    score_source = _field(row, "score_source", "row")
    scores = dict(_field(row, "scores", "row") or {})
    capabilities = tuple(_field(row, "capabilities", "row") or ())
    routes: list[Route] = []
    for raw in _field(row, "routes", "row"):
        where = f"route {raw.get('alias', '<unnamed>')!r}"
        routes.append(
            Route(
                alias=_field(raw, "alias", where),
                wide_alias=_field(raw, "wide_alias", where),
                context_tokens=_field(raw, "context_tokens", where),
                callable_now=callable_now,
                not_callable_because=not_callable_because,
                available=_field(raw, "available", where),
                excluded=bool(raw.get("excluded", False)),
                not_served_at=raw.get("not_served_at"),
                cost_basis=_field(raw, "cost_basis", where),
                entitlement=raw.get("entitlement", ""),
                provider_id=_field(raw, "provider_id", where),
                offering_id=raw.get("offering_id", ""),
                canonical_model_id=canonical_model_id,
                display_name=display_name,
                score=score,
                reason=raw.get("reason"),
                refills_at=raw.get("refills_at"),
                recommendable=_field(raw, "recommendable", where),
                exhausted=_field(raw, "exhausted", where),
                input_usd_per_1m_tokens=_field(
                    raw, "input_usd_per_1m_tokens", where
                ),
                output_usd_per_1m_tokens=_field(
                    raw, "output_usd_per_1m_tokens", where
                ),
                rate_source=_field(raw, "rate_source", where),
                rate_is_list_price=_field(raw, "rate_is_list_price", where),
                max_output_tokens=_field(raw, "max_output_tokens", where),
                scores=scores,
                score_source=score_source,
                capabilities=capabilities,
                # Read both with `.get`, and keep reading them that way.
                #
                # The sibling raises `schema_version` when a field changes
                # meaning or leaves, never when one arrives. So a field added
                # after this build must be optional here, or `lane` breaks on a
                # document its own version pin called supported. Both of these
                # arrived that way on 2026-07-28, against major 3.
                #
                # `allowance_id` is the credential a draw bills to. ADR 0008
                # records why this tool must never rebuild it from an Alias.
                allowance_id=raw.get("allowance_id"),
                fair_use=bool(raw.get("fair_use", False)),
                # Read defensively, the same way as the two fields above.
                headroom=raw.get("headroom"),
                tier=raw.get("tier"),
                scale_note=raw.get("scale_note"),
                draw_note=raw.get("draw_note"),
                not_recommended_because=raw.get("not_recommended_because"),
            )
        )
    return routes


def parse_guidance(document: dict[str, Any]) -> GuidanceAnswer:
    """Parse a Guidance document into an ordered Route list.

    Check `schema_version` first. Raise `UnsupportedSchema` on an unknown
    major. Flatten `rows` in order, keeping route order inside each row.
    Drop a Route when `available` is false, or `recommendable` is false for
    any reason except `not_recommended_because == "headroom"`, or
    `callable_now` is false for any reason except `not_callable_because ==
    "headroom"`.

    Warning: `recommendable` is the one of the three that does not follow from
    the others, and it is the only one to gate on. A Route can be served and
    callable by exact Alias and still refuse, because a recorded quota
    exhaustion has not cleared. Keeping such a Route would burn an Attempt on a
    refusal this tool was told about in advance.

    That test is no longer the inert guard it once was. The sibling's ADR 0014
    stopped an exclusion from removing an Alias, because every config write
    restarts the proxy and ends every session in flight. So an Excluded
    Offering now stays in the config and only stops being recommended.
    Measured 2026-08-01: 6 of 78 Routes read `available: true` with
    `recommendable: false`, and NO Route read `available: false`. A caller
    gating on `available` would now pick 6 Routes known to be failing.

    A Route demoted only for `"headroom"` is the one exception, and it is kept
    rather than dropped. That value means Guidance's own `demote_at_full`
    setting saw the Route's Binding Window read 100% and reports it. It is a
    REPORT built from a Reading, not a measured refusal, so dropping it would
    let `lane` refuse a Dispatch on a Reading, which ADR 0009 forbids. Every
    other value `not_recommended_because` carries, including `null` and any
    value this build does not know, still drops the Route: an unstated or
    unrecognised reason is read as a measured refusal, not as a report to trust.

    `callable_now` is a field of the ROW, not of one Route: it goes false the
    moment every Route in the row is demoted, so a row held back purely by
    Readings reads exactly like a row every Route of which was measured and
    refused. Guidance answers that with `not_callable_because`, on the same
    value set as `not_recommended_because`. The rule at the row level is the
    same conservative rule as at the Route level: `"headroom"` means every
    Route here is demoted only by a Reading, and each one is still `available`
    and not `exhausted`, so the row is exempted from the `callable_now` gate.
    `null`, `"health"`, `"exhausted"` and any value this build does not know
    still drop every Route in the row: an unstated or unrecognised reason is
    not evidence of a report. Exempting a row from the `callable_now` gate does
    not exempt its Routes from the per-Route `recommendable` rule above; a
    mixed row keeps only the Routes that rule also keeps.
    """
    schema_version = document["schema_version"]
    major = _major(schema_version)
    if major not in SUPPORTED_SCHEMA_MAJORS:
        supported = ", ".join(SUPPORTED_SCHEMA_MAJORS)
        raise UnsupportedSchema(
            f"Guidance schema_version {schema_version!r} is unsupported;"
            f" this build reads major {supported}"
        )

    routes: list[Route] = []
    withdrawn: list[dict[str, object]] = []
    stated = 0
    dropped = 0
    for row in _field(document, "rows", "document"):
        for route in _row_routes(row):
            stated += 1
            # A Route's own reason decides it. The row's reason decides nothing.
            #
            # The sibling guarantees `callable_now` is false exactly when every
            # Route in the row carries a non-null `not_recommended_because`. So
            # the per-Route test below already covers every Route in an
            # uncallable row, and a row-level test would only be able to
            # over-reach. It did: a row states its MEASURED cause, because a
            # fact outranks a report, and such a row can still hold one Route
            # that no measurement touched. Gating on the row dropped that Route
            # too, which refused a Dispatch on a Reading. See ADR 0009.
            demoted_only_for_headroom = (
                not route.recommendable
                and route.not_recommended_because == "headroom"
            )
            # The guarantee above makes this unreachable, so it is a guard and
            # not a rule. A Route in an uncallable row that states no reason
            # would contradict the guarantee. Drop it, because a reason with no
            # name is not evidence that nothing was measured.
            uncallable_and_silent = (
                not route.callable_now and route.not_recommended_because is None
            )
            if (
                uncallable_and_silent
                or not route.available
                or (not route.recommendable and not demoted_only_for_headroom)
            ):
                dropped += 1
                withdrawn.append(
                    {
                        "alias": route.alias,
                        "allowance": route.allowance,
                        "allowance_source": route.allowance_source,
                        "cost_basis": route.cost_basis,
                        "reason": route.reason,
                        "not_recommended_because": route.not_recommended_because,
                        "not_callable_because": route.not_callable_because,
                        "refills_at": route.refills_at,
                        "callable_now": route.callable_now,
                        "available": route.available,
                        "recommendable": route.recommendable,
                        "exhausted": route.exhausted,
                    }
                )
                continue
            routes.append(route)

    client_advisory = document.get("client_advisory") or {}
    removed_last_run = client_advisory.get("removed_last_run") or []

    return GuidanceAnswer(
        schema_version=schema_version,
        axis=document["axis"],
        derived_at=document["derived_at"],
        warnings=tuple(document.get("warnings") or []),
        removed_last_run=tuple(removed_last_run),
        routes=tuple(routes),
        routes_stated=stated,
        dropped_not_callable=dropped,
        withdrawn=tuple(withdrawn),
        routeless=tuple(document.get("routeless") or ()),
    )


def fetch_guidance(
    host: Host,
    axis: str,
    *,
    prefer: str | None = None,
) -> GuidanceAnswer:
    """Run Guidance through the Host and return the parsed answer.

    Raise `GuidanceError` when the tool exits non-zero or emits text that
    is not JSON.
    """
    cmd = build_command(axis, prefer=prefer)
    captured = host.capture(cmd)
    if not captured.ok:
        stderr = captured.stderr.strip()
        detail = f": {stderr}" if stderr else ""
        raise GuidanceError(
            f"{TOOL_NAME} guidance exited {captured.exit_code}{detail}"
        )
    try:
        document = json.loads(captured.stdout)
    except json.JSONDecodeError as exc:
        raise GuidanceError(
            f"{TOOL_NAME} guidance did not emit valid JSON: {exc}"
        ) from exc
    if not isinstance(document, dict):
        raise GuidanceError(
            f"{TOOL_NAME} guidance emitted JSON that is not an object"
        )
    return parse_guidance(document)
