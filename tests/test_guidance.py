"""The Guidance client owes: a document becomes the expected ordered Route
list, uncallable or unavailable Routes are dropped, and an unsupported
schema version raises.
"""

from __future__ import annotations

import copy
import json
from typing import Any

import pytest

from lane.guidance import (
    GuidanceError,
    UnsupportedSchema,
    build_command,
    fetch_guidance,
    parse_guidance,
)
from tests.conftest import (
    FakeHost,
    fixture_json,
    guidance_document,
    guidance_route,
    guidance_row,
)


def test_fixture_document_yields_the_expected_ordered_routes(
    guidance_doc: dict[str, object],
) -> None:
    answer = parse_guidance(guidance_doc)
    aliases = [route.alias for route in answer.routes]
    assert aliases[:3] == [
        "claude-provider-a-model-1m-1",
        "claude-provider-a-model-500k-1",
        "claude-provider-a-model-1m-2",
    ]
    assert len(answer.routes) == 62
    assert len(set(aliases)) == len(aliases), (
        "every Alias must be distinct. A fixture with repeated Aliases hides"
        " an ordering fault in the failover walk."
    )


def test_uncallable_unavailable_or_unrecommendable_routes_are_dropped() -> None:
    document = guidance_document(
        [
            guidance_row(
                "model-1",
                [guidance_route("dropped-row-not-callable", "provider-a")],
                callable_now=False,
            ),
            guidance_row(
                "model-2",
                [
                    guidance_route(
                        "dropped-route-not-available",
                        "provider-b",
                        available=False,
                        recommendable=False,
                        exhausted=True,
                        reason="quota_exhausted",
                    ),
                    # Served, callable by exact Alias, and it will still refuse.
                    # Only `recommendable` says so.
                    guidance_route(
                        "dropped-route-not-recommendable",
                        "provider-c",
                        recommendable=False,
                        exhausted=True,
                        reason="quota_exhausted",
                        refills_at="2026-07-29T21:45:00+00:00",
                    ),
                    guidance_route("kept-route", "provider-b"),
                ],
            ),
        ]
    )
    answer = parse_guidance(document)
    assert [route.alias for route in answer.routes] == ["kept-route"]

    withdrawn = {entry["alias"]: entry for entry in answer.withdrawn}
    assert set(withdrawn) == {
        "dropped-row-not-callable",
        "dropped-route-not-available",
        "dropped-route-not-recommendable",
    }
    served = withdrawn["dropped-route-not-recommendable"]
    assert served["available"] is True, (
        "a Route dropped for `recommendable` alone must still report"
        " `available: true`, or a caller cannot tell why it went"
    )
    assert served["exhausted"] is True
    assert served["refills_at"] == "2026-07-29T21:45:00+00:00"


def test_a_route_reports_the_allowance_and_where_the_key_came_from() -> None:
    """Guidance names the credential a draw bills to; `lane` reports the source.

    Two Routes on one provider can bill two credentials, so the key must come
    from Guidance and never from the provider or the Alias. See ADR 0008.
    """
    stated = guidance_document(
        [
            guidance_row(
                "model-1",
                [
                    guidance_route(
                        "seat-one-route",
                        "declared",
                        allowance_id="credential:SEAT_ONE_KEY",
                    ),
                    guidance_route(
                        "seat-two-route",
                        "declared",
                        allowance_id="credential:SEAT_TWO_KEY",
                    ),
                ],
            )
        ]
    )
    routes = parse_guidance(stated).routes
    assert [r.allowance for r in routes] == [
        "credential:SEAT_ONE_KEY",
        "credential:SEAT_TWO_KEY",
    ], "one provider, two credentials: `provider_id` could not tell them apart"
    assert {r.allowance_source for r in routes} == {"guidance"}


