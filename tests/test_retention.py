"""Tests for `lane.retention`.

Build Run directories directly on disk. No Dispatch runs here.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

import pytest

from lane import runs
from lane.retention import (
    PruneRules,
    RetentionError,
    parse_duration,
    prune_runs,
    select_for_removal,
)
from tests.conftest import FakeHost


def _make_run(
    root: Path,
    run_id: str,
    *,
    created: float,
    cwd: Path,
    pid: int | None = None,
    finished: bool = True,
) -> runs.Run:
    directory = root / "runs" / run_id
    directory.mkdir(parents=True)
    meta = {
        "run_id": run_id,
        "role": "coder",
        "cwd": str(cwd),
        "profile": "proxy",
        "options": {},
        "created": created,
        "pid": pid,
    }
    (directory / "meta.json").write_text(json.dumps(meta), encoding="utf-8")
    (directory / "briefing.md").write_text("hi", encoding="utf-8")
    if finished:
        (directory / "result.json").write_text("{}", encoding="utf-8")
    (directory / "artifact.diff").write_text("x" * 100, encoding="utf-8")
    return runs.Run(
        run_id=run_id,
        directory=directory,
        role="coder",
        cwd=cwd,
        profile="proxy",
        created=created,
    )


def _link_latest(root: Path, cwd: Path, run: runs.Run) -> Path:
    link_dir = root / "runs" / runs.LATEST_BY_CWD_DIR
    link_dir.mkdir(parents=True, exist_ok=True)
    link_path = link_dir / runs._cwd_hash(cwd)
    link_path.symlink_to(run.directory)
    return link_path


def test_parse_duration_accepts_documented_forms() -> None:
    assert parse_duration("30m") == 30 * 60
    assert parse_duration("12h") == 12 * 3600
    assert parse_duration("7d") == 7 * 86400
    assert parse_duration("2w") == 2 * 604800


def test_parse_duration_rejects_a_bad_form() -> None:
    with pytest.raises(RetentionError, match="m, h, d or w"):
        parse_duration("3 months")


def test_keep_selects_the_oldest_and_keeps_the_newest(tmp_path: Path) -> None:
    cwd = tmp_path / "work"
    run_ids = [f"2026070100000{n}00-aaaaaa" for n in range(7)]
    candidates = [
        runs.Run(
            run_id=rid,
            directory=tmp_path / rid,
            role="coder",
            cwd=cwd,
            profile="proxy",
            created=float(i),
        )
        for i, rid in enumerate(run_ids)
    ]
    selected = select_for_removal(
        candidates, PruneRules(keep=5), now=1000.0, in_flight=set()
    )
    selected_ids = {run.run_id for run in selected}
    assert selected_ids == set(run_ids[:2])


def test_older_than_selects_only_runs_past_the_cutoff(tmp_path: Path) -> None:
    cwd = tmp_path / "work"
    old = runs.Run(
        run_id="20260101T000000000000-aaaaaa",
        directory=tmp_path / "old",
        role="coder",
        cwd=cwd,
        profile="proxy",
        created=100.0,
    )
    new = runs.Run(
        run_id="20260102T000000000000-bbbbbb",
        directory=tmp_path / "new",
        role="coder",
        cwd=cwd,
        profile="proxy",
        created=900.0,
    )
    selected = select_for_removal(
        [old, new], PruneRules(cutoff=500.0), now=1000.0, in_flight=set()
    )
    assert [run.run_id for run in selected] == [old.run_id]


def test_both_rules_together_require_agreement(tmp_path: Path) -> None:
    cwd = tmp_path / "work"
    # a: old, and among the oldest (would be pruned by both rules)
    # b: old, but among the newest 2 kept by --keep
    # c: new, and not selected by --older-than
    ids = ["a" * 20 + "-1", "b" * 20 + "-2", "c" * 20 + "-3"]
    candidates = [
        runs.Run(
            run_id=ids[0],
            directory=tmp_path / "a",
            role="coder",
            cwd=cwd,
            profile="proxy",
            created=1.0,
        ),
        runs.Run(
            run_id=ids[1],
            directory=tmp_path / "b",
            role="coder",
            cwd=cwd,
            profile="proxy",
            created=2.0,
        ),
        runs.Run(
            run_id=ids[2],
            directory=tmp_path / "c",
            role="coder",
            cwd=cwd,
            profile="proxy",
            created=900.0,
        ),
    ]
    selected = select_for_removal(
        candidates,
        PruneRules(cutoff=500.0, keep=2),
        now=1000.0,
        in_flight=set(),
    )
    # sorted by run_id: a < b < c. keep=2 keeps the newest 2 (b, c),
    # so older_than_ids={a,b} and keep_ids={a}; intersection is {a}.
    assert [run.run_id for run in selected] == [ids[0]]


def test_a_run_in_flight_is_never_selected(tmp_path: Path) -> None:
    cwd = tmp_path / "work"
    run = runs.Run(
        run_id="20260101T000000000000-aaaaaa",
        directory=tmp_path / "a",
        role="coder",
        cwd=cwd,
        profile="proxy",
        created=1.0,
    )
    selected = select_for_removal(
        [run],
        PruneRules(cutoff=500.0, keep=0),
        now=1000.0,
        in_flight={run.run_id},
    )
    assert selected == []


def test_prune_runs_bare_call_without_a_rule_is_rejected(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, host: FakeHost
) -> None:
    monkeypatch.setenv("CLAUDE_LANES_STATE_HOME", str(tmp_path))
    _make_run(tmp_path, "20260101T000000000000-aaaaaa", created=1.0, cwd=tmp_path)
    args = argparse.Namespace(
        older_than=None, keep=None, dry_run=False, format="json"
    )
    with pytest.raises(AssertionError):
        prune_runs(args, host)
    assert (tmp_path / "runs" / "20260101T000000000000-aaaaaa").exists()


def test_prune_runs_dry_run_lists_and_removes_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, host: FakeHost, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("CLAUDE_LANES_STATE_HOME", str(tmp_path))
    cwd = tmp_path / "work"
    run = _make_run(
        tmp_path, "20260101T000000000000-aaaaaa", created=1.0, cwd=cwd
    )
    args = argparse.Namespace(
        older_than=None, keep=0, dry_run=True, format="json"
    )
    exit_code = prune_runs(args, host)
    assert exit_code == 0
    assert run.directory.exists()
    out = json.loads(capsys.readouterr().out)
    assert out["dry_run"] is True
    assert out["removed"] == [run.run_id]
    assert out["freed_bytes"] > 0


def test_prune_runs_cleans_a_stale_latest_by_cwd_symlink_but_not_a_live_one(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, host: FakeHost
) -> None:
    monkeypatch.setenv("CLAUDE_LANES_STATE_HOME", str(tmp_path))
    root = tmp_path
    cwd_a = tmp_path / "a-work"
    cwd_b = tmp_path / "b-work"
    doomed = _make_run(
        root, "20260101T000000000000-aaaaaa", created=1.0, cwd=cwd_a
    )
    survivor = _make_run(
        root, "20260102T000000000000-bbbbbb", created=900.0, cwd=cwd_b
    )
    stale_link = _link_latest(root, cwd_a, doomed)
    live_link = _link_latest(root, cwd_b, survivor)

    args = argparse.Namespace(
        older_than=None, keep=1, dry_run=False, format="json"
    )
    prune_runs(args, host)

    assert not doomed.directory.exists()
    assert survivor.directory.exists()
    assert not stale_link.exists()
    assert live_link.is_symlink()
    assert live_link.resolve() == survivor.directory.resolve()


def test_prune_runs_reports_freed_space_and_deletes_on_a_real_prune(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, host: FakeHost, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("CLAUDE_LANES_STATE_HOME", str(tmp_path))
    cwd = tmp_path / "work"
    run = _make_run(
        tmp_path, "20260101T000000000000-aaaaaa", created=1.0, cwd=cwd
    )
    args = argparse.Namespace(
        older_than=None, keep=0, dry_run=False, format="text"
    )
    exit_code = prune_runs(args, host)
    assert exit_code == 0
    assert not run.directory.exists()
    out = capsys.readouterr().out
    assert run.run_id in out
    assert "freed_bytes:" in out


def test_prune_runs_never_removes_a_running_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, host: FakeHost
) -> None:
    monkeypatch.setenv("CLAUDE_LANES_STATE_HOME", str(tmp_path))
    cwd = tmp_path / "work"
    run = _make_run(
        tmp_path,
        "20260101T000000000000-aaaaaa",
        created=1.0,
        cwd=cwd,
        pid=4321,
        finished=False,
    )
    host.alive_pids.add(4321)
    args = argparse.Namespace(
        older_than="1m", keep=0, dry_run=False, format="json"
    )
    prune_runs(args, host)
    assert run.directory.exists()
