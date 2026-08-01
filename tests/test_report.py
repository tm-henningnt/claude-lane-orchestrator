"""`report.py`'s text renderer for a dry-run document and a no-route document.

Every test builds the document dict directly, the shape `dispatch.dry_run`
and `dispatch._allowance_rollup` return. No test calls the dispatch module:
ticket 05 owns the renderer, not the walk that produces its input.
"""

from __future__ import annotations

import json
from typing import Any

import pytest

from lane.report import render


def _dry_run_document(**overrides: Any) -> dict[str, Any]:
    document: dict[str, Any] = {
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


# --- draw_note and scale_note: verbatim, never truncated, never a placeholder


_LONG_DRAW_NOTE = (
    "Preview: draws 10% of the normal Credits rate. Between 14:00 and "
    "00:00 UTC a stacked discount takes a further 80% off, compounding "
    "to 2% -- 50x the work per Credit. That UTC window is 22:00-08:00 "
    "Beijing time, so it is the afternoon and evening in Europe, never "
    "the night. Preview terms; the vendor may end them without notice. "
    "Padding this out to demonstrate a note beyond 327 characters, so "
    "the same string can double as the long-note regression fixture "
    "used elsewhere in this test module without inventing a second one."
)
assert len(_LONG_DRAW_NOTE) >= 327


def test_the_text_renderer_prints_a_note_verbatim_never_truncated() -> None:
    document = _dry_run_document()
    document["resolved"]["draw_note"] = _LONG_DRAW_NOTE
    text = render(document, "text")
    assert _LONG_DRAW_NOTE in text


def test_a_long_note_past_327_characters_survives_the_renderer_unchanged() -> None:
    """Pins the renderer against a later change that wraps or shortens a note."""
    document = _dry_run_document()
    document["resolved"]["draw_note"] = _LONG_DRAW_NOTE
    text = render(document, "text")
    line = [line for line in text.splitlines() if "draw_note:" in line][0]
    assert line == f"  draw_note: {_LONG_DRAW_NOTE}"


def test_the_text_renderer_prints_scale_note_verbatim_on_its_own_line() -> None:
    document = _dry_run_document()
    document["resolved"]["scale_note"] = "Individual/Pro. One quota, no levels."
    text = render(document, "text")
    assert "  scale_note: Individual/Pro. One quota, no levels." in text.splitlines()


def test_the_text_renderer_prints_no_placeholder_line_for_an_absent_note() -> None:
    """Absence must omit the line, not print an empty or `None` placeholder."""
    document = _dry_run_document()
    document["resolved"]["draw_note"] = None
    document["resolved"]["scale_note"] = None
    text = render(document, "text")
    assert "draw_note" not in text
    assert "scale_note" not in text


def test_a_failover_candidates_draw_note_renders_verbatim() -> None:
    document = _dry_run_document()
    document["failover"][0]["draw_note"] = _LONG_DRAW_NOTE
    document["failover"][0]["scale_note"] = None
    text = render(document, "text")
    assert _LONG_DRAW_NOTE in text


# --- the Progress Record, stated and never judged ---------------------------


def _run_document(**overrides: Any) -> dict[str, Any]:
    document: dict[str, Any] = {
        "run_id": "20260801T120000000000-aaaaaa",
        "role": "implementer",
        "status": "running",
        "verified": False,
        "attempts": [],
        "artifact": {"files_changed": 0, "insertions": 0, "deletions": 0},
        "accept": None,
        "routes_untried": None,
        "advice": [],
        "paths": {"dir": "/tmp/run"},
        "driver_pid": 4001,
        "driver_alive": True,
        "worker_pid": 4002,
        "worker_alive": True,
        "progress": {
            "attempt": 1,
            "attempt_started_at": 1_800_000_000.0,
            "turns_so_far": 7,
            "last_activity_at": 1_800_000_042.0,
            "last_event_kind": "assistant",
            "output_tokens_seen": 1234,
            "worker_pid": 4002,
        },
    }
    document.update(overrides)
    return document


def test_a_run_in_flight_renders_its_progress_for_a_person() -> None:
    text = render(_run_document(), "text")

    assert "turns_so_far=7" in text
    assert "last_activity_at=1800000042" in text
    assert "worker=True" in text


def test_the_renderer_states_no_verdict_about_liveness() -> None:
    """`lane` cannot tell a wedged Lane from a model reading a large diff.

    The first false positive would be its own. See ADR 0009.
    """
    text = render(_run_document(), "text").lower()

    for verdict in ("stalled", "stuck", "healthy", "hung", "wedged"):
        assert verdict not in text


def test_an_absent_progress_figure_renders_as_unknown_never_zero() -> None:
    document = _run_document(
        progress={
            "attempt": 1,
            "attempt_started_at": 1_800_000_000.0,
            "turns_so_far": None,
            "last_activity_at": None,
            "last_event_kind": None,
            "output_tokens_seen": 0,
            "worker_pid": None,
        },
        worker_alive=None,
        worker_pid=None,
    )

    text = render(document, "text")

    assert "turns_so_far=unknown" in text
    assert "last_activity_at=unknown" in text
    assert "worker=unknown" in text
    assert "turns_so_far=0" not in text


def test_a_run_with_no_progress_record_renders_without_raising() -> None:
    text = render(_run_document(progress=None), "text")

    assert "progress:" not in text
    assert "run 20260801T120000000000-aaaaaa" in text
