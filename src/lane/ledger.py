"""The ledger, and the advice built from it.

This module advises. It never enforces. It never refuses a Dispatch, never
queues one, never sleeps and never raises to stop work. Every function here
computes and returns data. See `spec.md`, section "Advice, never
enforcement".

That boundary holds for the allowance counters too. `attempts_on` and
`lanes_in_flight_on` report a count; Selection decides what a count means and
raises `NoRoute`. The refusal stays in one place, beside every other filter.

Warning: an allowance count here covers this tool's own Dispatches only. A
Subagent, a plain `claude` session and any other client draw on the same
credential and are invisible to this file. So a count is a floor on the draw,
never the provider's ceiling. Every message built from one must say so.

The ledger is one JSON file in the state directory, never inside a
repository. It records, per Run: the run id, the `cwd`, the pid, the
state, the role and the accrued cost. A Dispatch's cost accrues from each
Attempt's `total_cost_usd`, read from the harness's own JSON.

Concurrency and spend are advice only. `lanes_in_flight` counts through
`runs.is_in_flight`, so a killed Lane is never counted as running. A soft
ceiling that is exceeded adds one line to the advice list and changes
nothing else.
"""

from __future__ import annotations

import fcntl
import json
import os
import statistics
from contextlib import contextmanager
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, Callable, Iterator

from lane import runs
from lane.config import state_home
from lane.host import Host

LEDGER_FILE = "ledger.json"

# How many of the most recent Dispatches count toward the median cost.
# Older Attempts describe a different Briefing mix and would blur the
# signal a same-day outlier note needs.
RECENT_WINDOW = 20

# A Dispatch costing this many times the recent median earns an outlier
# note. Three times the median survives ordinary cost variance between
# Roles (a planner reads more, a bulk pass touches many files) while
# still catching the kind of runaway loop PRD story 35 asks to notice.
OUTLIER_MULTIPLE = 3.0

STATE_RUNNING = "running"
STATE_FINISHED = "finished"
STATE_ABANDONED = "abandoned"

# Soft ceilings are advice-only defaults. A caller may override either.
# No third configuration file was added for these; see the ticket 10
# report for why.
DEFAULT_SOFT_CEILING_LANES = 5
DEFAULT_SOFT_CEILING_SESSION_USD = 20.0


@dataclass(frozen=True)
class Draw:
    """One Attempt's draw on one Allowance, at one time.

    A Run can draw on several Allowances, because the failover walk moves
    between Routes. So a draw is recorded per Attempt and never per Run.

    `rate_is_list_price` decides whether this draw is a Billed Draw or a
    Reference Burn. Guidance derives it from Cost Basis — true for `free` and
    `flat_rate` — so the two fields state one fact and cannot disagree. Both
    are recorded because the ledger reports per basis as well as per credential.

    `None` means only that an older build wrote the row, and such a draw reads
    as unclassified rather than guessed at. See ADR 0013.
    """

    allowance: str
    at: float
    cost_usd: float = 0.0
    cost_basis: str | None = None
    rate_is_list_price: bool | None = None

    def as_dict(self) -> dict[str, Any]:
        return {
            "allowance": self.allowance,
            "at": self.at,
            "cost_usd": self.cost_usd,
            "cost_basis": self.cost_basis,
            "rate_is_list_price": self.rate_is_list_price,
        }

    @staticmethod
    def from_dict(body: dict[str, Any]) -> "Draw":
        rate = body.get("rate_is_list_price")
        return Draw(
            allowance=str(body["allowance"]),
            at=float(body["at"]),
            cost_usd=float(body.get("cost_usd", 0.0)),
            cost_basis=(
                None if body.get("cost_basis") is None else str(body["cost_basis"])
            ),
            rate_is_list_price=None if rate is None else bool(rate),
        )


