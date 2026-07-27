"""Classification tests. One test per class, driven by captured fixtures.

Each test asserts the returned class and the recorded fields, never the
internals of `classify`.
"""

from __future__ import annotations

import json
from pathlib import Path

from lane.classify import classify

FIXTURES = Path(__file__).parent / "fixtures" / "lane"


def _read(name: str) -> str:
    return (FIXTURES / name).read_text(encoding="utf-8")


def test_success_is_ok_and_records_the_wide_window() -> None:
    outcome = classify(_read("success.json"))
    assert outcome.klass == "ok"
    assert outcome.context_window_seen == 1_000_000
    assert outcome.cost_usd == 0.4213
    assert outcome.num_turns == 14
    assert outcome.is_error is False
    assert outcome.permission_denials == []


def test_permission_denied_names_the_denied_tools() -> None:
    outcome = classify(_read("permission-denied.json"))
    assert outcome.klass == "permission_denied"
    assert outcome.permission_denials == ["Bash", "Write"]


def test_permission_denied_outranks_cold_result() -> None:
    """A run with denials and few turns still classifies as a denial."""
    outcome = classify(_read("permission-denied.json"))
    assert outcome.num_turns == 4
    assert outcome.klass == "permission_denied"


def test_thrashing_is_named_from_the_result_text() -> None:
    outcome = classify(_read("thrashing.json"))
    assert outcome.klass == "thrashing"
    assert outcome.is_error is True


def test_provider_refusal_quota() -> None:
    outcome = classify(_read("provider-refusal-quota.json"))
    assert outcome.klass == "provider_refusal"
    assert outcome.detail == "quota"


def test_provider_refusal_context_is_distinguishable_from_quota() -> None:
    outcome = classify(_read("provider-refusal-context.json"))
    assert outcome.klass == "provider_refusal"
    assert outcome.detail == "oversized request"
    assert outcome.detail != "quota"


def test_cold_result_classifies_despite_a_clean_exit() -> None:
    outcome = classify(_read("cold-result.json"))
    assert outcome.klass == "cold_result"
    assert outcome.is_error is False
    assert outcome.num_turns == 1


def test_timeout_is_reported_from_the_caller_signal() -> None:
    outcome = classify(_read("success.json"), timed_out=True)
    assert outcome.klass == "timeout"


def test_launch_failed_from_a_launch_error_signal() -> None:
    outcome = classify("", launch_error="claude: command not found")
    assert outcome.klass == "launch_failed"
    assert "command not found" in outcome.detail


def test_truncated_document_classifies_and_does_not_raise() -> None:
    outcome = classify(_read("truncated.json"))
    assert outcome.klass == "launch_failed"
    assert outcome.context_window_seen is None


def test_empty_document_classifies_and_does_not_raise() -> None:
    outcome = classify(_read("empty.json"))
    assert outcome.klass == "launch_failed"


def test_not_json_classifies_as_launch_failed() -> None:
    outcome = classify("not json at all {{{")
    assert outcome.klass == "launch_failed"


def test_success_records_the_full_million_token_window() -> None:
    outcome = classify(_read("success.json"))
    assert outcome.context_window_seen == 1_000_000


def test_narrow_success_reports_a_width_shortfall_against_a_claimed_window() -> None:
    outcome = classify(
        _read("success-narrow.json"), claimed_context_window=500_000
    )
    assert outcome.context_window_seen == 200_000
    assert outcome.width_shortfall is True


def test_no_claimed_window_means_no_shortfall_is_reported() -> None:
    outcome = classify(_read("success-narrow.json"))
    assert outcome.width_shortfall is False


def test_wide_success_meets_a_matching_claimed_window() -> None:
    outcome = classify(_read("success.json"), claimed_context_window=1_000_000)
    assert outcome.width_shortfall is False


def test_session_id_is_recorded() -> None:
    outcome = classify(_read("success.json"))
    assert outcome.session_id == "11111111-2222-3333-4444-555555555555"


def test_alias_reported_comes_from_model_usage() -> None:
    outcome = classify(_read("success-narrow.json"))
    assert outcome.alias_reported == "claude-provider-b-model-500k-1"


def test_a_malformed_document_that_is_valid_json_but_not_an_object() -> None:
    outcome = classify(json.dumps(["not", "an", "object"]))
    assert outcome.klass == "launch_failed"


def test_cache_tokens_are_not_read_as_a_tool_signal() -> None:
    """Regression. The harness caches its own system prompt.

    Measured 2026-07-27: one no-tool reply reported 40,828 cache-creation
    tokens and one turn. An earlier rule required both cache counts at zero,
    so it misclassified the commonest real Cold Result as `ok`.
    """
    document = {
        "is_error": False,
        "subtype": "success",
        "num_turns": 1,
        "result": "I reviewed the code and it looks correct.",
        "total_cost_usd": 0.004,
        "usage": {
            "input_tokens": 10,
            "output_tokens": 48,
            "cache_creation_input_tokens": 40828,
            "cache_read_input_tokens": 12000,
        },
        "modelUsage": {"claude-provider-a-model-1m-1[1m]": {"contextWindow": 1000000}},
    }
    outcome = classify(json.dumps(document))
    assert outcome.klass == "cold_result"


def test_a_working_lane_with_many_turns_is_not_cold() -> None:
    from lane.classify import COLD_RESULT_MAX_TURNS

    outcome = classify(_read("success.json"))
    assert outcome.klass == "ok"
    assert outcome.num_turns is not None
    assert outcome.num_turns > COLD_RESULT_MAX_TURNS


def test_an_unnamed_error_is_never_read_as_success() -> None:
    """Regression. `is_error` true with prose no rule matches read as `ok`.

    A failed Lane that reported green would have been judged as done. The
    fall-through now treats an unnamed error as a fault of the Route.
    """
    document = {
        "is_error": True,
        "subtype": "error_during_execution",
        "num_turns": 7,
        "stop_reason": "error",
        "result": "Something went sideways in a way nobody anticipated.",
        "total_cost_usd": 0.2,
        "usage": {"input_tokens": 10, "output_tokens": 20},
        "modelUsage": {"claude-provider-a-model-1m-1[1m]": {"contextWindow": 1000000}},
    }
    outcome = classify(json.dumps(document))
    assert outcome.klass != "ok"
    assert outcome.klass == "provider_refusal"
    assert outcome.is_error is True
