"""The Flask admin UI: signing in with the API key and the views over GET /api/."""

from __future__ import annotations

import re
import socket
import threading
import time

import httpx
import pytest
import uvicorn

from app.config import Settings
from app.server import create_app
from app.ui.__main__ import start_api, wait_for_api
from app.ui.backend import Backend, BackendError, BackendUnreachable
from app.ui.web import contents_text, create_ui

from .conftest import API_KEY, HEADERS

IRON = "minecraft:iron_ingot"
STORED_TEXT = re.compile(r'class="n">(\d+)</span><span class="k">available')


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


@pytest.fixture
def api_url(settings: Settings):
    """The real FastAPI app on a loopback port, in a thread, for the UI to proxy to."""
    port = _free_port()
    server = uvicorn.Server(
        uvicorn.Config(create_app(settings), host="127.0.0.1", port=port, log_level="warning")
    )
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    url = f"http://127.0.0.1:{port}"
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        try:
            if httpx.get(url + "/health", timeout=0.5).status_code == 200:
                break
        except httpx.HTTPError:
            time.sleep(0.05)
    else:
        pytest.fail("the API server did not come up for the UI tests")
    yield url
    server.should_exit = True
    thread.join(timeout=5)


@pytest.fixture
def ui(api_url: str):
    return create_ui(api_url, secret_key="test-secret").test_client()


def seed(url: str) -> None:
    """One node, one stored stack of iron, settled, through the real API."""
    hello = {"node": "n1", "protocol": 1, "ports": [{"name": "t0", "kind": "item"}]}
    assert httpx.post(url + "/api/hello", json=hello, headers=HEADERS).status_code == 200
    store = {"node": "n1", "kind": "item", "item": IRON, "count": 10}
    grant = httpx.post(url + "/api/store", json=store, headers=HEADERS).json()["grant"]
    done = {
        "node": "n1",
        "transfer": grant["transfer"],
        "moved": 10,
        "blocked": False,
        "contents": [{"item": IRON, "amount": 10}],
    }
    response = httpx.post(url + "/api/done", json=done, headers=HEADERS)
    assert response.status_code == 200, response.text


def sign_in(client, key: str = API_KEY):
    response = client.post("/login", data={"api_key": key})
    assert response.status_code == 302, response.text
    assert response.headers["Location"].endswith("/")
    return response


# ------------------------------------------------------------------------ sign in


def test_pages_redirect_to_login_until_signed_in(ui) -> None:
    for path in ("/", "/bins", "/nodes", "/transfers", "/audits"):
        response = ui.get(path)
        assert response.status_code == 302, path
        assert response.headers["Location"].endswith("/login")
    assert "FACTORY_API_KEY" in ui.get("/login").text


def test_sign_in_refuses_a_wrong_key(ui) -> None:
    response = ui.post("/login", data={"api_key": "not-the-key-0123456789"})
    assert response.status_code == 401
    assert "refused that key" in response.text
    assert ui.get("/").status_code == 302


def test_sign_in_refuses_an_empty_key(ui) -> None:
    response = ui.post("/login", data={"api_key": "   "})
    assert response.status_code == 400
    assert "paste the server" in response.text


def test_sign_out_forgets_the_key(ui) -> None:
    sign_in(ui)
    assert ui.get("/").status_code == 200
    assert ui.post("/logout").status_code == 302
    assert ui.get("/").status_code == 302


def test_a_key_the_server_refuses_signs_the_session_out(ui) -> None:
    with ui.session_transaction() as session:
        session["api_key"] = "stale-key-0123456789abcdef"
    response = ui.get("/bins", follow_redirects=True)
    assert response.status_code == 200
    assert "refused the stored key" in response.text
    assert ui.get("/bins").status_code == 302


# -------------------------------------------------------------------------- pages


def test_stock_lookup_reads_the_ledger(ui, api_url: str) -> None:
    sign_in(ui)

    empty = ui.get("/?item=" + IRON)
    assert empty.status_code == 200
    assert STORED_TEXT.search(empty.text).group(1) == "0"

    seed(api_url)
    filled = ui.get("/?item=" + IRON)
    assert filled.status_code == 200
    assert STORED_TEXT.search(filled.text).group(1) == "10"

    # No query: the form, no reading.
    assert 'class="result"' not in ui.get("/").text


def test_stock_lookup_rejects_a_malformed_item_id(ui) -> None:
    sign_in(ui)
    response = ui.get("/?item=Iron_Ingot")
    assert response.status_code == 200
    assert "not an item id" in response.text


