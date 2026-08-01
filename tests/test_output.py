"""The agent-facing output: `output.py`'s document, and `report.py`'s CLI.

Every test builds a Run directory on disk directly, sets
`CLAUDE_LANES_STATE_HOME` to `tmp_path`, and reads the document `report_run`
or `list_runs` prints. No test spawns a Lane; ticket 09 owns only what a
finished or in-flight Run reports.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

import pytest

from lane import output
from lane.artifact import AcceptRecord, ArtifactSummary, EMPTY_SUMMARY
from lane.report import list_runs, report_run
from lane.runs import META_FILE, RESULT_FILE, Run, runs_root
from tests.conftest import FakeHost

MARKER_DIFF = "MARKER-DIFF-CONTENT-77f2"
MARKER_BRIEFING = "MARKER-BRIEFING-CONTENT-91ab"
MARKER_TRANSCRIPT = "MARKER-TRANSCRIPT-CONTENT-4c3d"


def _write_run_dir(
    tmp_path: Path,
    run_id: str,
    *,
    role: str = "implementer",
    cwd: Path | None = None,
    created: float = 1_800_000_000.0,
    pid: int | None = None,
) -> Run:
    directory = runs_root(tmp_path) / run_id
    directory.mkdir(parents=True)
    target_cwd = cwd if cwd is not None else (tmp_path / "work")
    target_cwd.mkdir(parents=True, exist_ok=True)
    meta = {
        "run_id": run_id,
        "role": role,
        "cwd": str(target_cwd.resolve()),
        "profile": "proxy",
        "options": {},
        "created": created,
        "pid": pid,
    }
    (directory / META_FILE).write_text(json.dumps(meta), encoding="utf-8")
    (directory / "briefing.md").write_text(
        f"a Briefing\n{MARKER_BRIEFING}\n", encoding="utf-8"
    )
    return Run(
        run_id=run_id,
        directory=directory,
        role=role,
        cwd=target_cwd.resolve(),
        profile="proxy",
        created=created,
    )


def _write_attempt(
    run: Run,
    n: int,
    *,
    alias: str = "alias-a",
    context_tokens: int | None = 200_000,
    compaction: str = "on",
    klass: str = "ok",
    detail: str = "completed",
    context_window_seen: int | None = 190_000,
    cost_usd: float | None = 0.01,
    num_turns: int | None = 4,
    artifact_empty: bool = False,
) -> None:
    body = {
        "n": n,
        "alias": alias,
        "context_tokens": context_tokens,
        "compaction": compaction,
        "artifact_empty": artifact_empty,
        "outcome": {
            "klass": klass,
            "detail": detail,
            "context_window_seen": context_window_seen,
            "cost_usd": cost_usd,
            "num_turns": num_turns,
            "alias_reported": alias,
            "permission_denials": [],
            "is_error": klass != "ok",
            "session_id": "session-1",
            "width_shortfall": False,
        },
    }
    run.attempt_record_path(n).write_text(json.dumps(body), encoding="utf-8")
    run.attempt_log_path(n).write_text(
        f"transcript for attempt {n}\n{MARKER_TRANSCRIPT}\n", encoding="utf-8"
    )


def _write_finished(
    run: Run,
    *,
    attempts: list[output.AttemptRecord],
    artifact: ArtifactSummary,
    accept: AcceptRecord | None,
    routes_untried: int = 0,
    advice: list[str] | None = None,
) -> dict[str, Any]:
    document = output.build_result(
        run, attempts, artifact, accept, routes_untried, advice or []
    )
    output.write_result(run, document)
    run.artifact_path.write_text(f"diff body\n{MARKER_DIFF}\n", encoding="utf-8")
    return document


def _attempt_record(n: int, klass: str, **kwargs: object) -> output.AttemptRecord:
    base = {
        "alias": "alias-a",
        "context_tokens": 200_000,
        "compaction": "on",
        "detail": "completed",
        "context_window_seen": 190_000,
        "cost_usd": 0.01,
        "num_turns": 4,
        "artifact_empty": False,
    }
    base.update(kwargs)
    from lane.classify import Outcome

    outcome = Outcome(
        klass=klass,  # type: ignore[arg-type]
        detail=str(base["detail"]),
        context_window_seen=base["context_window_seen"],  # type: ignore[arg-type]
        cost_usd=base["cost_usd"],  # type: ignore[arg-type]
        num_turns=base["num_turns"],  # type: ignore[arg-type]
        alias_reported=str(base["alias"]),
    )
    return output.AttemptRecord(
        n=n,
        alias=str(base["alias"]),
        context_tokens=base["context_tokens"],  # type: ignore[arg-type]
        cost_basis=str(base.get("cost_basis", "free")),
        compaction=str(base["compaction"]),
        outcome=outcome,
        artifact_empty=bool(base["artifact_empty"]),
    )


def _args(run_id: str = "", fmt: str = "json") -> argparse.Namespace:
    return argparse.Namespace(run_id=run_id, format=fmt)


def _list_args(
    cwd: Path | None = None, limit: int = 20, fmt: str = "json"
) -> argparse.Namespace:
    return argparse.Namespace(cwd=cwd, limit=limit, format=fmt)


# --- failure classes name what was tried and what remains ---------------


@pytest.mark.parametrize(
    "klass,detail",
    [
        ("provider_refusal", "quota"),
        ("cold_result", "exited clean, low turn count, no tool use"),
        ("thrashing", "autocompact thrashing"),
        ("permission_denied", "denied: Bash"),
        ("timeout", "the caller reported a timeout"),
        ("launch_failed", "the document is empty, truncated or not JSON"),
    ],
)
def test_every_failure_class_names_class_tried_and_untried(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, klass: str, detail: str
) -> None:
    monkeypatch.setenv("CLAUDE_LANES_STATE_HOME", str(tmp_path))
    attempts = [_attempt_record(1, klass, detail=detail)]
    run = _write_run_dir(tmp_path, "20260101T000000000000-aaaaaa")
    document = _write_finished(
        run,
        attempts=attempts,
        artifact=ArtifactSummary(files_changed=0, insertions=0, deletions=0, paths=()),
        accept=None,
        routes_untried=2,
    )
    assert document["attempts"][0]["class"] == klass
    assert document["attempts"][0]["detail"] == detail
    assert document["routes_untried"] == 2
    assert document["status"] == ("ok" if klass == "ok" else "failed")


# --- size cap -------------------------------------------------------------


def test_failed_dispatch_with_three_attempts_stays_under_forty_lines(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    host: FakeHost,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("CLAUDE_LANES_STATE_HOME", str(tmp_path))
    run = _write_run_dir(tmp_path, "20260101T000000000000-bbbbbb")
    attempts = [
        _attempt_record(1, "provider_refusal", detail="quota"),
        _attempt_record(2, "permission_denied", detail="denied: Bash"),
        _attempt_record(3, "launch_failed", detail="the document is not JSON"),
    ]
    _write_finished(
        run,
        attempts=attempts,
        artifact=ArtifactSummary(files_changed=0, insertions=0, deletions=0, paths=()),
        accept=None,
        routes_untried=0,
        advice=["1 Lane(s) in flight", "session spend so far: $0.03"],
    )
    code = report_run(_args(run_id=run.run_id), host)
    assert code == 0
    printed = capsys.readouterr().out
    line_count = printed.count("\n")
    assert line_count <= 40, f"printed output ran {line_count} lines:\n{printed}"
    # still fully valid, parseable JSON
    json.loads(printed)


# --- never leak bulk content ----------------------------------------------


def test_document_never_names_diff_briefing_or_transcript_text(
    tmp_path: Path,
) -> None:
    run = _write_run_dir(tmp_path, "20260101T000000000000-cccccc")
    _write_attempt(run, 1, klass="provider_refusal", detail="quota")
    attempts = [_attempt_record(1, "provider_refusal", detail="quota")]
    document = _write_finished(
        run,
        attempts=attempts,
        artifact=ArtifactSummary(files_changed=0, insertions=0, deletions=0, paths=()),
        accept=AcceptRecord(
            command=("pytest",),
            exit_code=1,
            stdout="test output\n",
            stderr="",
            stdout_truncated=False,
            stderr_truncated=False,
        ),
    )
    pretty = json.dumps(document)
    assert MARKER_DIFF not in pretty
    assert MARKER_BRIEFING not in pretty
    assert MARKER_TRANSCRIPT not in pretty


# --- verified ---------------------------------------------------------


def test_verified_false_when_no_acceptance_ran(tmp_path: Path) -> None:
    run = _write_run_dir(tmp_path, "20260101T000000000000-dddddd")
    attempts = [_attempt_record(1, "ok")]
    document = _write_finished(
        run,
        attempts=attempts,
        artifact=ArtifactSummary(files_changed=1, insertions=1, deletions=0, paths=("a.txt",)),
        accept=None,
    )
    assert document["verified"] is False
    assert document["status"] == "ok"


def test_verified_false_when_acceptance_failed(tmp_path: Path) -> None:
    run = _write_run_dir(tmp_path, "20260101T000000000000-eeeeee")
    attempts = [_attempt_record(1, "ok")]
    document = _write_finished(
        run,
        attempts=attempts,
        artifact=ArtifactSummary(files_changed=1, insertions=1, deletions=0, paths=("a.txt",)),
        accept=AcceptRecord(
            command=("pytest",),
            exit_code=1,
            stdout="",
            stderr="",
            stdout_truncated=False,
            stderr_truncated=False,
        ),
    )
    assert document["verified"] is False
    assert document["status"] == "failed"


def test_verified_true_when_acceptance_passed(tmp_path: Path) -> None:
    run = _write_run_dir(tmp_path, "20260101T000000000000-ffffff")
    attempts = [_attempt_record(1, "ok")]
    document = _write_finished(
        run,
        attempts=attempts,
        artifact=ArtifactSummary(files_changed=1, insertions=1, deletions=0, paths=("a.txt",)),
        accept=AcceptRecord(
            command=("pytest",),
            exit_code=0,
            stdout="all good",
            stderr="",
            stdout_truncated=False,
            stderr_truncated=False,
        ),
    )
    assert document["verified"] is True
    assert document["status"] == "ok"


# --- report_run: unknown, in flight, finished, text ------------------------


def test_report_run_unknown_run_id_is_an_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, host: FakeHost, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("CLAUDE_LANES_STATE_HOME", str(tmp_path))
    code = report_run(_args(run_id="no-such-run"), host)
    assert code != 0
    captured = capsys.readouterr()
    assert "no-such-run" in captured.err


def test_report_run_in_flight_reports_running_not_failing(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    host: FakeHost,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("CLAUDE_LANES_STATE_HOME", str(tmp_path))
    run = _write_run_dir(
        tmp_path, "20260101T000000000000-gggggg", pid=None, created=host.now()
    )
    _write_attempt(run, 1, klass="ok")
    # no result.json written: the Dispatch has not stopped.
    code = report_run(_args(run_id=run.run_id), host)
    assert code == 0
    document = json.loads(capsys.readouterr().out)
    assert document["status"] == "running"
    assert document["attempts"][0]["alias"] == "alias-a"


def test_report_run_prints_finished_document(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    host: FakeHost,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("CLAUDE_LANES_STATE_HOME", str(tmp_path))
    run = _write_run_dir(tmp_path, "20260101T000000000000-hhhhhh")
    attempts = [_attempt_record(1, "ok")]
    _write_finished(
        run,
        attempts=attempts,
        artifact=ArtifactSummary(files_changed=1, insertions=2, deletions=0, paths=("a.txt",)),
        accept=None,
    )
    code = report_run(_args(run_id=run.run_id), host)
    assert code == 0
    document = json.loads(capsys.readouterr().out)
    assert document["run_id"] == run.run_id
    assert document["status"] == "ok"


def test_report_run_text_format_is_readable(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    host: FakeHost,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("CLAUDE_LANES_STATE_HOME", str(tmp_path))
    run = _write_run_dir(tmp_path, "20260101T000000000000-iiiiii")
    attempts = [_attempt_record(1, "ok")]
    _write_finished(
        run,
        attempts=attempts,
        artifact=ArtifactSummary(files_changed=1, insertions=2, deletions=0, paths=("a.txt",)),
        accept=None,
    )
    code = report_run(_args(run_id=run.run_id, fmt="text"), host)
    assert code == 0
    text = capsys.readouterr().out
    assert run.run_id in text
    assert "status=ok" in text
    with pytest.raises(json.JSONDecodeError):
        json.loads(text)


# --- list_runs -------------------------------------------------------------


def test_list_runs_shows_missing_cwd_rather_than_failing(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    host: FakeHost,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("CLAUDE_LANES_STATE_HOME", str(tmp_path))
    gone_cwd = tmp_path / "gone-work"
    run = _write_run_dir(tmp_path, "20260101T000000000000-jjjjjj", cwd=gone_cwd)
    attempts = [_attempt_record(1, "ok")]
    _write_finished(
        run,
        attempts=attempts,
        artifact=ArtifactSummary(files_changed=0, insertions=0, deletions=0, paths=()),
        accept=None,
    )
    # delete the working directory the Run named.
    import shutil

    shutil.rmtree(gone_cwd)

    code = list_runs(_list_args(), host)
    assert code == 0
    document = json.loads(capsys.readouterr().out)
    assert len(document["runs"]) == 1
    assert document["runs"][0]["cwd_exists"] is False


def test_list_runs_skips_malformed_run_directory(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    host: FakeHost,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("CLAUDE_LANES_STATE_HOME", str(tmp_path))
    good = _write_run_dir(tmp_path, "20260101T000000000000-kkkkkk")
    attempts = [_attempt_record(1, "ok")]
    _write_finished(
        good,
        attempts=attempts,
        artifact=ArtifactSummary(files_changed=0, insertions=0, deletions=0, paths=()),
        accept=None,
    )

    broken_dir = runs_root(tmp_path) / "20260101T000000000000-lllllll"
    broken_dir.mkdir(parents=True)
    (broken_dir / META_FILE).write_text("{not valid json", encoding="utf-8")

    code = list_runs(_list_args(), host)
    assert code == 0
    document = json.loads(capsys.readouterr().out)
    run_ids = [entry["run_id"] for entry in document["runs"]]
    assert good.run_id in run_ids
    assert broken_dir.name in document["skipped"]


def test_list_runs_honours_limit_and_newest_first(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    host: FakeHost,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("CLAUDE_LANES_STATE_HOME", str(tmp_path))
    ids = [
        "20260101T000000000000-aaaaaa",
        "20260102T000000000000-bbbbbb",
        "20260103T000000000000-cccccc",
    ]
    for run_id in ids:
        run = _write_run_dir(tmp_path, run_id)
        attempts = [_attempt_record(1, "ok")]
        _write_finished(
            run,
            attempts=attempts,
            artifact=ArtifactSummary(
                files_changed=0, insertions=0, deletions=0, paths=()
            ),
            accept=None,
        )

    code = list_runs(_list_args(limit=2), host)
    assert code == 0
    document = json.loads(capsys.readouterr().out)
    assert [entry["run_id"] for entry in document["runs"]] == list(reversed(ids))[:2]


def test_list_runs_filters_by_cwd(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    host: FakeHost,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("CLAUDE_LANES_STATE_HOME", str(tmp_path))
    cwd_a = tmp_path / "a"
    cwd_b = tmp_path / "b"
    run_a = _write_run_dir(tmp_path, "20260101T000000000000-aaaaaa", cwd=cwd_a)
    run_b = _write_run_dir(tmp_path, "20260101T000000000001-bbbbbb", cwd=cwd_b)
    for run in (run_a, run_b):
        attempts = [_attempt_record(1, "ok")]
        _write_finished(
            run,
            attempts=attempts,
            artifact=ArtifactSummary(
                files_changed=0, insertions=0, deletions=0, paths=()
            ),
            accept=None,
        )

    code = list_runs(_list_args(cwd=cwd_a), host)
    assert code == 0
    document = json.loads(capsys.readouterr().out)
    assert [entry["run_id"] for entry in document["runs"]] == [run_a.run_id]


def test_list_runs_text_format_is_readable(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    host: FakeHost,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("CLAUDE_LANES_STATE_HOME", str(tmp_path))
    run = _write_run_dir(tmp_path, "20260101T000000000000-mmmmmm")
    attempts = [_attempt_record(1, "ok")]
    _write_finished(
        run,
        attempts=attempts,
        artifact=ArtifactSummary(files_changed=0, insertions=0, deletions=0, paths=()),
        accept=None,
    )
    code = list_runs(_list_args(fmt="text"), host)
    assert code == 0
    text = capsys.readouterr().out
    assert run.run_id in text
    with pytest.raises(json.JSONDecodeError):
        json.loads(text)


# --- load_attempt_records --------------------------------------------------


def test_load_attempt_records_reads_files_in_order(tmp_path: Path) -> None:
    run = _write_run_dir(tmp_path, "20260101T000000000000-nnnnnn")
    _write_attempt(run, 1, klass="provider_refusal", detail="quota")
    _write_attempt(run, 2, klass="ok")
    records = output.load_attempt_records(run)
    assert [record.n for record in records] == [1, 2]
    assert records[0].outcome.klass == "provider_refusal"
    assert records[1].outcome.klass == "ok"


def test_load_attempt_records_stops_at_malformed_file(tmp_path: Path) -> None:
    run = _write_run_dir(tmp_path, "20260101T000000000000-oooooo")
    _write_attempt(run, 1, klass="ok")
    run.attempt_record_path(2).write_text("{not valid", encoding="utf-8")
    records = output.load_attempt_records(run)
    assert [record.n for record in records] == [1]


def test_the_renderer_round_trips_every_document_it_prints() -> None:
    """A hand-rolled serializer must stay valid JSON.

    `report.py` renders one line per top-level key to keep the document
    small for an agent reader. That is a custom serializer, so it needs a
    round-trip guard: awkward strings must survive it exactly.
    """
    from lane.report import _render_json

    document = {
        "run_id": "20260101T000000000000-aaaaaa",
        "detail": 'quota "exceeded"\nsecond line\ttabbed',
        "unicode": "æøå ✓ \\ backslash",
        "attempts": [{"n": i, "alias": f"claude-p-m{i}", "cost_usd": 0.5} for i in range(3)],
        "accept": None,
        "verified": False,
        "nested": {"a": [1, 2, {"b": None}]},
    }
    assert json.loads(_render_json(document)) == document


def test_a_three_attempt_failure_document_stays_small() -> None:
    """Size is the real cost to an agent reader, not the line count."""
    from lane.report import _render_json

    document = {
        "run_id": "20260101T000000000000-aaaaaa",
        "role": "reviewer",
        "status": "failed",
        "verified": False,
        "attempts": [
            {
                "n": n,
                "alias": "claude-provider-a-model-1m-1[1m]",
                "context_tokens": 1_000_000,
                "context_window_seen": 1_000_000,
                "compaction": "on",
                "class": "provider_refusal",
                "detail": "quota",
                "artifact_empty": True,
                "advanced": True,
                "cost_usd": 0.0,
                "num_turns": 2,
            }
            for n in (1, 2, 3)
        ],
        "artifact": {"files_changed": 0, "insertions": 0, "deletions": 0},
        "accept": None,
        "routes_untried": 3,
        "advice": ["2 Lanes are running", "this session has spent 1.42 USD"],
        "paths": {"dir": "/s/runs/x", "diff": "/s/runs/x/artifact.diff"},
    }
    rendered = _render_json(document)
    assert len(rendered) < 2_000, f"document is {len(rendered)} characters"
    assert json.loads(rendered) == document


def test_every_attempt_reports_the_cost_basis_it_spent_on() -> None:
    """ADR 0006 claims this, so a test must hold it.

    The orchestrator tracks burn by Cost Basis, not only by total. Without the
    basis it cannot tell a drained flat-rate window from real metered spend.
    """
    record = _attempt_record(1, "ok")
    body = output.attempt_to_dict(record)
    assert "cost_basis" in body
    assert body["cost_basis"] == record.cost_basis


# --- the chain keys are never absent ----------------------------------------


def _run() -> Run:
    """A Run with no directory on disk. These builders touch no filesystem."""
    return Run(
        run_id="20260801T120000000000-aaaaaa",
        directory=Path("/tmp/lane-run"),
        role="implementer",
        cwd=Path("/tmp/work"),
        profile="proxy",
        created=1_800_000_000.0,
    )


def test_every_document_shape_carries_the_chain_keys() -> None:
    """A key that appears only on the interesting day is a key nobody writes a
    reader for. Issues 04 and 05 both require these to be always present."""
    run = _run()
    shapes = [
        output.build_result(run, [], EMPTY_SUMMARY, None, 0, []),
        output.build_partial_result(run, [], [], running=True),
        output.build_no_route_result(run, [], {"filter": "cost_basis"}, []),
    ]

    for document in shapes:
        assert document["chain_dropped"] == []
        assert document["chain_unreachable"] == 0


def test_a_stated_chain_reaches_every_builder() -> None:
    run = _run()
    chain = {
        "chain_dropped": [{"model": "gone", "filter": "model_not_offered"}],
        "chain_unreachable": 2,
    }

    document = output.build_result(run, [], EMPTY_SUMMARY, None, 0, [], chain=chain)

    assert document["chain_unreachable"] == 2
    assert document["chain_dropped"][0]["model"] == "gone"
