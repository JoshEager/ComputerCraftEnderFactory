"""Runtime configuration.

Everything comes from the environment (and `.env`, if present). The only required
value is FACTORY_API_KEY; the server refuses to start without it rather than run open.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv

REPO_ROOT = Path(__file__).resolve().parent.parent

#: Bumped whenever the wire protocol changes. Nodes echo it back and are refused on a
#: mismatch, so an old factory.lua cannot quietly write wrong numbers into the ledger.
PROTOCOL_VERSION = 1

#: The mod caps a transmitter password at 16 characters (GUI and peripheral alike).
MAX_PASSWORD_LENGTH = 16

#: Channels are 1..10 in the peripheral's Lua API (0..9 in NBT).
CHANNEL_COUNT = 10


class ConfigError(RuntimeError):
    """Raised when the environment cannot produce a usable configuration."""


def _env_str(env: dict[str, str], name: str, default: str | None) -> str | None:
    value = env.get(name)
    if value is None or value.strip() == "":
        return default
    return value.strip()


def _env_int(env: dict[str, str], name: str, default: int) -> int:
    raw = _env_str(env, name, None)
    if raw is None:
        return default
    try:
        return int(raw)
    except ValueError as exc:
        raise ConfigError(f"{name} must be an integer, got {raw!r}") from exc


def _env_float(env: dict[str, str], name: str, default: float) -> float:
    raw = _env_str(env, name, None)
    if raw is None:
        return default
    try:
        return float(raw)
    except ValueError as exc:
        raise ConfigError(f"{name} must be a number, got {raw!r}") from exc


@dataclass(frozen=True)
class Settings:
    api_key: str
    database_path: Path
    lua_dir: Path
    null_channel: int = 1
    null_password: str = "null"
    reservation_ttl: float = 30.0
    item_bin_capacity: int = 576
    fluid_bin_capacity: int = 1000
    #: An audit handed to a node that never reports back is re-issued after this many
    #: seconds, so a crashed node cannot swallow the request forever.
    audit_reclaim_after: float = 300.0

    def __post_init__(self) -> None:
        if not self.api_key:
            raise ConfigError("FACTORY_API_KEY must be set (see .env.example)")
        if len(self.api_key) < 16:
            raise ConfigError("FACTORY_API_KEY must be at least 16 characters")
        if not 1 <= self.null_channel <= CHANNEL_COUNT:
            raise ConfigError(f"FACTORY_NULL_CHANNEL must be between 1 and {CHANNEL_COUNT}")
        if len(self.null_password) > MAX_PASSWORD_LENGTH:
            raise ConfigError(
                f"FACTORY_NULL_PASSWORD must be at most {MAX_PASSWORD_LENGTH} characters"
            )
        if self.null_password.startswith(("bi", "bf")):
            # The allocator names bins "bi00012" / "bf00003"; the null address must be
            # outside that space or a node idling would stroll into a real buffer.
            raise ConfigError('FACTORY_NULL_PASSWORD must not start with "bi" or "bf"')
        if self.reservation_ttl <= 0:
            raise ConfigError("FACTORY_RESERVATION_TTL must be positive")
        if self.item_bin_capacity <= 0 or self.fluid_bin_capacity <= 0:
            raise ConfigError("bin capacities must be positive")

    @classmethod
    def from_env(cls, env: dict[str, str] | None = None) -> Settings:
        """Build settings from the process environment, loading `.env` first if present."""
        if env is None:
            load_dotenv(override=False)
            env = dict(os.environ)

        db_raw = _env_str(env, "FACTORY_DB_PATH", None) or str(REPO_ROOT / "data" / "factory.sqlite3")
        lua_raw = _env_str(env, "FACTORY_LUA_DIR", None) or str(REPO_ROOT / "lua")

        return cls(
            api_key=_env_str(env, "FACTORY_API_KEY", None) or "",
            database_path=Path(db_raw).expanduser(),
            lua_dir=Path(lua_raw).expanduser(),
            null_channel=_env_int(env, "FACTORY_NULL_CHANNEL", 1),
            null_password=_env_str(env, "FACTORY_NULL_PASSWORD", "null") or "null",
            reservation_ttl=_env_float(env, "FACTORY_RESERVATION_TTL", 30.0),
            item_bin_capacity=_env_int(env, "FACTORY_ITEM_BIN_CAPACITY", 576),
            fluid_bin_capacity=_env_int(env, "FACTORY_FLUID_BIN_CAPACITY", 1000),
            audit_reclaim_after=_env_float(env, "FACTORY_AUDIT_RECLAIM_AFTER", 300.0),
        )