def test_bins_page_shows_the_bin_the_node_filled(ui, api_url: str) -> None:
    seed(api_url)
    sign_in(ui)
    page = ui.get("/bins").text
    assert "ch " in page
    assert '<span class="badge active">active</span>' in page
    assert IRON in page
    assert "× 10" in page


def test_bins_page_says_so_when_there_are_none(ui) -> None:
    sign_in(ui)
    assert "No bins yet" in ui.get("/bins").text


def test_nodes_page_shows_ports_and_activity(ui, api_url: str) -> None:
    seed(api_url)
    sign_in(ui)
    page = ui.get("/nodes").text
    assert '<td class="mono">n1</td>' in page
    assert '<span class="mono">t0</span>' in page
    assert "item" in page


def test_transfers_page_lists_the_settled_grant(ui, api_url: str) -> None:
    seed(api_url)
    sign_in(ui)
    page = ui.get("/transfers").text
    assert '<span class="badge done">done</span>' in page
    assert '<td class="num">10</td>' in page
    assert ui.get("/transfers?limit=25").status_code == 200
    assert ui.get("/transfers?limit=7").status_code == 200  # not offered: falls back, no 422


def test_audits_page_renders_with_and_without_rows(ui, api_url: str) -> None:
    sign_in(ui)
    assert "No audits yet" in ui.get("/audits").text

    seed(api_url)
    # Expire a reservation on purpose: the ledger then queues an audit.
    grant = httpx.post(
        f"{api_url}/api/store",
        json={"node": "n1", "kind": "item", "item": IRON, "count": 5},
        headers=HEADERS,
    ).json()["grant"]
    assert grant["transfer"]
    time.sleep(0.4)  # settings.reservation_ttl is 0.25 in the tests
    heartbeat = httpx.post(f"{api_url}/api/heartbeat", json={"node": "n1"}, headers=HEADERS)
    requested = heartbeat.json()["audits"]
    assert len(requested) == 1
    report = {"node": "n1", "kind": "item", "contents": [], **requested[0]}
    assert httpx.post(f"{api_url}/api/audit", json=report, headers=HEADERS).status_code == 200

    audits = ui.get("/audits").text
    assert "No audits yet" not in audits
    assert '<td class="num">1</td>' in audits
    assert "expected" in audits
    # expected/actual arrive as JSON text; the page shows them as item × amount.
    assert f"{IRON} × 10" in audits
    assert ">empty<" in audits  # the audit reported an empty bin


def test_contents_filter_reads_json_text_maps_and_none() -> None:
    assert contents_text(None) == "—"
    assert contents_text("{}") == "empty"
    assert contents_text({}) == "empty"
    assert contents_text('{"minecraft:iron_ingot": 64}') == f"{IRON} × 64"
    assert contents_text({"b:x": 3, "a:x": 2}) == "a:x × 2, b:x × 3"
    assert contents_text("not json") == "not json"


# ----------------------------------------------------------------- backend down


def test_unreachable_server_is_reported_not_swallowed() -> None:
    ui = create_ui(f"http://127.0.0.1:{_free_port()}", secret_key="test-secret").test_client()
    response = ui.post("/login", data={"api_key": API_KEY})
    assert response.status_code == 502
    assert "could not reach the factory server" in response.text

    with ui.session_transaction() as session:
        session["api_key"] = API_KEY
    page = ui.get("/bins")
    assert page.status_code == 502
    assert "could not reach the factory server" in page.text


def test_backend_client_reports_refused_keys_and_dead_hosts(api_url: str) -> None:
    backend = Backend(api_url)
    with pytest.raises(BackendUnreachable):
        Backend(f"http://127.0.0.1:{_free_port()}").get("/api/bins", API_KEY)
    assert backend.get("/api/nodes", API_KEY)["ok"] is True
    with pytest.raises(BackendError) as caught:
        backend.get("/api/nodes", "wrong-key-0123456789abcdef")
    assert caught.value.status == 401


# ---------------------------------------------------------------------- launcher


def test_launcher_brings_the_api_up_before_the_ui(settings: Settings) -> None:
    port = _free_port()
    server, thread = start_api(settings, "127.0.0.1", port)
    try:
        wait_for_api(f"http://127.0.0.1:{port}", thread)
        assert httpx.get(f"http://127.0.0.1:{port}/health", timeout=1).json()["ok"] is True
    finally:
        server.should_exit = True
        thread.join(timeout=5)