def test_a_document_stating_no_allowance_falls_back_and_says_so() -> None:
    """An older proxy publishes no key, and the fallback must be visible.

    A caller reading the key alone would treat one coarse bucket as one
    credential. `provider_id` collapses every declared Route into `declared`.
    """
    document = guidance_document(
        [guidance_row("model-1", [guidance_route("only-route", "provider-a")])]
    )
    del document["rows"][0]["routes"][0]["allowance_id"]
    fallback = parse_guidance(document).routes[0]
    assert fallback.allowance == "provider-a"
    assert fallback.allowance_source == "provider_id"


def test_a_missing_schema_3_field_names_itself() -> None:
    """A promised field that is absent is a schema change, not a KeyError."""
    document = guidance_document(
        [guidance_row("model-1", [guidance_route("only-route", "provider-a")])]
    )
    del document["rows"][0]["routes"][0]["recommendable"]
    with pytest.raises(GuidanceError, match="recommendable"):
        parse_guidance(document)

    document = guidance_document(
        [guidance_row("model-1", [guidance_route("only-route", "provider-a")])]
    )
    del document["rows"][0]["score_source"]
    with pytest.raises(GuidanceError, match="score_source"):
        parse_guidance(document)


def test_unsupported_schema_raises_a_clear_message() -> None:
    document = fixture_json("guidance-unsupported-schema.json")
    with pytest.raises(UnsupportedSchema, match="99"):
        parse_guidance(document)


def test_built_command_contains_the_axis_only() -> None:
    cmd = build_command("coding")
    assert cmd == ["litellm-maintainer", "guidance", "--for", "coding", "--json"]
    assert "--prefer" not in cmd
    assert "--min-context" not in cmd


def test_built_command_adds_prefer_and_never_min_context() -> None:
    """Selection filters the window locally, so the flag must not be sent.

    Passing it upstream too made an empty list ambiguous: the message then
    blamed Guidance for a list this tool's own constraint emptied.
    """
    cmd = build_command("coding", prefer="free")
    assert cmd == [
        "litellm-maintainer",
        "guidance",
        "--for",
        "coding",
        "--json",
        "--prefer",
        "free",
    ]
    assert "--min-context" not in cmd


def test_a_nonzero_exit_raises_naming_the_tool(guidance_json: str) -> None:
    host = FakeHost()
    host.on_fail("guidance", exit_code=3, stderr="not logged in")
    with pytest.raises(GuidanceError, match="litellm-maintainer"):
        fetch_guidance(host, "coding")


def test_malformed_stdout_raises_rather_than_returning_garbage() -> None:
    host = FakeHost()
    host.on_ok("guidance", "not json at all")
    with pytest.raises(GuidanceError):
        fetch_guidance(host, "coding")


def test_warnings_and_removed_last_run_reach_the_caller(
    guidance_doc: dict[str, Any]
) -> None:
    document = copy.deepcopy(guidance_doc)
    document["warnings"] = ["the feed is twelve hours stale"]
    document["client_advisory"]["removed_last_run"] = ["claude-some-alias"]
    host = FakeHost()
    host.on_ok("guidance", json.dumps(document))
    answer = fetch_guidance(host, "coding")
    assert answer.warnings == ("the feed is twelve hours stale",)
    assert answer.removed_last_run == ("claude-some-alias",)


def test_fetch_guidance_passes_the_built_command_to_the_host(
    guidance_json: str,
) -> None:
    host = FakeHost()
    host.on_ok("guidance", guidance_json)
    fetch_guidance(host, "coding", prefer="flat_rate")
    assert host.captured == [
        [
            "litellm-maintainer",
            "guidance",
            "--for",
            "coding",
            "--json",
            "--prefer",
            "flat_rate",
        ]
    ]


def test_the_answer_counts_what_it_dropped(guidance_doc: dict[str, object]) -> None:
    """Regression. Both counters stayed at zero, so no filter could be named.

    Selection reports which filter emptied the candidate list. With zero
    counts its message read "Guidance named 0 route(s)".
    """
    answer = parse_guidance(guidance_doc)
    assert answer.routes_stated == 76
    assert answer.dropped_not_callable == 14
    assert answer.routes_stated - answer.dropped_not_callable == len(answer.routes)
