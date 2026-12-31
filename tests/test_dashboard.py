import asyncio
import json
import re
import time

import pytest

from ufaflow.dashboard import (
    DASHBOARD_HTML,
    build_status,
    dashboard_credentials,
    handle_dashboard_request,
)
from ufaflow.server import Backend, BackendPool


def test_build_status_reports_frontend_and_backend_state():
    config = {
        "frontends": [
            {
                "name": "public",
                "listen_host": "127.0.0.1",
                "listen_port": 8080,
            }
        ]
    }
    up = Backend("127.0.0.1", 8001, name="up-backend")
    down = Backend("127.0.0.1", 8002, name="down-backend", up=False)
    pool = BackendPool([up, down], algorithm="round_robin")

    report = build_status(config, [pool])

    assert report["status"] == "degraded"
    assert report["frontends"][0]["status"] == "degraded"
    assert report["frontends"][0]["backends"][0]["status"] == "up"
    assert report["frontends"][0]["backends"][1]["status"] == "down"


def test_dashboard_html_is_available():
    assert "UfaFlow Dashboard" in DASHBOARD_HTML
    assert "/api/status" in DASHBOARD_HTML


def test_dashboard_credentials_are_required_and_session_secret_is_strong(
    monkeypatch,
):
    for key in (
        "UFAFLOW_DASHBOARD_USERNAME",
        "UFAFLOW_DASHBOARD_PASSWORD",
        "UFAFLOW_DASHBOARD_SESSION_SECRET",
    ):
        monkeypatch.delenv(key, raising=False)

    with pytest.raises(ValueError, match="UFAFLOW_DASHBOARD_USERNAME"):
        dashboard_credentials()

    monkeypatch.setenv("UFAFLOW_DASHBOARD_USERNAME", "admin")
    monkeypatch.setenv("UFAFLOW_DASHBOARD_PASSWORD", "strong-password")
    monkeypatch.setenv("UFAFLOW_DASHBOARD_SESSION_SECRET", "short")
    with pytest.raises(ValueError, match="at least 32 bytes"):
        dashboard_credentials()


def test_build_status_handles_all_up_backends():
    config = {
        "frontends": [
            {
                "name": "public",
                "listen_port": 8080,
                "listen_host": "127.0.0.1",
                "backends": [{"host": "127.0.0.1", "port": 8001}],
            }
        ]
    }
    pool = BackendPool([Backend("127.0.0.1", 8001)], algorithm="least_conn")

    report = build_status(config, [pool])

    assert report["status"] == "ok"
    assert report["frontends"][0]["status"] == "ok"
    assert report["frontends"][0]["algorithm"] == "least_conn"


def test_build_status_aggregates_shared_worker_metrics():
    config = {
        "frontends": [
            {
                "name": "public",
                "listen_port": 8080,
                "listen_host": "127.0.0.1",
                "backends": [{"host": "127.0.0.1", "port": 8001}],
            }
        ]
    }
    now = time.time()
    shared_metrics = {
        "101:0:0": {
            "worker_id": 101,
            "frontend_index": 0,
            "backend_index": 0,
            "up": True,
            "current_conns": 2,
            "last_checked": now,
            "heartbeat": now,
        },
        "202:0:0": {
            "worker_id": 202,
            "frontend_index": 0,
            "backend_index": 0,
            "up": True,
            "current_conns": 3,
            "last_checked": now,
            "heartbeat": now,
        },
    }

    report = build_status(config, shared_metrics=shared_metrics)

    assert report["workers"] == 2
    assert report["status"] == "ok"
    assert report["frontends"][0]["backends"][0]["current_conns"] == 5


async def make_request(
    method: str,
    path: str,
    headers: dict = None,
    body: bytes = b"",
    state: dict = None,
):
    state = state if state is not None else {"sessions": {}}
    if "config" not in state:
        state["config"] = {
            "frontends": [
                {
                    "name": "public",
                    "listen_port": 8080,
                    "listen_host": "127.0.0.1",
                    "backends": [{"host": "127.0.0.1", "port": 8001}],
                }
            ]
        }
        state["pools"] = [BackendPool([Backend("127.0.0.1", 8001)])]

    async def on_client(reader, writer):
        await handle_dashboard_request(
            reader,
            writer,
            state["config"],
            state["pools"],
            sessions=state["sessions"],
            credentials=("admin", "test-password", b"s" * 32),
        )

    server = await asyncio.start_server(on_client, host="127.0.0.1", port=0)
    port = server.sockets[0].getsockname()[1]

    reader, writer = await asyncio.open_connection("127.0.0.1", port)
    request_headers = {"Host": "localhost", **(headers or {})}
    if body:
        request_headers["Content-Length"] = str(len(body))
    encoded_headers = "".join(
        f"{name}: {value}\r\n" for name, value in request_headers.items()
    )
    writer.write(f"{method} {path} HTTP/1.1\r\n{encoded_headers}\r\n".encode() + body)
    await writer.drain()
    response = await reader.read()
    writer.close()
    await writer.wait_closed()
    server.close()
    await server.wait_closed()
    return response


