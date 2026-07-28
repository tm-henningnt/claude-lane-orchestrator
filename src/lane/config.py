"""The Role Map and the Profile registry.

A Role states an axis, a width need and whether compaction may be disabled.
It states no model, no Alias, no provider and no isolation policy. ADR 0001
forbids the first three; the boundary in the spec forbids the fourth.
"""

from __future__ import annotations

import os
import tomllib
from lane.errors import LaneError
from dataclasses import dataclass, replace
from pathlib import Path

# The harness budgets this many tokens unless a width lever moves it.
# It is a measured harness behaviour, not a model fact. See ADR 0005.
NARROW_BUDGET = 200_000

VALID_AXES = ("coding", "reasoning", "agentic", "speed")
VALID_TIERS = ("free", "flat_rate")

# Every Cost Basis Guidance reports. This is the money axis. An Entitlement is
# not a Cost Basis: Guidance uses `entitlement` for how an allowance is held.
VALID_COST_BASES = ("free", "flat_rate", "metered", "passthrough", "unknown")

# What a Role accepts when it declares nothing: the capacity that costs nothing
# at the margin. `free` and `flat_rate` are already paid for, and draining them
# is the operator's goal. See ADR 0006.
#
# Warning: `metered` and `passthrough` are excluded on purpose, and passthrough
# most of all. Measured 2026-07-27: `passthrough` is the direct-bill tier, and
# one trivial Dispatch to it cost 2.93 USD. A Role reaches real money only by
# naming the basis, so the spend is always a stated choice.
#
# `unknown` is excluded for a different reason: a cost nobody knows cannot be
# reviewed against a budget at all.
DEFAULT_COST_BASES = ("free", "flat_rate")


class ConfigError(LaneError):
    """Configuration is missing or malformed."""


class UnknownRole(ConfigError):
    """The Role is not in the Role Map."""


@dataclass(frozen=True)
class AllowanceCap:
    """What one Role may draw on one Allowance.

    Warning: an Attempt count covers this tool's own Dispatches only. A
    Subagent, a plain `claude` session and any other client draw on the same
    credential and are invisible. So a cap is a cap on `lane`, never the
    provider's ceiling. See ADR 0008.
    """

    allowance: str
    # The most concurrent Lanes this Role may hold on the Allowance.
    max_concurrency: int | None = None
    # The most Attempts this Role may make inside `window`.
    max_attempts: int | None = None
    # The window `max_attempts` counts over, as a duration such as `24h`.
    window: str | None = None
    window_seconds: float | None = None


@dataclass(frozen=True)
class Role:
    name: str
    axis: str
    needs_width: bool = False
    min_context: int | None = None
    single_pass: bool = False
    prefer: str | None = None
    # The Cost Bases this Role may spend on. Selection drops any other Route.
    cost_bases: tuple[str, ...] = DEFAULT_COST_BASES
    # Allowances this Role never draws on. Selection drops every Route on one.
    # Cost Basis alone cannot express this: a fair-use host and a subscription
    # seat can both read `flat_rate`, so a Role that accepts the basis accepts
    # the host. See ADR 0008.
    exclude_allowances: tuple[str, ...] = ()
    # Per-Allowance caps, in the operator's own order.
    allowance_caps: tuple[AllowanceCap, ...] = ()
    # Fair-use Allowances this Role may reach. Empty by default: Guidance marks
    # such an Allowance `fair_use`, and a fair-use clause states no number, so
    # Selection never fails over into one. Name it to use it, the way `metered`
    # and `passthrough` must each be named. See ADR 0008.
    fair_use_allowances: tuple[str, ...] = ()
    # Capabilities every Route must state. Guidance reports them per row.
    requires_capabilities: tuple[str, ...] = ()

    def cap_for(self, allowance: str) -> AllowanceCap | None:
        """The cap this Role declares for one Allowance, if any."""
        for cap in self.allowance_caps:
            if cap.allowance == allowance:
                return cap
        return None

    def overridden(
        self,
        *,
        axis: str | None = None,
        needs_width: bool | None = None,
        min_context: int | None = None,
        prefer: str | None = None,
        cost_bases: tuple[str, ...] | None = None,
        exclude_allowances: tuple[str, ...] | None = None,
        allowance_caps: tuple[AllowanceCap, ...] | None = None,
        requires_capabilities: tuple[str, ...] | None = None,
        fair_use_allowances: tuple[str, ...] | None = None,
    ) -> Role:
        """Apply per-Dispatch overrides. The Role Map is only a default."""
        return replace(
            self,
            axis=axis if axis is not None else self.axis,
            needs_width=(
                needs_width if needs_width is not None else self.needs_width
            ),
            min_context=(
                min_context if min_context is not None else self.min_context
            ),
            prefer=prefer if prefer is not None else self.prefer,
            cost_bases=(
                cost_bases if cost_bases is not None else self.cost_bases
            ),
            exclude_allowances=(
                exclude_allowances
                if exclude_allowances is not None
                else self.exclude_allowances
            ),
            allowance_caps=(
                allowance_caps
                if allowance_caps is not None
                else self.allowance_caps
            ),
            requires_capabilities=(
                requires_capabilities
                if requires_capabilities is not None
                else self.requires_capabilities
            ),
            fair_use_allowances=(
                fair_use_allowances
                if fair_use_allowances is not None
                else self.fair_use_allowances
            ),
        )


