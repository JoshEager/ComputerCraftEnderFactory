from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.server import create_app

API_KEY = "test-key-0123456789abcdef"
#: Deliberately not a loopback address: the baked library has to carry what the server was
#: told, not what it happens to be listening on.
PUBLIC_URL = "http://factory.test:8080"
LUA_DIR = Path(__file__).resolve().parent.parent / "lua"
HEADERS = {"X-API-Key": API_KEY}


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    return Settings(
        api_key=API_KEY,
        database_path=tmp_path / "factory.sqlite3",
        lua_dir=LUA_DIR,
        public_url=PUBLIC_URL,
        reservation_ttl=0.25,
        item_bin_capacity=576,
        fluid_bin_capacity=1000,
    )


@pytest.fixture
def client(settings: Settings) -> TestClient:
    return TestClient(create_app(settings))
