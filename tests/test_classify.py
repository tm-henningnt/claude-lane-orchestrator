"""Classification tests. One test per class, driven by captured fixtures.

Each test asserts the returned class and the recorded fields, never the
internals of `classify`.
"""

from __future__ import annotations

import json
from pathlib import Path

from lane.classify import REFUSAL_TAIL_CAP, classify, redact_secrets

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
    assert outcome.detail.startswith("quota")


def test_provider_refusal_context_is_distinguishable_from_quota() -> None:
    outcome = classify(_read("provider-refusal-context.json"))
    assert outcome.klass == "provider_refusal"
    assert outcome.detail.startswith("oversized request")
    assert not outcome.detail.startswith("quota")


def test_invalid_model_name_reads_as_an_unknown_model() -> None:
    """The proxy says `Invalid model name`, which matched nothing before.

    Measured 2026-07-31: 10 Attempts refused this way and every one recorded
    `api_error_status=400` alone.
    """
    outcome = classify(_read("provider-refusal-invalid-model.json"))
    assert outcome.klass == "provider_refusal"
    assert outcome.detail.startswith("unknown model")


def test_a_refusal_carries_the_providers_own_words() -> None:
    """A marker enriches the detail. It never replaces it."""
    outcome = classify(_read("provider-refusal-invalid-model.json"))
    assert "Invalid model name" in outcome.detail
    assert "claude-provider-b-model-2" in outcome.detail


def test_an_unmatched_refusal_still_carries_the_providers_words() -> None:
    """The case that lost the evidence: no marker matched, so nothing was kept."""
    outcome = classify(_read("provider-refusal-unnamed.json"))
    assert outcome.klass == "provider_refusal"
    assert outcome.detail.startswith("api_error_status=502")
    assert "upstream connect error" in outcome.detail


def test_a_refusal_tail_is_capped() -> None:
    """A provider can answer with a whole HTML page. The detail is bounded."""
    document = json.loads(_read("provider-refusal-unnamed.json"))
    document["result"] = "x" * 5_000
    outcome = classify(json.dumps(document))
    assert outcome.klass == "provider_refusal"
    assert len(outcome.detail) < 5_000
    assert len(outcome.detail) <= REFUSAL_TAIL_CAP + 64


def test_a_stream_classifies_from_its_final_result_event() -> None:
    """ADR 0011. A Lane's output is now one JSON event per line."""
    result = json.loads(_read("success.json"))
    stream = "\n".join(
        [
            json.dumps({"type": "system", "subtype": "init"}),
            json.dumps({"type": "assistant", "message": {"role": "assistant"}}),
            json.dumps(result),
        ]
    )
    outcome = classify(stream)
    assert outcome.klass == "ok"
    assert outcome.num_turns == 14
    assert outcome.context_window_seen == 1_000_000


def test_a_truncated_stream_is_a_failed_launch_and_never_a_success() -> None:
    """The killed-mid-flight case, which the buffered port never produced.

    A Driver killed part way through leaves a file whose result event never
    arrived. Reading that as success would report work nobody did.
    """
    stream = (
        json.dumps({"type": "system", "subtype": "init"})
        + "\n"
        + json.dumps({"type": "assistant", "message": {"role": "assistant"}})
        + "\n"
        + '{"type": "resu'
    )
    outcome = classify(stream)
    assert outcome.klass == "launch_failed"
    assert outcome.is_error is None


def test_a_stream_that_never_reached_a_result_is_a_failed_launch() -> None:
    stream = json.dumps({"type": "system", "subtype": "init"})
    assert classify(stream).klass == "launch_failed"


def test_a_refusal_with_no_text_states_the_status_alone() -> None:
    document = json.loads(_read("provider-refusal-unnamed.json"))
    document["result"] = ""
    outcome = classify(json.dumps(document))
    assert outcome.detail == "api_error_status=502"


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


def test_a_credential_in_a_provider_body_is_redacted() -> None:
    """A provider can echo the request that failed, and the detail travels
    into every Attempt record. A credential written there is disclosed."""
    document = json.loads(_read("provider-refusal-unnamed.json"))
    document["result"] = (
        "API Error: 401 upstream rejected "
        "Authorization: Bearer sk-ant-notarealkey0123456789abcdef "
        "for api_key=sk-notarealkey9876543210fedcba"
    )

    detail = classify(json.dumps(document)).detail

    assert "sk-ant-notarealkey0123456789abcdef" not in detail
    assert "sk-notarealkey9876543210fedcba" not in detail
    assert "[redacted]" in detail
    assert "401" in detail, "the diagnosis survives the redaction"


def test_redaction_leaves_ordinary_provider_text_alone() -> None:
    text = "Invalid model name passed in model=claude-provider-b-model-2."

    assert redact_secrets(text) == text