# How a Profile resolves a model. A proxy Profile asks Guidance. A direct
# Profile talks to one provider, so Guidance has never heard of its models and
# the operator declares them here. See ADR 0007.
PROFILE_KINDS = ("proxy", "direct")


@dataclass(frozen=True)
class DeclaredModel:
    """A model an operator declared on a direct Profile.

    Guidance cannot score a model it does not serve, so the operator states
    what this tool would otherwise read: the window and the Cost Basis.
    """

    id: str
    context_tokens: int | None = None
    cost_basis: str = "unknown"


@dataclass(frozen=True)
class Profile:
    name: str
    path: Path
    kind: str = "proxy"
    # Declared models, in the operator's own order. Empty for a proxy Profile.
    models: tuple[DeclaredModel, ...] = ()

    @property
    def is_direct(self) -> bool:
        return self.kind == "direct"

    def model(self, model_id: str) -> DeclaredModel | None:
        """Find a declared model by id."""
        for entry in self.models:
            if entry.id == model_id:
                return entry
        return None


def config_home() -> Path:
    """Where the two configuration files live."""
    override = os.environ.get("CLAUDE_LANES_CONFIG_HOME")
    if override:
        return Path(override).expanduser()
    base = os.environ.get("XDG_CONFIG_HOME")
    root = Path(base).expanduser() if base else Path.home() / ".config"
    return root / "claude-lanes"


def state_home() -> Path:
    """Where Run directories live. Never inside a repository."""
    override = os.environ.get("CLAUDE_LANES_STATE_HOME")
    if override:
        return Path(override).expanduser()
    base = os.environ.get("XDG_STATE_HOME")
    root = Path(base).expanduser() if base else Path.home() / ".local" / "state"
    return root / "claude-lanes"


def _load_toml(path: Path) -> dict[str, object]:
    if not path.exists():
        raise ConfigError(f"no such configuration file: {path}")
    try:
        with path.open("rb") as handle:
            return tomllib.load(handle)
    except tomllib.TOMLDecodeError as exc:
        raise ConfigError(f"{path} is not valid TOML: {exc}") from exc