def test_dashboard_get_status_and_html():
    state = {"sessions": {}}
    login_response = asyncio.run(
        make_request(
            "POST",
            "/login",
            {"Content-Type": "application/x-www-form-urlencoded"},
            b"username=admin&password=test-password",
            state,
        )
    )
    assert b"303 See Other" in login_response
    cookie = re.search(rb"Set-Cookie: ufaflow_session=([^;\r\n]+)", login_response)[
        1
    ].decode()

    html_response = asyncio.run(
        make_request("GET", "/", {"Cookie": f"ufaflow_session={cookie}"}, state=state)
    )
    assert b"200 OK" in html_response
    assert b"UfaFlow Dashboard" in html_response
    csrf_token = re.search(
        rb'<input type="hidden" name="csrf_token" value="([^"]+)"',
        html_response,
    )[1].decode()

    api_response = asyncio.run(
        make_request(
            "GET",
            "/api/status",
            {"Cookie": f"ufaflow_session={cookie}"},
            state=state,
        )
    )
    assert b"200 OK" in api_response
    assert b"application/json" in api_response
    payload = json.loads(api_response.split(b"\r\n\r\n", 1)[1])
    assert payload["status"] == "ok"

    forbidden = asyncio.run(
        make_request(
            "POST",
            "/api/backends/0/0",
            {"Cookie": f"ufaflow_session={cookie}"},
            b'{"enabled":false}',
            state,
        )
    )
    assert b"403 Forbidden" in forbidden

    update = asyncio.run(
        make_request(
            "POST",
            "/api/backends/0/0",
            {
                "Cookie": f"ufaflow_session={cookie}",
                "X-CSRF-Token": csrf_token,
                "Content-Type": "application/json",
            },
            b'{"enabled":false}',
            state,
        )
    )
    assert b"200 OK" in update

    updated_status = asyncio.run(
        make_request(
            "GET",
            "/api/status",
            {"Cookie": f"ufaflow_session={cookie}"},
            state=state,
        )
    )
    status = json.loads(updated_status.split(b"\r\n\r\n", 1)[1])
    assert status["status"] == "degraded"
    assert status["frontends"][0]["backends"][0]["enabled"] is False
    assert status["frontends"][0]["backends"][0]["status"] == "disabled"
    assert state["pools"][0].choose() is None

    logout_response = asyncio.run(
        make_request(
            "POST",
            "/logout",
            {
                "Cookie": f"ufaflow_session={cookie}",
                "Content-Type": "application/x-www-form-urlencoded",
            },
            f"csrf_token={csrf_token}".encode(),
            state,
        )
    )
    assert b"303 See Other" in logout_response
    after_logout = asyncio.run(
        make_request(
            "GET",
            "/api/status",
            {"Cookie": f"ufaflow_session={cookie}"},
            state=state,
        )
    )
    assert b"401 Unauthorized" in after_logout


def test_dashboard_requires_login_for_api_and_unknown_paths():
    post_response = asyncio.run(make_request("POST", "/"))
    assert b"401 Unauthorized" in post_response

    missing_response = asyncio.run(make_request("GET", "/missing"))
    assert b"401 Unauthorized" in missing_response


def test_dashboard_rejects_bad_login_cross_origin_and_expired_sessions():
    bad_login = asyncio.run(
        make_request(
            "POST",
            "/login",
            {"Content-Type": "application/x-www-form-urlencoded"},
            b"username=admin&password=wrong",
        )
    )
    assert b"401 Unauthorized" in bad_login

    cross_origin = asyncio.run(
        make_request(
            "POST",
            "/login",
            {
                "Content-Type": "application/x-www-form-urlencoded",
                "Origin": "https://attacker.example",
            },
            b"username=admin&password=test-password",
        )
    )
    assert b"403 Forbidden" in cross_origin

    state = {"sessions": {}}
    login = asyncio.run(
        make_request(
            "POST",
            "/login",
            {"Content-Type": "application/x-www-form-urlencoded"},
            b"username=admin&password=test-password",
            state,
        )
    )
    cookie = re.search(rb"Set-Cookie: ufaflow_session=([^;\r\n]+)", login)[1].decode()
    session_id = cookie.split(".", 1)[0]
    state["sessions"][session_id]["expires"] = 0

    expired = asyncio.run(
        make_request(
            "GET",
            "/api/status",
            {"Cookie": f"ufaflow_session={cookie}"},
            state=state,
        )
    )
    assert b"401 Unauthorized" in expired