@dataclass(frozen=True)
class LedgerEntry:
    """One Run's row in the ledger."""

    run_id: str
    cwd: str
    pid: int | None
    state: str
    role: str
    cost_usd: float
    # Every Attempt this Run made, and which Allowance each one drew on.
    draws: tuple[Draw, ...] = ()

    def as_dict(self) -> dict[str, Any]:
        return {
            "run_id": self.run_id,
            "cwd": self.cwd,
            "pid": self.pid,
            "state": self.state,
            "role": self.role,
            "cost_usd": self.cost_usd,
            "draws": [draw.as_dict() for draw in self.draws],
        }

    @staticmethod
    def from_dict(body: dict[str, Any]) -> "LedgerEntry":
        return LedgerEntry(
            run_id=str(body["run_id"]),
            cwd=str(body["cwd"]),
            pid=(None if body.get("pid") is None else int(body["pid"])),
            state=str(body["state"]),
            role=str(body["role"]),
            cost_usd=float(body.get("cost_usd", 0.0)),
            draws=tuple(
                Draw.from_dict(entry) for entry in body.get("draws") or ()
            ),
        )


def ledger_path(state_root: Path | None = None) -> Path:
    """Where the ledger file lives. Never inside a repository."""
    return (state_root or state_home()) / LEDGER_FILE


def load_ledger(state_root: Path | None = None) -> dict[str, LedgerEntry]:
    """Read every recorded Run. An absent ledger reads as empty."""
    path = ledger_path(state_root)
    if not path.exists():
        return {}
    with path.open("r", encoding="utf-8") as handle:
        raw = json.loads(handle.read() or "{}")
    return {run_id: LedgerEntry.from_dict(body) for run_id, body in raw.items()}


def _write_ledger(
    entries: dict[str, LedgerEntry], state_root: Path | None = None
) -> None:
    """Replace the ledger in one atomic step.

    Warning: never write this file in place. A Dispatch that dies part way
    through would leave a truncated ledger, and every other Run reads it.
    """
    path = ledger_path(state_root)
    path.parent.mkdir(parents=True, exist_ok=True)
    body = {run_id: entry.as_dict() for run_id, entry in entries.items()}
    text = json.dumps(body, indent=2, sort_keys=True) + "\n"
    temporary = path.with_name(f"{path.name}.new.{os.getpid()}")
    temporary.write_text(text, encoding="utf-8")
    os.replace(temporary, path)


