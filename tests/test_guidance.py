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


# --- the Reading: headroom, tier, and the coarse withdrawal category -------


def test_a_route_reads_headroom_and_tier_defensively() -> None:
    """A Reading is opaque. `lane` copies it whole and reads no key of its own.

    A sub-key this build does not name must still survive the read, so the
    fixture below carries one Guidance has not documented to any consumer.
    """
    document = guidance_document(
        [
            guidance_row(
                "model-1",
                [
                    guidance_route(
                        "only-route",
                        "provider-a",
                        headroom={
                            "used_percent": 90.0,
                            "window_minutes": 60,
                            "resets_at": "2026-07-29T22:00:00+00:00",
                            "age_seconds": 4942,
                            "an_unnamed_future_subkey": "keep-me",
                        },
                        tier="<seat-tier>",
                    )
                ],
            )
        ]
    )
    route = parse_guidance(document).routes[0]
    assert route.headroom == {
        "used_percent": 90.0,
        "window_minutes": 60,
        "resets_at": "2026-07-29T22:00:00+00:00",
        "age_seconds": 4942,
        "an_unnamed_future_subkey": "keep-me",
    }
    assert route.tier == "<seat-tier>"


def test_a_route_stating_no_reading_reports_absence() -> None:
    """Absence is the common live case, and it must read as unknown, not zero."""
    document = guidance_document(
        [guidance_row("model-1", [guidance_route("only-route", "provider-a")])]
    )
    route = parse_guidance(document).routes[0]
    assert route.headroom is None
    assert route.tier is None


def test_an_older_document_without_headroom_or_tier_still_parses() -> None:
    """The sibling adds a field without raising `schema_version`.

    Deleting the keys, rather than merely not setting them, proves the read
    is defensive and not merely relying on the test builder's own default.
    """
    document = guidance_document(
        [guidance_row("model-1", [guidance_route("only-route", "provider-a")])]
    )
    del document["rows"][0]["routes"][0]["headroom"]
    del document["rows"][0]["routes"][0]["tier"]
    route = parse_guidance(document).routes[0]
    assert route.headroom is None
    assert route.tier is None


def test_the_large_capture_carries_no_reading_and_still_parses(
    guidance_doc: dict[str, object],
) -> None:
    """The older, untouched capture is the proof the `.get` reads work.

    It holds none of the Reading fields on purpose, so it must not be
    refreshed. See the ticket's test-data decision.
    """
    answer = parse_guidance(guidance_doc)
    assert answer.routes, "the fixture must still yield Routes"
    assert all(route.headroom is None for route in answer.routes)
    assert all(route.tier is None for route in answer.routes)


# --- draw_note and scale_note: three questions, not one --------------------


def test_a_route_reads_draw_note_and_scale_note_verbatim() -> None:
    """Both notes survive byte for byte, including punctuation and a time."""
    note = (
        "Preview: draws 10% of the normal Credits rate. Between 14:00 and"
        " 00:00 UTC a stacked discount takes a further 80% off, compounding"
        " to 2% -- 50x the work per Credit."
    )
    document = guidance_document(
        [
            guidance_row(
                "model-1",
                [
                    guidance_route(
                        "only-route",
                        "provider-a",
                        draw_note=note,
                        scale_note="Individual/Pro. 12,000 credits per 5 hours.",
                    )
                ],
            )
        ]
    )
    route = parse_guidance(document).routes[0]
    assert route.draw_note == note
    assert route.scale_note == "Individual/Pro. 12,000 credits per 5 hours."


def test_a_route_stating_neither_note_reads_none_for_both() -> None:
    document = guidance_document(
        [guidance_row("model-1", [guidance_route("only-route", "provider-a")])]
    )
    route = parse_guidance(document).routes[0]
    assert route.draw_note is None
    assert route.scale_note is None


def test_an_older_document_without_either_note_still_parses() -> None:
    """Additive under major 3: absence must never raise, only read as `None`.

    `guidance_route` states neither key unless a test passes it, so this
    document is already the older shape without either field.
    """
    document = guidance_document(
        [guidance_row("model-1", [guidance_route("only-route", "provider-a")])]
    )
    assert "draw_note" not in document["rows"][0]["routes"][0]
    assert "scale_note" not in document["rows"][0]["routes"][0]
    route = parse_guidance(document).routes[0]
    assert route.draw_note is None
    assert route.scale_note is None


