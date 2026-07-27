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
from tests.conftest import FakeHost, fixture_json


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


def test_uncallable_or_unavailable_routes_are_dropped() -> None:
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
                "score": 10.0,
                "callable_now": False,
                "routes": [
                    {
                        "alias": "dropped-row-not-callable",
                        "wide_alias": None,
                        "context_tokens": 100,
                        "available": True,
                        "cost_basis": "free",
                        "entitlement": "per_model",
                        "provider_id": "provider-a",
                        "offering_id": "provider-a:model-1",
                        "reason": None,
                        "refills_at": None,
                    }
                ],
            },
            {
                "canonical_model_id": "vendor-b/model-2",
                "display_name": "Model 2",
                "score": 9.0,
                "callable_now": True,
                "routes": [
                    {
                        "alias": "dropped-route-not-available",
                        "wide_alias": None,
                        "context_tokens": 100,
                        "available": False,
                        "cost_basis": "free",
                        "entitlement": "per_model",
                        "provider_id": "provider-b",
                        "offering_id": "provider-b:model-2",
                        "reason": "quota_exhausted",
                        "refills_at": None,
                    },
                    {
                        "alias": "kept-route",
                        "wide_alias": None,
                        "context_tokens": 100,
                        "available": True,
                        "cost_basis": "free",
                        "entitlement": "per_model",
                        "provider_id": "provider-b",
                        "offering_id": "provider-b:model-2b",
                        "reason": None,
                        "refills_at": None,
                    },
                ],
            },
        ],
    }
    answer = parse_guidance(document)
    assert [route.alias for route in answer.routes] == ["kept-route"]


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
    assert answer.routes_stated == 75
    assert answer.dropped_not_callable == 13
    assert answer.routes_stated - answer.dropped_not_callable == len(answer.routes)