@contextmanager
def _locked(state_root: Path | None = None) -> Iterator[None]:
    """Hold an exclusive lock over the ledger.

    Warning: a read, a change and a write must happen under one lock.
    Several Lanes run at once by design, so two unlocked updates would lose
    one another. The lock is advisory and holds only between processes that
    take it, which is every writer here.
    """
    path = ledger_path(state_root)
    path.parent.mkdir(parents=True, exist_ok=True)
    lock_path = path.with_suffix(".lock")
    handle = os.open(lock_path, os.O_CREAT | os.O_RDWR, 0o600)
    try:
        fcntl.flock(handle, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(handle, fcntl.LOCK_UN)
    finally:
        os.close(handle)


def _update(
    change: Callable[[dict[str, LedgerEntry]], LedgerEntry],
    state_root: Path | None = None,
) -> LedgerEntry:
    """Read, change and write the ledger under one lock."""
    with _locked(state_root):
        entries = load_ledger(state_root)
        updated = change(entries)
        _write_ledger(entries, state_root)
        return updated


def record_run(
    run: runs.Run,
    *,
    pid: int | None,
    state: str = STATE_RUNNING,
    state_root: Path | None = None,
) -> LedgerEntry:
    """Record or update a Run's ledger entry.

    A repeated call for the same `run_id` overwrites the earlier row and
    keeps any cost already recorded against it.
    """
    def change(entries: dict[str, LedgerEntry]) -> LedgerEntry:
        existing = entries.get(run.run_id)
        cost_usd = existing.cost_usd if existing is not None else 0.0
        draws = existing.draws if existing is not None else ()
        entry = LedgerEntry(
            run_id=run.run_id,
            cwd=str(run.cwd),
            pid=pid,
            state=state,
            role=run.role,
            cost_usd=cost_usd,
            draws=draws,
        )
        entries[run.run_id] = entry
        return entry

    return _update(change, state_root)


def record_attempt_cost(
    run_id: str,
    cost_usd: float,
    *,
    allowance: str | None = None,
    at: float | None = None,
    cost_basis: str | None = None,
    rate_is_list_price: bool | None = None,
    state_root: Path | None = None,
) -> LedgerEntry:
    """Add one Attempt's `total_cost_usd` to a Run's accrued cost.

    Name the Allowance the Attempt drew on, and the time it drew, so a later
    Dispatch can count draws per credential. Omit both to record cost alone.

    Name `cost_basis` and `rate_is_list_price` too, so the draw can later be
    read as a Billed Draw or a Reference Burn. A caller that knows the Route
    always knows both. See ADR 0013.

    Create the row when none exists. This ledger carries advice, and advice
    must never stop a Dispatch. A Run whose row was pruned, or which a
    supervisor picked up from another state directory, still records its cost.
    """
    def change(entries: dict[str, LedgerEntry]) -> LedgerEntry:
        current = entries.get(run_id)
        if current is None:
            current = LedgerEntry(
                run_id=run_id,
                cwd="",
                pid=None,
                state=STATE_RUNNING,
                role="",
                cost_usd=0.0,
            )
        draws = current.draws
        if allowance is not None and at is not None:
            draws = draws + (
                Draw(
                    allowance=allowance,
                    at=at,
                    cost_usd=cost_usd,
                    cost_basis=cost_basis,
                    rate_is_list_price=rate_is_list_price,
                ),
            )
        updated = replace(
            current, cost_usd=current.cost_usd + cost_usd, draws=draws
        )
        entries[run_id] = updated
        return updated

    return _update(change, state_root)


def mark_finished(run_id: str, *, state_root: Path | None = None) -> None:
    """Stamp a Run's row `finished`, at the moment its walk writes a result.

    Nothing decides on this field, which is how it stayed wrong: measured
    2026-08-01, 35 of 111 rows read `running` and none of them was. The field
    is read by a person and by the caller's own tooling, so a stored lie is a
    lie downstream.

    Two words only. `finished` and `abandoned` describe the Driver. The
    outcome of the work is `status` in `result.json`, and this file never
    copies it.

    A row that no longer exists is not an error. Advice never raises, and a
    pruned row must not break a walk that is finishing.
    """
    def change(entries: dict[str, LedgerEntry]) -> LedgerEntry | None:
        current = entries.get(run_id)
        if current is None:
            return None
        updated = replace(current, state=STATE_FINISHED)
        entries[run_id] = updated
        return updated

    with _locked(state_root):
        entries = load_ledger(state_root)
        if change(entries) is not None:
            _write_ledger(entries, state_root)


def lanes_in_flight(host: Host, *, state_root: Path | None = None) -> int:
    """Count Lanes in flight, through `runs.is_in_flight`.

    A killed Lane's pid is gone, so `runs.is_in_flight` reports it as not
    running and this count excludes it.
    """
    entries = load_ledger(state_root)
    root = runs.runs_root(state_root)
    count = 0
    for entry in entries.values():
        run_dir = root / entry.run_id
        if not run_dir.exists():
            continue
        if runs.is_in_flight(run_dir, host):
            count += 1
    return count


def lanes_in_flight_on(
    host: Host, allowance: str, *, state_root: Path | None = None
) -> int:
    """Count Lanes in flight whose most recent Attempt drew on this Allowance.

    Reads the last draw, not every draw. A Run that failed over from one
    Allowance to another holds the second one now, and only the second one is
    occupied.

    Warning: this counts this tool's Dispatches only. See the module docstring.
    """
    entries = load_ledger(state_root)
    root = runs.runs_root(state_root)
    count = 0
    for entry in entries.values():
        if not entry.draws or entry.draws[-1].allowance != allowance:
            continue
        run_dir = root / entry.run_id
        if not run_dir.exists():
            continue
        if runs.is_in_flight(run_dir, host):
            count += 1
    return count


def attempts_on(
    host: Host,
    allowance: str,
    window_seconds: float,
    *,
    state_root: Path | None = None,
) -> int:
    """Count Attempts made on this Allowance inside the window.

    The window ends now and runs back `window_seconds`. Reads every draw, not
    only the last: each Attempt drew once, whether the walk stayed or moved on.

    Warning: this counts this tool's Dispatches only. See the module docstring.
    """
    floor = host.now() - window_seconds
    return sum(
        1
        for entry in load_ledger(state_root).values()
        for draw in entry.draws
        if draw.allowance == allowance and draw.at >= floor
    )


def mark_abandoned(
    host: Host, *, state_root: Path | None = None
) -> list[str]:
    """Mark a Run abandoned when its pid is gone and it wrote no result.

    Returns the run ids newly marked. Uses `runs.is_in_flight` to decide
    a Run is not running, then checks for `result.json` to tell an
    abandoned Run apart from one that finished cleanly.
    """
    root = runs.runs_root(state_root)
    marked: list[str] = []
    with _locked(state_root):
        entries = load_ledger(state_root)
        for run_id, entry in entries.items():
            if entry.state == STATE_ABANDONED:
                continue
            run_dir = root / run_id
            if not run_dir.exists():
                continue
            if runs.is_in_flight(run_dir, host):
                continue
            if (run_dir / runs.RESULT_FILE).exists():
                continue
            entries[run_id] = replace(entry, state=STATE_ABANDONED)
            marked.append(run_id)
        if marked:
            _write_ledger(entries, state_root)
    return marked


def recorded_cost_total(*, state_root: Path | None = None) -> float:
    """Sum every recorded Attempt cost, of every kind, across the ledger.

    Warning: this is not money. It adds a Billed Draw to a Reference Burn, so
    on a subscription night it states a four-figure total that nobody is
    charged. It answers one question only: how much cost has this tool
    recorded at all. Read `spend_report` for the question about money, and
    never render this figure against a currency ceiling. See ADR 0013.

    Named for what it is. It was `session_spend`, and a caller reading that
    name had no way to learn the number was not money.
    """
    return sum(entry.cost_usd for entry in load_ledger(state_root).values())


def spend_report(*, state_root: Path | None = None) -> dict[str, Any]:
    """Split every recorded draw into the two claims it can make.

    A **Billed Draw** becomes an invoice: a Route whose Cost Basis is
    `metered`, `passthrough` or `unknown`. Only this figure meets a currency
    ceiling. A `passthrough` Route billing a subscription is counted here and
    should not be; nothing `lane` reads states the caller's own plan, so the
    figure is conservative rather than exact. See ADR 0013.

    A **Reference Burn** draws on an allowance already paid for: `free` or
    `flat_rate`. Its figure is a burn rate, so it is reported per Allowance and
    per Cost Basis and is never added to a Billed Draw. Measured 2026-08-01: 75
    of 79 Routes on this machine are a Reference Burn.

    An **unclassified** draw was written by a build that recorded neither
    field. Nothing states which kind it was, so it is neither, and it stays out
    of the ceiling: a ceiling bounds what is spent next, and a row that cannot
    be classified cannot inform that.
    """
    billed = 0.0
    burn = 0.0
    unclassified = 0.0
    by_allowance: dict[str, float] = {}
    by_cost_basis: dict[str, float] = {}
    for entry in load_ledger(state_root).values():
        attributed = 0.0
        for draw in entry.draws:
            attributed += draw.cost_usd
            if draw.rate_is_list_price is None:
                unclassified += draw.cost_usd
                continue
            if not draw.rate_is_list_price:
                billed += draw.cost_usd
                continue
            burn += draw.cost_usd
            by_allowance[draw.allowance] = (
                by_allowance.get(draw.allowance, 0.0) + draw.cost_usd
            )
            basis = draw.cost_basis or "unknown"
            by_cost_basis[basis] = by_cost_basis.get(basis, 0.0) + draw.cost_usd
        # Cost the draws do not account for. A row written before a draw
        # carried its own cost holds the whole total here and nothing in its
        # draws, and a cost recorded with no Allowance makes no draw at all.
        # Either way the money exists and nothing states which kind it was, so
        # it reads as unclassified. Reading it as zero would lose it.
        unattributed = entry.cost_usd - attributed
        if unattributed > 0:
            unclassified += unattributed
    return {
        "billed_usd": billed,
        "reference_burn_usd": burn,
        "reference_burn_by_allowance": by_allowance,
        "reference_burn_by_cost_basis": by_cost_basis,
        "unclassified_usd": unclassified,
        "advisory": (
            "billed_usd is money. Every other figure here is a burn rate on an"
            " allowance already paid for: rank on it, never sum it into an"
            " invoice, and never add it to billed_usd."
        ),
    }


def recent_median_cost(
    *, state_root: Path | None = None, window: int = RECENT_WINDOW
) -> float | None:
    """Median cost of the most recent Dispatches, or `None` if none costed.

    "Most recent" follows the run id's own sort order, since a run id is
    built from a sortable timestamp.

    This mixes a Billed Draw with a Reference Burn, like `session_spend`. That
    is sound for the one thing it feeds: an outlier ratio, whose other side is
    the same mixture. It is not sound as money. See ADR 0013.
    """
    costed = sorted(
        (entry for entry in load_ledger(state_root).values() if entry.cost_usd > 0),
        key=lambda entry: entry.run_id,
    )
    recent = costed[-window:]
    if not recent:
        return None
    return statistics.median(entry.cost_usd for entry in recent)


def build_advice(
    host: Host,
    *,
    dispatch_cost_usd: float | None = None,
    soft_ceiling_lanes: int = DEFAULT_SOFT_CEILING_LANES,
    soft_ceiling_session_usd: float = DEFAULT_SOFT_CEILING_SESSION_USD,
    outlier_multiple: float = OUTLIER_MULTIPLE,
    state_root: Path | None = None,
) -> list[str]:
    """Build the advice list. Never refuses; only reports.

    Pass `dispatch_cost_usd` for the Dispatch just made, to check it
    against the recent median. Omit it to advise on the ledger alone.
    """
    advice: list[str] = []

    in_flight = lanes_in_flight(host, state_root=state_root)
    advice.append(f"{in_flight} Lane(s) in flight")
    if in_flight > soft_ceiling_lanes:
        advice.append(
            f"{in_flight} Lanes in flight passes the soft ceiling of "
            f"{soft_ceiling_lanes}"
        )

    # Money first, and money only. A Reference Burn never meets this ceiling:
    # it draws on an allowance already paid for, so rendering it in dollars
    # against a dollar limit reports an invoice nobody receives. See ADR 0013.
    report = spend_report(state_root=state_root)
    billed = float(report["billed_usd"])
    advice.append(f"session billed so far: ${billed:.2f}")
    if billed > soft_ceiling_session_usd:
        advice.append(
            f"session billed ${billed:.2f} passes the soft ceiling of "
            f"${soft_ceiling_session_usd:.2f}"
        )

    burn = float(report["reference_burn_usd"])
    if burn:
        by_allowance = report["reference_burn_by_allowance"]
        assert isinstance(by_allowance, dict)
        drawn = ", ".join(
            f"{allowance} {amount:.2f}"
            for allowance, amount in sorted(by_allowance.items())
        )
        advice.append(
            f"reference burn (not a bill): {burn:.2f} across {drawn}"
        )

    unclassified = float(report["unclassified_usd"])
    if unclassified:
        advice.append(
            f"{unclassified:.2f} of recorded cost is unclassified, from a Run"
            " written before a draw stated its rate; it meets no ceiling"
        )

    # The outlier note is a ratio, not a ceiling, and both sides of it are the
    # same mixture of Billed Draw and Reference Burn. So comparing them is
    # ranking a burn against a burn, which ADR 0013 permits. It is rendered
    # without a currency mark, because the figure is not money.
    if dispatch_cost_usd is not None:
        median = recent_median_cost(state_root=state_root)
        if median is not None and median > 0 and dispatch_cost_usd > (
            median * outlier_multiple
        ):
            advice.append(
                f"this Dispatch recorded {dispatch_cost_usd:.2f} of cost, "
                f"{outlier_multiple:g}x the recent median of {median:.2f};"
                " read the split above before reading that as money"
            )

    return advice