def test_the_withdrawal_record_states_the_coarse_category_beside_the_reason() -> None:
    """The category is the read that survives the day the specific reason goes."""
    document = guidance_document(
        [
            guidance_row(
                "model-1",
                [
                    guidance_route(
                        "withdrawn-route",
                        "provider-a",
                        recommendable=False,
                        exhausted=True,
                        reason="quota_exhausted",
                        not_recommended_because="health",
                    )
                ],
            )
        ]
    )
    answer = parse_guidance(document)
    entry = answer.withdrawn[0]
    assert entry["reason"] == "quota_exhausted"
    assert entry["not_recommended_because"] == "health"


def test_the_withdrawal_record_states_the_row_reason_beside_the_route_reason() -> None:
    document = guidance_document(
        [
            guidance_row(
                "model-1",
                [guidance_route("withdrawn-row-route", "provider-a")],
                callable_now=False,
            )
        ]
    )
    document["rows"][0]["not_callable_because"] = "health"
    answer = parse_guidance(document)
    entry = answer.withdrawn[0]
    assert entry["not_callable_because"] == "health"


def test_the_withdrawal_record_reports_no_category_when_guidance_states_none() -> None:
    document = guidance_document(
        [
            guidance_row(
                "model-1",
                [
                    guidance_route(
                        "withdrawn-route",
                        "provider-a",
                        recommendable=False,
                        exhausted=True,
                        reason="quota_exhausted",
                    )
                ],
            )
        ]
    )
    answer = parse_guidance(document)
    entry = answer.withdrawn[0]
    assert entry["not_recommended_because"] is None


# --- a demoted Route is a report, and ADR 0009 forbids refusing on one -----


def test_a_route_demoted_only_for_headroom_is_kept_not_withdrawn() -> None:
    """`"headroom"` names a report, not a measured refusal. Keep the Route."""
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
            )
        ]
    )
    answer = parse_guidance(document)
    assert [route.alias for route in answer.routes] == ["demoted-route"]
    assert answer.withdrawn == ()


def test_a_route_not_recommendable_for_exhaustion_is_still_dropped() -> None:
    document = guidance_document(
        [
            guidance_row(
                "model-1",
                [
                    guidance_route(
                        "exhausted-route",
                        "provider-a",
                        recommendable=False,
                        not_recommended_because="exhausted",
                    )
                ],
            )
        ]
    )
    answer = parse_guidance(document)
    assert answer.routes == ()
    assert {entry["alias"] for entry in answer.withdrawn} == {"exhausted-route"}


def test_a_route_not_recommendable_for_health_is_still_dropped() -> None:
    document = guidance_document(
        [
            guidance_row(
                "model-1",
                [
                    guidance_route(
                        "excluded-route",
                        "provider-a",
                        recommendable=False,
                        not_recommended_because="health",
                    )
                ],
            )
        ]
    )
    answer = parse_guidance(document)
    assert answer.routes == ()
    assert {entry["alias"] for entry in answer.withdrawn} == {"excluded-route"}


def test_a_route_not_recommendable_with_no_reason_stated_is_dropped() -> None:
    """The conservative case: no reason stated means drop, not keep."""
    document = guidance_document(
        [
            guidance_row(
                "model-1",
                [
                    guidance_route(
                        "unexplained-route",
                        "provider-a",
                        recommendable=False,
                        not_recommended_because=None,
                    )
                ],
            )
        ]
    )
    answer = parse_guidance(document)
    assert answer.routes == ()
    assert {entry["alias"] for entry in answer.withdrawn} == {"unexplained-route"}


def test_a_route_not_recommendable_with_an_unknown_reason_is_dropped() -> None:
    """A future reason this build does not know must not silently become kept."""
    document = guidance_document(
        [
            guidance_row(
                "model-1",
                [
                    guidance_route(
                        "future-reason-route",
                        "provider-a",
                        recommendable=False,
                        not_recommended_because="something_new",
                    )
                ],
            )
        ]
    )
    answer = parse_guidance(document)
    assert answer.routes == ()
    assert {entry["alias"] for entry in answer.withdrawn} == {"future-reason-route"}


def test_a_demoted_route_that_is_also_unavailable_is_still_dropped() -> None:
    """The headroom exemption covers `recommendable` alone, never `available`."""
    document = guidance_document(
        [
            guidance_row(
                "model-1",
                [
                    guidance_route(
                        "unavailable-demoted-route",
                        "provider-a",
                        available=False,
                        recommendable=False,
                        not_recommended_because="headroom",
                    )
                ],
            )
        ]
    )
    answer = parse_guidance(document)
    assert answer.routes == ()
    assert {entry["alias"] for entry in answer.withdrawn} == {
        "unavailable-demoted-route"
    }


