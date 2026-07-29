"""Tests for the redaction check's scan logic.

These tests call `findings_in` directly, with a string built in the test.
They never touch git, so they run the same whether anything is staged.

The script file is `scripts/check-redaction.py`. The hyphen in the name
blocks a normal `import`, so `_load_module` reads it from its path instead.
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from types import ModuleType

import pytest

SCRIPT_PATH = Path(__file__).parent.parent / "scripts" / "check-redaction.py"


def _load_module() -> ModuleType:
    spec = importlib.util.spec_from_file_location("check_redaction", SCRIPT_PATH)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


check_redaction = _load_module()


def test_refuses_seat_label_shaped_vendor_max_nx() -> None:
    findings = check_redaction.findings_in(
        "notes.md", "The seat we hold reads claude-max-5x.\n"
    )

    assert len(findings) == 1
    assert "a seat label" in findings[0]
    assert "claude-max-5x" in findings[0]


def test_refuses_vendor_plus_seat_via_provider_name() -> None:
    """No `-plus` branch exists in SEAT_PATTERN. A real `-plus` seat label is
    always a vendor name plus a suffix, so PROVIDER_PATTERN refuses it, and
    reports it as a provider name, exactly as it did before this ticket."""
    findings = check_redaction.findings_in(
        "notes.md", "The seat we hold is chatgpt-plus.\n"
    )

    assert len(findings) == 1
    assert "a provider name" in findings[0]
    assert "chatgpt" in findings[0]


def test_accepts_cost_plus_as_ordinary_english() -> None:
    """Regression: an earlier draft anchored `-plus` to any hyphenated word,
    not to the provider list. That draft refused `cost-plus`, prose this
    repository writes often since it discusses Cost Basis. `cost` names no
    vendor, so this line must pass clean."""
    findings = check_redaction.findings_in(
        "notes.md", "We priced the model on a cost-plus basis.\n"
    )

    assert findings == []


def test_accepts_redacted_seat_tier_placeholder() -> None:
    findings = check_redaction.findings_in(
        "notes.md", "Redact the seat as <seat-tier>.\n"
    )

    assert findings == []


@pytest.mark.parametrize("name", ["opus", "sonnet", "haiku", "fable"])
def test_accepts_harness_tier_names_where_harness_is_the_subject(
    name: str,
) -> None:
    findings = check_redaction.findings_in(
        "notes.md", f"The Agent tool accepts the tier name {name}.\n"
    )

    assert findings == []


@pytest.mark.parametrize(
    "model_id",
    [
        "claude-opus-5",
        "claude-fable-5",
        "claude-sonnet-5",
        "claude-opus-4.8",
        "claude-opus-5[1m]",
    ],
)
def test_refuses_a_model_id_built_from_a_harness_tier_name(
    model_id: str,
) -> None:
    """The Alias pattern needs two suffix groups. A model id holds one, so
    `claude-opus-5` and `claude-fable-5` both reached a staged file while
    `claude-haiku-4-5` was refused. The rule was inconsistent, not lenient."""
    findings = check_redaction.findings_in(
        "notes.md", f"We dispatched to {model_id} for the review.\n"
    )

    assert len(findings) == 1
    assert model_id.split("[")[0] in findings[0]


def test_accepts_this_project_name() -> None:
    """Regression: widening the Alias pattern to one suffix group would refuse
    `claude-lane-orchestrator`, which four committed files name. The model-id
    pattern anchors on the four tier names instead, so the project name
    passes."""
    findings = check_redaction.findings_in(
        "notes.md", "This is the claude-lane-orchestrator repository.\n"
    )

    assert findings == []


@pytest.mark.parametrize(
    "placeholder", ["claude-<tier>-<n>", "claude-opus-<n>", "claude-<model>"]
)
def test_accepts_a_redacted_model_id(placeholder: str) -> None:
    findings = check_redaction.findings_in(
        "notes.md", f"Write the shape instead, such as {placeholder}.\n"
    )

    assert findings == []


def test_line_number_and_shape_match_existing_findings() -> None:
    body = "line one is clean\nthe seat is claude-max-20x here\n"

    findings = check_redaction.findings_in("notes.md", body)

    assert len(findings) == 1
    assert findings[0].startswith("notes.md:2 holds a seat label:")