def load_roles(path: Path | None = None) -> dict[str, Role]:
    """Read the Role Map. Roles are data, never hard-coded here."""
    target = path or config_home() / "roles.toml"
    document = _load_toml(target)
    table = document.get("roles")
    if not isinstance(table, dict) or not table:
        raise ConfigError(f"{target} defines no [roles] table")

    roles: dict[str, Role] = {}
    for name, body in table.items():
        if not isinstance(body, dict):
            raise ConfigError(f"role {name!r} in {target} is not a table")
        axis = body.get("axis")
        if not isinstance(axis, str) or axis not in VALID_AXES:
            raise ConfigError(
                f"role {name!r} needs an axis, one of {', '.join(VALID_AXES)}"
            )
        prefer = body.get("prefer")
        if prefer is not None and prefer not in VALID_TIERS:
            raise ConfigError(
                f"role {name!r} has prefer={prefer!r};"
                f" use one of {', '.join(VALID_TIERS)}"
            )
        min_context = body.get("min_context")
        if min_context is not None and not isinstance(min_context, int):
            raise ConfigError(f"role {name!r} has a non-integer min_context")
        cost_bases = _read_cost_bases(name, body, target)
        roles[name] = Role(
            name=name,
            axis=axis,
            needs_width=bool(body.get("needs_width", False)),
            min_context=min_context,
            single_pass=bool(body.get("single_pass", False)),
            prefer=prefer,
            cost_bases=cost_bases,
            exclude_allowances=_read_string_list(
                name, body, target, "exclude_allowances"
            ),
            allowance_caps=_read_allowance_caps(name, body, target),
            requires_capabilities=_read_string_list(
                name, body, target, "requires_capabilities"
            ),
            fair_use_allowances=_read_string_list(
                name, body, target, "fair_use_allowances"
            ),
        )
    return roles


def _read_string_list(
    name: str, body: dict[str, object], target: Path, key: str
) -> tuple[str, ...]:
    """Read a Role's list of plain strings. An absent key reads as empty."""
    raw = body.get(key)
    if raw is None:
        return ()
    if not isinstance(raw, list) or not all(isinstance(v, str) for v in raw):
        raise ConfigError(
            f"role {name!r} in {target} needs {key} as a list of strings"
        )
    return tuple(str(value) for value in raw)


def _read_allowance_caps(
    name: str, body: dict[str, object], target: Path
) -> tuple[AllowanceCap, ...]:
    """Read a Role's per-Allowance caps.

    Each cap is one nested table keyed by the Allowance:

        [roles.bulk.allowance_caps.provider-x]
        max_concurrency = 2
        max_attempts = 40
        window = "24h"

    `max_attempts` needs `window`. A count with no window would grow without
    bound and refuse every later Dispatch, which reads as a broken tool rather
    than a reached cap.
    """
    # Imported here, not at module top. `retention` reaches this module through
    # `runs`, so a top-level import would close a cycle at load time. One
    # duration parser exists; this is it.
    from lane.retention import parse_duration

    raw = body.get("allowance_caps")
    if raw is None:
        return ()
    if not isinstance(raw, dict):
        raise ConfigError(
            f"role {name!r} in {target} needs allowance_caps as a table keyed"
            " by the Allowance"
        )
    caps: list[AllowanceCap] = []
    for allowance, entry in raw.items():
        if not isinstance(entry, dict):
            raise ConfigError(
                f"role {name!r} allowance_caps.{allowance} is not a table"
            )
        concurrency = entry.get("max_concurrency")
        attempts = entry.get("max_attempts")
        window = entry.get("window")
        for label, value in (
            ("max_concurrency", concurrency),
            ("max_attempts", attempts),
        ):
            if value is not None and (not isinstance(value, int) or value < 1):
                raise ConfigError(
                    f"role {name!r} allowance_caps.{allowance} has"
                    f" {label}={value!r}; use a positive integer"
                )
        if attempts is not None and not isinstance(window, str):
            raise ConfigError(
                f"role {name!r} allowance_caps.{allowance} sets max_attempts"
                " and no window. State a window such as \"24h\": a count with"
                " no window never clears."
            )
        window_seconds = parse_duration(window) if isinstance(window, str) else None
        caps.append(
            AllowanceCap(
                allowance=str(allowance),
                max_concurrency=concurrency,
                max_attempts=attempts,
                window=window if isinstance(window, str) else None,
                window_seconds=window_seconds,
            )
        )
    return tuple(caps)