# --- a Route's own reason decides it; the row's reason decides nothing -----
#
# The sibling guarantees that `callable_now` is false exactly when every Route in
# the row carries a non-null `not_recommended_because`. It confirmed that on
# 2026-07-30 and wrote it into its schema reference, so it is a stated guarantee
# and not an inference from two properties.
#
# Every document below satisfies the guarantee, except the one that names itself
# a guard against a violation of it.


def test_a_measured_row_still_keeps_a_route_no_measurement_touched() -> None:
    """The case that made `lane` refuse a Dispatch on a Reading.

    A row that is not callable states its MEASURED cause, because a fact
    outranks a report at the row level. Such a row can still hold one Route that
    no measurement touched: `available` is true, `exhausted` is false, and its
    own reason reads `"headroom"`.

    Gating on the row dropped that Route with the rest of the row. Reading each
    Route's own reason keeps it.

    The sibling confirmed on 2026-07-30 that this shape occurs, that it is not
    contrived, and that reading each Route's own reason is what it intends. See
    the third amendment to ADR 0009.
    """
    document = guidance_document(
        [
            guidance_row(
                "model-1",
                [
                    guidance_route(
                        "merely-demoted-route",
                        "provider-a",
                        recommendable=False,
                        not_recommended_because="headroom",
                    ),
                    guidance_route(
                        "measured-route",
                        "provider-b",
                        recommendable=False,
                        exhausted=True,
                        not_recommended_because="exhausted",
                    ),
                ],
                callable_now=False,
            )
        ]
    )
    document["rows"][0]["not_callable_because"] = "exhausted"

    answer = parse_guidance(document)

    assert [route.alias for route in answer.routes] == ["merely-demoted-route"]
    assert {entry["alias"] for entry in answer.withdrawn} == {"measured-route"}


def test_the_row_reason_alone_never_keeps_or_drops_a_route() -> None:
    """One Route, four row reasons, one outcome. The row's reason decides nothing.

    This is the rule stated as a test. A row reason that changed the outcome
    would mean `lane` reads the row rather than the Route, which is the defect
    the third amendment to ADR 0009 records.
    """
    for row_reason in ("headroom", "exhausted", "health", "something_new"):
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
        document["rows"][0]["not_callable_because"] = row_reason

        answer = parse_guidance(document)

        assert [route.alias for route in answer.routes] == ["demoted-route"], (
            f"a row reason of {row_reason!r} changed the outcome; only the"
            " Route's own reason may decide"
        )


def test_an_uncallable_row_of_demoted_routes_keeps_every_route() -> None:
    """Nothing was measured anywhere in the row, so nothing is dropped."""
    document = guidance_document(
        [
            guidance_row(
                "model-1",
                [
                    guidance_route(
                        "demoted-a",
                        "provider-a",
                        recommendable=False,
                        not_recommended_because="headroom",
                    ),
                    guidance_route(
                        "demoted-b",
                        "provider-b",
                        recommendable=False,
                        not_recommended_because="headroom",
                    ),
                ],
                callable_now=False,
            )
        ]
    )
    document["rows"][0]["not_callable_because"] = "headroom"

    answer = parse_guidance(document)

    assert [route.alias for route in answer.routes] == ["demoted-a", "demoted-b"]
    assert answer.withdrawn == ()


def test_an_uncallable_row_of_exhausted_routes_drops_every_route() -> None:
    """Every Route names a measured refusal, so keeping one burns an Attempt."""
    document = guidance_document(
        [
            guidance_row(
                "model-1",
                [
                    guidance_route(
                        "exhausted-a",
                        "provider-a",
                        recommendable=False,
                        exhausted=True,
                        not_recommended_because="exhausted",
                    ),
                    guidance_route(
                        "exhausted-b",
                        "provider-b",
                        recommendable=False,
                        exhausted=True,
                        not_recommended_because="exhausted",
                    ),
                ],
                callable_now=False,
            )
        ]
    )
    document["rows"][0]["not_callable_because"] = "exhausted"

    answer = parse_guidance(document)

    assert answer.routes == ()
    assert {entry["alias"] for entry in answer.withdrawn} == {
        "exhausted-a",
        "exhausted-b",
    }


