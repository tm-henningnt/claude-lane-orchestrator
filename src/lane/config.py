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

    def overridden(
        self,
        *,
        axis: str | None = None,
        needs_width: bool | None = None,
        min_context: int | None = None,
        prefer: str | None = None,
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
        )


@dataclass(frozen=True)
class Profile:
    name: str
    path: Path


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
        roles[name] = Role(
            name=name,
            axis=axis,
            needs_width=bool(body.get("needs_width", False)),
            min_context=min_context,
            single_pass=bool(body.get("single_pass", False)),
            prefer=prefer,
        )
    return roles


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
        profiles[name] = Profile(name=name, path=Path(raw).expanduser())
    return profiles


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
