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
class Role:
    name: str
    axis: str
    needs_width: bool = False
    min_context: int | None = None
    single_pass: bool = False
    prefer: str | None = None
    # The Cost Bases this Role may spend on. Selection drops any other Route.
    cost_bases: tuple[str, ...] = DEFAULT_COST_BASES

    def overridden(
        self,
        *,
        axis: str | None = None,
        needs_width: bool | None = None,
        min_context: int | None = None,
        prefer: str | None = None,
        cost_bases: tuple[str, ...] | None = None,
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
        )
    return roles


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
