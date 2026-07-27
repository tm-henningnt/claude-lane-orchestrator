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
from dataclasses import dataclass
from typing import Any

from lane.host import Host

# The major versions of the Guidance schema this module understands.
# A document at any other major raises rather than being parsed by guess.
SUPPORTED_SCHEMA_MAJORS = ("2",)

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
    routes: list[Route] = []
    for raw in _field(row, "routes", "row"):
        where = f"route {raw.get('alias', '<unnamed>')!r}"
        routes.append(
            Route(
                alias=_field(raw, "alias", where),
                wide_alias=_field(raw, "wide_alias", where),
                context_tokens=_field(raw, "context_tokens", where),
                callable_now=callable_now,
                available=_field(raw, "available", where),
                cost_basis=_field(raw, "cost_basis", where),
                entitlement=raw.get("entitlement", ""),
                provider_id=_field(raw, "provider_id", where),
                offering_id=raw.get("offering_id", ""),
                canonical_model_id=canonical_model_id,
                display_name=display_name,
                score=score,
                reason=raw.get("reason"),
                refills_at=raw.get("refills_at"),
            )
        )
    return routes


def parse_guidance(document: dict[str, Any]) -> GuidanceAnswer:
    """Parse a Guidance document into an ordered Route list.

    Check `schema_version` first. Raise `UnsupportedSchema` on an unknown
    major. Flatten `rows` in order, keeping route order inside each row.
    Drop a Route when `callable_now` is false or `available` is false.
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
            if not route.callable_now or not route.available:
                dropped += 1
                withdrawn.append(
                    {
                        "alias": route.alias,
                        "cost_basis": route.cost_basis,
                        "reason": route.reason,
                        "refills_at": route.refills_at,
                        "callable_now": route.callable_now,
                        "available": route.available,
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