def test_an_uncallable_row_of_unhealthy_routes_drops_every_route() -> None:
    """`"health"` is a fact about the Offering, so it drops like a measurement."""
    document = guidance_document(
        [
            guidance_row(
                "model-1",
                [
                    guidance_route(
                        "unhealthy-route",
                        "provider-a",
                        recommendable=False,
                        not_recommended_because="health",
                    )
                ],
                callable_now=False,
            )
        ]
    )
    document["rows"][0]["not_callable_because"] = "health"

    answer = parse_guidance(document)

    assert answer.routes == ()
    assert {entry["alias"] for entry in answer.withdrawn} == {"unhealthy-route"}


def test_an_uncallable_row_of_unknown_reasons_drops_every_route() -> None:
    """A reason this build does not know must never become kept capacity.

    The sibling adds a field without raising `schema_version`. It can add a
    value the same way, so silence about a value is not evidence that it names a
    report.
    """
    document = guidance_document(
        [
            guidance_row(
                "model-1",
                [
                    guidance_route(
                        "future-reason-route",
                        "provider-a",
                        recommendable=False,
                        not_recommended_because="something_new",
                    )
                ],
                callable_now=False,
            )
        ]
    )
    document["rows"][0]["not_callable_because"] = "something_new"

    answer = parse_guidance(document)

    assert answer.routes == ()
    assert {entry["alias"] for entry in answer.withdrawn} == {
        "future-reason-route"
    }


def test_a_demoted_route_that_is_unavailable_is_dropped_in_any_row() -> None:
    """`available` is a separate test, and no reason exempts a Route from it."""
    document = guidance_document(
        [
            guidance_row(
                "model-1",
                [
                    guidance_route(
                        "unavailable-demoted-route",
                        "provider-a",
                        available=False,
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

    assert answer.routes == ()
    assert {entry["alias"] for entry in answer.withdrawn} == {
        "unavailable-demoted-route"
    }


def test_a_callable_row_keeps_a_demoted_route_beside_a_recommended_one() -> None:
    """A mixed row that stays callable keeps both of its Routes.

    One Route is recommended. One is demoted only by a Reading. The row holds a
    recommendable Route, so it reports `callable_now: true` and states no row
    reason. The sibling confirmed both on 2026-07-30: a callable row reads
    `null` whatever it holds.
    """
    document = guidance_document(
        [
            guidance_row(
                "model-1",
                [
                    guidance_route("recommended-route", "provider-a"),
                    guidance_route(
                        "demoted-route",
                        "provider-b",
                        recommendable=False,
                        not_recommended_because="headroom",
                    ),
                ],
                callable_now=True,
            )
        ]
    )
    document["rows"][0]["not_callable_because"] = None

    answer = parse_guidance(document)

    assert [route.alias for route in answer.routes] == [
        "recommended-route",
        "demoted-route",
    ]
    assert answer.withdrawn == ()


def test_an_uncallable_route_stating_no_reason_is_dropped_as_a_guard() -> None:
    """A guard, not a rule. The sibling's guarantee makes this unreachable.

    `callable_now` is false exactly when every Route carries a non-null
    `not_recommended_because`. So a Route that is not callable and states no
    reason contradicts the guarantee.

    Drop it. A reason with no name is not evidence that nothing was measured,
    and a broken guarantee must cost conservatism rather than spent capacity.
    """
    document = guidance_document(
        [
            guidance_row(
                "model-1",
                [guidance_route("silent-route", "provider-a")],
                callable_now=False,
            )
        ]
    )
    document["rows"][0]["not_callable_because"] = "exhausted"

    answer = parse_guidance(document)

    assert answer.routes == ()
    assert {entry["alias"] for entry in answer.withdrawn} == {"silent-route"}


def test_the_candidate_order_holds_a_kept_demoted_row_in_place() -> None:
    """A row kept because every Route in it is merely demoted changes no order."""
    document = guidance_document(
        [
            guidance_row("model-1", [guidance_route("row-a-route", "provider-a")]),
            guidance_row(
                "model-2",
                [
                    guidance_route(
                        "row-b-route",
                        "provider-b",
                        recommendable=False,
                        not_recommended_because="headroom",
                    )
                ],
                callable_now=False,
            ),
            guidance_row("model-3", [guidance_route("row-c-route", "provider-c")]),
        ]
    )
    document["rows"][1]["not_callable_because"] = "headroom"

    answer = parse_guidance(document)

    assert [route.alias for route in answer.routes] == [
        "row-a-route",
        "row-b-route",
        "row-c-route",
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
