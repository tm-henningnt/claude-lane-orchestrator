"""`report.py`'s text renderer for a dry-run document and a no-route document.

Every test builds the document dict directly, the shape `dispatch.dry_run`
and `dispatch._allowance_rollup` return. No test calls the dispatch module:
ticket 05 owns the renderer, not the walk that produces its input.
"""

from __future__ import annotations

import json

import pytest

from lane.report import render


def _dry_run_document(**overrides: object) -> dict[str, object]:
    document: dict[str, object] = {
        "status": "dry_run",
        "role": "bulk",
        "profile": "proxy",
        "axis": "coding",
        "mode": "role",
        "resolved": {
            "alias": "claude-provider-a-model-tag-1",
            "allowance": "pool:shared",
            "allowance_source": "guidance",
            "cost_basis": "flat_rate",
            "headroom": {"used_percent": 42.0, "age_seconds": 4942},
            "tier": None,
        },
        "routes_available": 3,
        "allowances": [
            {
                "allowance": "pool:shared",
                "allowance_source": "guidance",
                "routes": 3,
                "first_at_index": 0,
                "cost_bases": ["flat_rate"],
                "output_usd_per_1m_tokens_min": None,
                "output_usd_per_1m_tokens_max": None,
                "headroom_used_percent_seen": [10.0, 42.0],
                "routes_without_headroom": 1,
                "headroom_oldest_age_seconds": 4942,
            }
        ],
        "failover": [
            {
                "alias": "claude-provider-a-model-tag-2",
                "allowance": "pool:shared",
                "cost_basis": "flat_rate",
                "output_usd_per_1m_tokens": None,
                "score": 50.0,
                "window": 200000,
                "headroom": {"used_percent": 10.0, "age_seconds": 100},
                "tier": None,
            }
        ],
    }
    document.update(overrides)
    return document


# --- recognising the shape, and never raising -------------------------------


def test_a_dry_run_document_renders_as_text_without_raising() -> None:
    text = render(_dry_run_document(), "text")
    assert "dry run" in text
    assert "role=bulk" in text
    with pytest.raises(json.JSONDecodeError):
        json.loads(text)


def test_a_no_route_document_renders_as_text_without_raising() -> None:
    document = {
        "status": "no_route",
        "role": "bulk",
        "profile": "proxy",
        "no_route": {
            "filter": "allowance",
            "detail": "no route: allowance 'a-provider-nothing-serves' offered none",
            "routes_stated": 0,
            "withdrawn": [],
            "earliest_refill_at": None,
        },
    }
    text = render(document, "text")
    assert "no route" in text
    assert "allowance" in text


def test_an_unrecognised_document_shape_falls_back_to_json_not_a_traceback() -> None:
    """The Run renderer demands `run_id`. A shape with none must not reach it."""
    document = {"status": "something-a-future-ticket-invents"}
    text = render(document, "text")
    parsed = json.loads(text)
    assert parsed == document


# --- rendering a Reading three ways -----------------------------------------


def test_a_reading_with_a_scale_label_renders_both_verbatim() -> None:
    document = _dry_run_document()
    document["resolved"]["tier"] = "<seat-tier>"
    text = render(document, "text")
    assert "42.0%" in text
    assert "<seat-tier>" in text
    assert "scale not stated" not in text.split("resolved:")[1].split("\n")[1]


def test_a_reading_with_no_scale_label_says_the_scale_is_not_stated() -> None:
    document = _dry_run_document()
    assert document["resolved"]["tier"] is None
    text = render(document, "text")
    assert "42.0%" in text
    assert "scale not stated" in text


def test_an_absent_reading_renders_as_unknown_never_as_zero_percent() -> None:
    """The rule that must not break: absence is unknown, never free capacity.

    A formatting change is the likeliest way to convert an absent Reading
    into an apparent `0%`. This test pins the renderer against exactly
    that regression.
    """
    document = _dry_run_document()
    document["resolved"]["headroom"] = None
    document["resolved"]["tier"] = None
    text = render(document, "text")

    resolved_line = [line for line in text.splitlines() if "reading:" in line][0]
    assert "unknown" in resolved_line
    assert "0%" not in resolved_line


def test_the_age_of_a_reading_is_rendered_not_hidden() -> None:
    document = _dry_run_document()
    text = render(document, "text")
    assert "4942" in text


# --- the per-Allowance rollup ------------------------------------------------


def test_the_rollup_renders_the_distinct_shares_the_absence_count_and_the_oldest_age() -> None:
    text = render(_dry_run_document(), "text")
    rollup_line = [line for line in text.splitlines() if "allowance pool:shared" in line][0]
    assert "10.0%" in rollup_line
    assert "42.0%" in rollup_line
    assert "routes_without_headroom=1" in rollup_line
    assert "4942" in rollup_line


def test_the_rollup_renders_no_reading_seen_when_the_list_is_empty() -> None:
    document = _dry_run_document()
    document["allowances"][0]["headroom_used_percent_seen"] = []
    document["allowances"][0]["routes_without_headroom"] = 3
    document["allowances"][0]["headroom_oldest_age_seconds"] = None
    text = render(document, "text")
    rollup_line = [line for line in text.splitlines() if "allowance pool:shared" in line][0]
    assert "none seen" in rollup_line
    assert "0%" not in rollup_line


# --- the failover order ------------------------------------------------------


def test_a_failover_candidates_reading_renders_beside_its_allowance() -> None:
    text = render(_dry_run_document(), "text")
    failover_line = [line for line in text.splitlines() if "failover:" in line][0]
    assert "10.0%" in failover_line
    assert "pool:shared" in failover_line


def test_json_format_is_unchanged_by_this_ticket() -> None:
    """The default output stays JSON. This ticket only adds a text path."""
    document = _dry_run_document()
    text = render(document, "json")
    assert json.loads(text) == document
