import asyncio
import json
import time

from ufaflow.dashboard import DASHBOARD_HTML, build_status, handle_dashboard_request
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


async def make_request(method: str, path: str):
    config = {
        "frontends": [
            {"name": "public", "listen_port": 8080, "listen_host": "127.0.0.1"}
        ]
    }
    pool = BackendPool([Backend("127.0.0.1", 8001)])

    async def on_client(reader, writer):
        await handle_dashboard_request(reader, writer, config, [pool])

    server = await asyncio.start_server(on_client, host="127.0.0.1", port=0)
    port = server.sockets[0].getsockname()[1]

    reader, writer = await asyncio.open_connection("127.0.0.1", port)
    writer.write(f"{method} {path} HTTP/1.1\r\nHost: localhost\r\n\r\n".encode())
    await writer.drain()
    response = await reader.read()
    writer.close()
    await writer.wait_closed()
    server.close()
    await server.wait_closed()
    return response


def test_dashboard_get_status_and_html():
    html_response = asyncio.run(make_request("GET", "/"))
    assert b"200 OK" in html_response
    assert b"text/html" in html_response
    assert b"UfaFlow Dashboard" in html_response

    api_response = asyncio.run(make_request("GET", "/api/status"))
    assert b"200 OK" in api_response
    assert b"application/json" in api_response
    body = api_response.split(b"\r\n\r\n", 1)[1]
    payload = json.loads(body)
    assert payload["status"] == "ok"


def test_dashboard_rejects_post_and_missing_path():
    post_response = asyncio.run(make_request("POST", "/"))
    assert b"405 Method Not Allowed" in post_response

    missing_response = asyncio.run(make_request("GET", "/missing"))
    assert b"404 Not Found" in missing_response
