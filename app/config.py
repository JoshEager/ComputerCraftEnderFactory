"""Runtime configuration.

Everything comes from the environment (and `.env`, if present). Two values are required:
FACTORY_API_KEY, without which the server refuses to start rather than run open, and
FACTORY_PUBLIC_URL, the address nodes dial, which the server bakes into the library it
serves (see app.server.with_server_defaults).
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
    #: The address a computer on the network uses to reach this server, e.g.
    #: "http://192.168.1.50:8000". No trailing slash. Baked into the copy of
    #: factory.lua the server hands out, so node programs never carry it.
    public_url: str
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
        if not self.public_url:
            raise ConfigError(
                "FACTORY_PUBLIC_URL must be set: the address nodes use to reach this server "
                "(see .env.example)"
            )
        if not self.public_url.startswith(("http://", "https://")):
            raise ConfigError(
                f"FACTORY_PUBLIC_URL must start with http:// or https://, got {self.public_url!r}"
            )
        if not 1 <= self.null_channel <= CHANNEL_COUNT:
            raise ConfigError(f"FACTORY_NULL_CHANNEL must be between 1 and {CHANNEL_COUNT}")
        if not self.null_password:
            raise ConfigError("FACTORY_NULL_PASSWORD must not be empty")
        if len(self.null_password) > MAX_PASSWORD_LENGTH:
            raise ConfigError(
                f"FACTORY_NULL_PASSWORD must be at most {MAX_PASSWORD_LENGTH} characters"
            )
        # Allocated passwords are random, so there is no prefix to keep the null address
        # out of; the allocator rejects any draw that equals this password instead.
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
        # Nodes are told this address, so a trailing slash is a typo, not a path.
        public_raw = (_env_str(env, "FACTORY_PUBLIC_URL", None) or "").rstrip("/")

        return cls(
            api_key=_env_str(env, "FACTORY_API_KEY", None) or "",
            database_path=Path(db_raw).expanduser(),
            lua_dir=Path(lua_raw).expanduser(),
            public_url=public_raw,
            null_channel=_env_int(env, "FACTORY_NULL_CHANNEL", 1),
            null_password=_env_str(env, "FACTORY_NULL_PASSWORD", "null") or "null",
            reservation_ttl=_env_float(env, "FACTORY_RESERVATION_TTL", 30.0),
            item_bin_capacity=_env_int(env, "FACTORY_ITEM_BIN_CAPACITY", 576),
            fluid_bin_capacity=_env_int(env, "FACTORY_FLUID_BIN_CAPACITY", 1000),
            audit_reclaim_after=_env_float(env, "FACTORY_AUDIT_RECLAIM_AFTER", 300.0),
        )
