"""The command surface.

A failed Lane is data, so `dispatch` exits 0 and reports the failure in its
JSON. A non-zero exit means `lane` itself could not run.
"""

from __future__ import annotations

import argparse
import dataclasses
import json
import sys
from pathlib import Path
from typing import Sequence, TextIO

from lane import config
from lane.errors import LaneError
from lane.host import Host, RealHost

EXIT_OK = 0
EXIT_USAGE = 2
EXIT_CONFIG = 3
EXIT_FAILED = 4


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="lane",
        description=(
            "Turn a Role and a Briefing into a Dispatch, and return evidence."
        ),
    )
    parser.add_argument("--roles", type=Path, help="path to roles.toml")
    parser.add_argument("--profiles", type=Path, help="path to profiles.toml")
    parser.add_argument(
        "--format",
        choices=("json", "text"),
        default="json",
        help="output format; JSON is the default because the reader is an agent",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    dispatch = sub.add_parser("dispatch", help="launch a Lane")
    dispatch.add_argument("--role", required=True)
    dispatch.add_argument(
        "--brief",
        required=False,
        default=None,
        type=str,
        help=(
            "path to the Briefing, or - for stdin. Required unless --dry-run "
            "is given: a dry run reads no Briefing, so it needs none"
        ),
    )
    dispatch.add_argument("--cwd", type=Path, default=Path("."))
    dispatch.add_argument("--accept", help="a command lane re-runs itself")
    dispatch.add_argument("--wait", action="store_true")
    dispatch.add_argument("--needs-width", action="store_true", default=None)
    dispatch.add_argument(
        "--no-needs-width", dest="needs_width", action="store_false"
    )
    dispatch.add_argument("--min-context", type=int)
    dispatch.add_argument("--axis", choices=config.VALID_AXES)
    dispatch.add_argument("--prefer", choices=config.VALID_TIERS)
    dispatch.add_argument(
        "--cost-basis",
        help=(
            "comma-separated Cost Bases this Dispatch may spend on, from "
            + ",".join(config.VALID_COST_BASES)
            + "; overrides the Role. `unknown` must be named to be used"
        ),
    )
    dispatch.add_argument(
        "--allowance",
        help=(
            "draw only on this Allowance, the credential a Route bills to. "
            "Failover still walks the remaining Routes inside it. `lane` never "
            "spreads load across Allowances by itself: which one to drain is a "
            "decision across tasks, so the caller makes it. Read "
            "`allowance_source` in the output before you trust a key"
        ),
    )
    dispatch.add_argument(
        "--exclude-allowance",
        help=(
            "comma-separated Allowances this Dispatch never draws on; "
            "overrides the Role. Use it to keep a bulk batch off a capped or "
            "fair-use provider that Cost Basis cannot single out"
        ),
    )
    dispatch.add_argument(
        "--max-concurrency",
        action="append",
        metavar="ALLOWANCE=N",
        help=(
            "the most concurrent Lanes to hold on one Allowance; repeatable. "
            "Counts this tool's own Dispatches only, so it caps `lane` and "
            "never the provider"
        ),
    )
    dispatch.add_argument(
        "--allow-fair-use",
        help=(
            "comma-separated fair-use Allowances this Dispatch may reach; "
            "overrides the Role. Guidance marks an Allowance `fair_use` when it "
            "is unmetered with no number stating the line, and Selection never "
            "fails over into one. Naming it is the point: pace bulk work there. "
            "`--allowance` names one too"
        ),
    )
    dispatch.add_argument(
        "--requires-capability",
        help=(
            "comma-separated capabilities every Route must state, such as "
            "tool_use or vision; overrides the Role"
        ),
    )
    dispatch.add_argument(
        "--require",
        action="append",
        metavar="PATH",
        help=(
            "a path this Dispatch cannot work without; repeatable. Resolved "
            "against --cwd unless absolute, and checked before the Run is "
            "created. A Briefing names its files and never carries them, so a "
            "sandbox missing one produces a Lane that guesses"
        ),
    )
    dispatch.add_argument("--permission-mode", default="bypassPermissions")
    dispatch.add_argument("--profile")
    dispatch.add_argument(
        "--model",
        help=(
            "name the model yourself instead of letting a Role pick it, as one "
            "id or a comma-separated chain in failover order. Required for a "
            "direct Profile, which Guidance cannot score"
        ),
    )
    dispatch.add_argument(
        "--dry-run",
        action="store_true",
        help=(
            "resolve the Route and print what it would draw. Writes no Run and "
            "launches nothing"
        ),
    )
    dispatch.add_argument(
        "--max-context",
        type=int,
        help=(
            "the window this model holds, when you know it and the tool "
            "cannot read it"
        ),
    )
    dispatch.add_argument("--allow-shared-cwd", action="store_true")
    dispatch.add_argument(
        "--max-attempts",
        type=int,
        default=None,
        help=(
            "the most Attempts this Dispatch may make. Omit it and the cap "
            "covers the whole model chain, because no cap was intended. State "
            "one below the chain length and it is honoured: capping Attempts "
            "is a spend decision, and `lane` never overrides one. The Dispatch "
            "then reports `chain_unreachable`"
        ),
    )
    dispatch.add_argument(
        "--accept-timeout", type=float, default=900.0, help="seconds"
    )
    dispatch.add_argument(
        "--lane-timeout",
        type=float,
        default=None,
        help="seconds to allow one Attempt; omit to wait without a limit",
    )
    # Stash the subparser on the Namespace, so `_run` can raise a
    # dispatch-scoped error for a rule argparse cannot state on its own: a
    # Briefing is required, but only when the Dispatch is not a dry run.
    dispatch.set_defaults(_dispatch_parser=dispatch)

    status = sub.add_parser("status", help="report a Run in progress")
    status.add_argument("run_id")

    result = sub.add_parser("result", help="report a finished Run")
    result.add_argument("run_id")

    listing = sub.add_parser("list", help="list recent Runs")
    listing.add_argument("--cwd", type=Path)
    listing.add_argument("--limit", type=int, default=20)

    prune = sub.add_parser("prune", help="remove Runs; requires a rule")
    prune.add_argument("--older-than", help="for example 7d or 12h")
    prune.add_argument("--keep", type=int)
    prune.add_argument("--dry-run", action="store_true")

    sub.add_parser("roles", help="print the Role Map")
    sub.add_parser(
        "profiles",
        help="print the Profile registry, so a caller sees the Lanes that exist",
    )

    supervise = sub.add_parser(
        "supervise",
        help="run the walk for a detached Dispatch; started by lane itself",
    )
    supervise.add_argument("run_id")

    return parser


def _print(payload: object, *, fmt: str, stream: TextIO | None = None) -> None:
    out = stream if stream is not None else sys.stdout
    if fmt == "json":
        print(json.dumps(payload, indent=2, default=str), file=out)
        return
    print(_as_text(payload), file=out)


def _as_text(payload: object) -> str:
    if isinstance(payload, dict):
        return "\n".join(f"{key}: {value}" for key, value in payload.items())
    if isinstance(payload, list):
        return "\n".join(_as_text(item) for item in payload)
    return str(payload)


def main(argv: Sequence[str] | None = None, host: Host | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    active_host = host or RealHost()

    try:
        return _run(args, active_host, parser)
    except config.ConfigError as exc:
        print(f"lane: {exc}", file=sys.stderr)
        return EXIT_CONFIG
    except LaneError as exc:
        # Every fault this tool raises about its own work arrives here. A
        # traceback is not a report, and the spec promises a report.
        print(f"lane: {exc}", file=sys.stderr)
        return EXIT_FAILED


def _run(
    args: argparse.Namespace, host: Host, parser: argparse.ArgumentParser
) -> int:
    if args.command == "roles":
        roles = config.load_roles(args.roles)
        payload = {
            name: dataclasses.asdict(role) for name, role in sorted(roles.items())
        }
        _print(payload, fmt=args.format)
        return EXIT_OK

    if args.command == "profiles":
        profiles = config.load_profiles(args.profiles)
        payload = {
            name: {
                "kind": profile.kind,
                # A direct Profile is one credential, so its name is the
                # Allowance a Dispatch there draws on. A proxy Profile reaches
                # many, so Guidance names one per Route instead.
                "allowance": profile.name if profile.is_direct else None,
                "models": [
                    {
                        "id": model.id,
                        "context_tokens": model.context_tokens,
                        "cost_basis": model.cost_basis,
                        # Warning: this basis is the operator's declaration for
                        # this endpoint. Guidance can report a different basis
                        # for an Alias of the same name, and both are right:
                        # they describe two Routes to one model. Never treat the
                        # difference as an error. See ADR 0007.
                        "cost_basis_source": "operator",
                    }
                    for model in profile.models
                ],
                "selects_model": (
                    "caller" if profile.is_direct else "role or caller"
                ),
            }
            for name, profile in sorted(profiles.items())
        }
        _print(payload, fmt=args.format)
        return EXIT_OK

    if args.command == "dispatch":
        # A dry run answers which Route would serve. It never reads the
        # Briefing, so it needs no file for it. Every other Dispatch writes a
        # Run from the Briefing's text, so the argument is required there.
        # argparse cannot state a rule conditioned on another flag, so this
        # checks it by hand and raises the same kind of error argparse gives
        # for a missing required argument.
        if not args.dry_run and not args.brief:
            args._dispatch_parser.error(
                "the following arguments are required: --brief"
            )

        # Resolve the Role before anything else loads. A Role is declared,
        # never guessed, so a typo must fail here and cost nothing.
        role = config.resolve_role(config.load_roles(args.roles), args.role)

        from lane.dispatch import run_dispatch

        return run_dispatch(args, host, role)

    if args.command == "supervise":
        from lane.dispatch import supervise

        return supervise(args.run_id, host)

    if args.command in {"status", "result"}:
        from lane.report import report_run

        return report_run(args, host)

    if args.command == "list":
        from lane.report import list_runs

        return list_runs(args, host)

    if args.command == "prune":
        from lane.retention import prune_runs

        if args.older_than is None and args.keep is None:
            parser.error(
                "prune needs a rule: pass --older-than or --keep."
                " Nothing is pruned by default, because the Artifact is the"
                " evidence."
            )
        return prune_runs(args, host)

    parser.error(f"unknown command {args.command!r}")
    return EXIT_USAGE
