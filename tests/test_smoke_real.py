"""One test that uses the real thing, behind a flag.

The PRD promises this: "One test uses the real thing. A smoke test behind an
environment flag dispatches a trivial Briefing to a cheap Route and asserts
that a whole Run directory came out. It does not run in continuous
integration."

Warning: this test spends real money and calls a real model. It stays
skipped unless the operator asks for it:

    LANE_SMOKE=1 .venv/bin/python -m pytest tests/test_smoke_real.py -q

It needs an authenticated Profile and a reachable proxy. It writes into a
temporary git repository and never touches this one.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

pytestmark = pytest.mark.skipif(
    os.environ.get("LANE_SMOKE") != "1",
    reason="set LANE_SMOKE=1 to run the real Dispatch; it calls a model",
)

BRIEFING = """Fix the bug in calc.py.

Scope: calc.py only. Do not edit test_calc.py.

The function `add` must return the sum of its two arguments. It returns the
difference instead.

Run `python3 -m pytest test_calc.py -q` and report its exit code.

Report: which line you changed, and the test outcome.
"""


def _git(work: Path, *args: str) -> None:
    subprocess.run(["git", *args], cwd=work, check=True, capture_output=True)


@pytest.fixture
def seeded_repo(tmp_path: Path) -> Path:
    """A repository holding one seeded bug and a test that catches it."""
    work = tmp_path / "work"
    work.mkdir()
    _git(work, "init", "-q", "-b", "main")
    _git(work, "config", "user.email", "smoke@example.com")
    _git(work, "config", "user.name", "Smoke")
    (work / "calc.py").write_text("def add(a, b):\n    return a - b\n", encoding="utf-8")
    (work / "test_calc.py").write_text(
        "from calc import add\n\n\ndef test_add():\n    assert add(2, 3) == 5\n",
        encoding="utf-8",
    )
    (work / ".gitignore").write_text("__pycache__/\n", encoding="utf-8")
    _git(work, "add", "-A")
    _git(work, "commit", "-qm", "seed")
    return work


def test_a_real_dispatch_produces_a_whole_run_directory(
    seeded_repo: Path, tmp_path: Path
) -> None:
    """Dispatch a real Lane, then judge the evidence rather than its text."""
    lane_bin = Path(__file__).parent.parent / ".venv" / "bin" / "lane"
    assert lane_bin.exists(), "install the package first: uv pip install -e ."

    config = tmp_path / "config"
    config.mkdir()
    root = Path(__file__).parent.parent
    shutil.copy(root / "examples" / "roles.toml", config / "roles.toml")
    profiles_source = Path.home() / ".config" / "claude-lanes" / "profiles.toml"
    if not profiles_source.exists():
        pytest.skip("no profiles.toml; see the README for one-time setup")
    shutil.copy(profiles_source, config / "profiles.toml")

    # Name the Profile. `lane` refuses to guess between several, and the
    # operator's registry holds more than one. This test used to omit the flag
    # and failed with `3 profiles are registered` before it reached a model.
    #
    # A direct Profile cannot serve this test: Guidance never scores its models,
    # so Role mode is impossible there. Find the proxy Profile instead.
    from lane.config import load_profiles

    proxies = [
        name
        for name, profile in load_profiles(config / "profiles.toml").items()
        if not profile.is_direct
    ]
    if not proxies:
        pytest.skip("no proxy Profile is registered; Role mode needs one")
    profile_name = proxies[0]

    brief = tmp_path / "brief.md"
    brief.write_text(BRIEFING, encoding="utf-8")

    env = dict(os.environ)
    env["CLAUDE_LANES_CONFIG_HOME"] = str(config)
    env["CLAUDE_LANES_STATE_HOME"] = str(tmp_path / "state")

    done = subprocess.run(
        [
            str(lane_bin), "dispatch",
            "--role", "bulk",
            "--profile", profile_name,
            "--brief", str(brief),
            "--cwd", str(seeded_repo),
            "--accept", "python3 -m pytest test_calc.py -q",
            "--wait",
        ],
        env=env,
        capture_output=True,
        text=True,
        timeout=900,
    )
    assert done.returncode == 0, done.stderr

    document = json.loads(done.stdout)
    run_dir = Path(document["paths"]["dir"])

    # The Run directory holds the whole record.
    for name in ("meta.json", "briefing.md", "baseline.json", "result.json"):
        assert (run_dir / name).exists(), f"{name} is missing"
    events_file = run_dir / "attempt-01.jsonl"
    assert events_file.exists(), "the Lane's own output"
    assert (run_dir / "attempt-01.record.json").exists(), "this tool's record"

    # ADR 0011. The transcript is a stream, one JSON object per line, and its
    # last event is the result document `classify` reads. Measured 2026-08-01
    # against a real free Route: 29 events over five kinds.
    events = [
        json.loads(line)
        for line in events_file.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    assert len(events) > 1, "a stream, not one buffered document"
    assert events[-1]["type"] == "result"
    assert all(
        event.get("type") != "stream_event" for event in events
    ), "a chunk event is consumed for the Progress Record and never stored"

    # The Attempt is over, so the Run states its Result and not a Progress
    # Record. Two truths is one too many.
    assert not (run_dir / "progress.json").exists()

    # ADR 0013. A draw is classified by what its rate claims, never by the
    # figure the harness computed. Condition on the Route this Dispatch
    # actually resolved, so the assertion holds whichever one Guidance offered.
    spend = document["spend"]
    if document["attempts"][0]["route"].get("rate_is_list_price"):
        assert spend["billed_usd"] == 0.0, "a burn rate is never an invoice"
        assert spend["reference_burn_usd"] >= 0.0
    else:
        assert spend["reference_burn_usd"] == 0.0

    # Judge the Artifact and the acceptance, never the Lane's text.
    assert document["attempts"], "at least one Attempt is recorded"
    assert document["attempts"][0]["context_window_seen"] is not None
    assert document["artifact"]["files_changed"] >= 1
    assert "calc.py" in (run_dir / "artifact.diff").read_text(encoding="utf-8")
    assert document["accept"] is not None, "an acceptance command was given"
    assert document["verified"] is True, "lane re-ran the tests itself"
    assert document["accept"]["exit_code"] == 0