def _read_cost_bases(
    name: str, body: dict[str, object], target: Path
) -> tuple[str, ...]:
    """Read a Role's accepted Cost Bases, or fall back to the default set."""
    raw = body.get("cost_bases")
    if raw is None:
        return DEFAULT_COST_BASES
    if not isinstance(raw, list) or not raw:
        raise ConfigError(
            f"role {name!r} in {target} needs cost_bases as a non-empty list"
        )
    for value in raw:
        if value not in VALID_COST_BASES:
            raise ConfigError(
                f"role {name!r} has cost_bases entry {value!r};"
                f" use values from {', '.join(VALID_COST_BASES)}"
            )
    return tuple(str(value) for value in raw)


def resolve_role(roles: dict[str, Role], name: str) -> Role:
    """Look up a Role. A Role is declared, never guessed."""
    try:
        return roles[name]
    except KeyError:
        known = ", ".join(sorted(roles)) or "none defined"
        raise UnknownRole(
            f"unknown role {name!r}. Known roles: {known}"
        ) from None


def load_profiles(path: Path | None = None) -> dict[str, Profile]:
    """Read the Profile registry.

    A Profile must already be authenticated. `lane` never creates one,
    because authentication is not portable. See ADR 0003.
    """
    target = path or config_home() / "profiles.toml"
    document = _load_toml(target)
    table = document.get("profiles")
    if not isinstance(table, dict) or not table:
        raise ConfigError(f"{target} defines no [profiles] table")

    profiles: dict[str, Profile] = {}
    for name, body in table.items():
        if not isinstance(body, dict) or not isinstance(body.get("path"), str):
            raise ConfigError(f"profile {name!r} in {target} needs a path")
        raw = body["path"]
        assert isinstance(raw, str)
        kind = body.get("kind", "proxy")
        if kind not in PROFILE_KINDS:
            raise ConfigError(
                f"profile {name!r} has kind={kind!r};"
                f" use one of {', '.join(PROFILE_KINDS)}"
            )
        models = _read_models(name, body, target)
        if kind == "direct" and not models:
            raise ConfigError(
                f"profile {name!r} is direct, so it must declare at least one"
                " model. Guidance cannot score a model the proxy does not"
                " serve. See ADR 0007."
            )
        if kind == "proxy" and models:
            raise ConfigError(
                f"profile {name!r} is a proxy Profile, so it must declare no"
                " model. Guidance answers that question live."
            )
        profiles[name] = Profile(
            name=name,
            path=Path(raw).expanduser(),
            kind=str(kind),
            models=models,
        )
    return profiles


def _read_models(
    name: str, body: dict[str, object], target: Path
) -> tuple[DeclaredModel, ...]:
    """Read a direct Profile's declared models, in the operator's order."""
    raw = body.get("models")
    if raw is None:
        return ()
    if not isinstance(raw, list):
        raise ConfigError(f"profile {name!r} in {target} needs models as a list")
    models: list[DeclaredModel] = []
    for entry in raw:
        if not isinstance(entry, dict) or not isinstance(entry.get("id"), str):
            raise ConfigError(
                f"profile {name!r} has a model without an id string"
            )
        window = entry.get("context_tokens")
        if window is not None and not isinstance(window, int):
            raise ConfigError(
                f"profile {name!r} model {entry['id']!r} has a non-integer"
                " context_tokens"
            )
        basis = entry.get("cost_basis", "unknown")
        if basis not in VALID_COST_BASES:
            raise ConfigError(
                f"profile {name!r} model {entry['id']!r} has"
                f" cost_basis={basis!r}; use one of"
                f" {', '.join(VALID_COST_BASES)}"
            )
        models.append(
            DeclaredModel(
                id=str(entry["id"]),
                context_tokens=window,
                cost_basis=str(basis),
            )
        )
    return tuple(models)


def resolve_profile(
    profiles: dict[str, Profile], name: str | None
) -> Profile:
    """Pick a Profile. With one registered, naming it is optional."""
    if name is not None:
        try:
            return profiles[name]
        except KeyError:
            known = ", ".join(sorted(profiles))
            raise ConfigError(
                f"unknown profile {name!r}. Known profiles: {known}"
            ) from None
    if len(profiles) == 1:
        return next(iter(profiles.values()))
    raise ConfigError(
        f"{len(profiles)} profiles are registered, so --profile is required"
    )
