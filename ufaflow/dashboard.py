import asyncio
import base64
import hashlib
import hmac
import json
import logging
import os
import re
import secrets
import time
from http.cookies import CookieError, SimpleCookie
from typing import Sequence
from urllib.parse import parse_qs, urlsplit

DASHBOARD_HTML = """<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>UfaFlow Dashboard</title>
  <style>
    body {
      font-family: system-ui, sans-serif;
      margin: 2rem;
      color: #172033;
      background: #f6f8fb;
    }
    h1 { margin-bottom: 1.5rem; }
    #status {
      background: white;
      border-radius: 12px;
      padding: 1rem;
      box-shadow: 0 2px 12px #ccd3df;
    }
    table { border-collapse: collapse; width: 100%; margin: 1rem 0; }
    th, td { text-align: left; padding: .65rem; border-bottom: 1px solid #dde3ec; }
    .up { color: #087a46; font-weight: 700; }
    .down { color: #b42318; font-weight: 700; }
    .draining { color: #9a6700; font-weight: 700; }
    .disabled { color: #59636e; font-weight: 700; }
  </style>
</head>
<body>
  <h1>UfaFlow Dashboard</h1>
  <form method="post" action="/logout">
    <input type="hidden" name="csrf_token" value="__CSRF_TOKEN__">
    <button type="submit">Log out</button>
  </form>
  <div id="status">Loading...</div>
  <script>
    const csrfToken = "__CSRF_TOKEN__";
    async function refresh() {
      const response = await fetch('/api/status', {cache: 'no-store'});
      if (response.status === 401) {
        window.location.assign('/login');
        return;
      }
      if (!response.ok) throw new Error(`Status request failed: ${response.status}`);
      const report = await response.json();
      let html = `<p>Overall: <strong>${report.status}</strong></p>`;
      if (report.workers !== undefined) {
        html += `<p>Active workers: <strong>${report.workers}</strong></p>`;
      }
      for (const [frontendIndex, frontend] of report.frontends.entries()) {
        html += `<h2>${escapeHtml(frontend.name)}</h2>`;
        html += `<p>${escapeHtml(frontend.listen_host)}:${frontend.listen_port}`;
        html += ` · ${escapeHtml(frontend.algorithm)}</p>`;
        html += '<table><thead><tr><th>Backend</th><th>Address</th>';
        html += '<th>Weight</th><th>Status</th><th>Connections</th><th>Action</th>';
        html += '</tr></thead><tbody>';
        for (const [backendIndex, backend] of frontend.backends.entries()) {
          const statusClass = backend.status;
          const statusText = backend.status.toUpperCase();
          html += `<tr><td>${escapeHtml(backend.name)}</td>`;
          html += `<td>${escapeHtml(backend.host)}:${backend.port}</td>`;
          html += `<td>${escapeHtml(backend.weight)}</td>`;
          html += `<td class="${statusClass}">${statusText}</td>`;
          html += `<td>${backend.current_conns}</td>`;
          html += `<td><button data-frontend="${frontendIndex}" `;
          html += `data-backend="${backendIndex}" data-enabled="${!backend.enabled}">`;
          html += backend.enabled ? 'Disable' : 'Enable';
          html += '</button></td></tr>';
        }
        html += '</tbody></table>';
      }
      document.getElementById('status').innerHTML = html;
    }
    function escapeHtml(value) {
      return String(value).replace(/[&<>"']/g, char => ({
        '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'
      })[char]);
    }
    document.addEventListener('click', async event => {
      const button = event.target.closest('button[data-frontend]');
      if (!button) return;
      button.disabled = true;
      try {
        const response = await fetch(
          `/api/backends/${button.dataset.frontend}/${button.dataset.backend}`,
          {
            method: 'POST',
            headers: {
              'Content-Type': 'application/json',
              'X-CSRF-Token': csrfToken
            },
            body: JSON.stringify({enabled: button.dataset.enabled === 'true'})
          }
        );
        if (!response.ok) throw new Error(`Request failed: ${response.status}`);
        await refresh();
      } finally {
        button.disabled = false;
      }
    });
    refresh();
    setInterval(refresh, 2000);
  </script>
</body>
</html>
"""

LOGIN_HTML = """<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
<title>UfaFlow Dashboard Login</title></head>
<body>
  <h1>UfaFlow Dashboard</h1>
  <form method="post" action="/login">
    <label>Username <input name="username" autocomplete="username" required></label>
    <label>Password <input type="password" name="password"
      autocomplete="current-password" required></label>
    <button type="submit">Log in</button>
  </form>
</body>
</html>
"""


def build_status(
    config: dict,
    pools: Sequence = None,
    shared_metrics=None,
    shared_admin_state=None,
) -> dict:
    """Build a live snapshot from configured frontends and runtime backend pools."""
    report = {"status": "ok", "frontends": []}

    if shared_metrics is not None:
        now = time.time()
        active_workers = set()
        active_metrics = {}
        for key, snapshot in list(shared_metrics.items()):
            heartbeat = snapshot.get("heartbeat", 0)
            if now - heartbeat <= 15:
                active_metrics.setdefault(key, snapshot)
                active_workers.add(snapshot.get("worker_id"))

        report["workers"] = len(active_workers)
        for index, frontend in enumerate(config["frontends"]):
            backend_reports = []
            degraded = False
            algorithm = frontend.get("algorithm", "round_robin")
            for backend_index, backend in enumerate(frontend.get("backends", [])):
                entries = [
                    snapshot
                    for key, snapshot in active_metrics.items()
                    if snapshot.get("frontend_index") == index
                    and snapshot.get("backend_index") == backend_index
                ]
                host = backend["host"]
                port = backend["port"]
                name = backend.get("name") or f"{host}:{port}"
                admin_key = f"{index}:{backend_index}"
                enabled = (
                    shared_admin_state.get(admin_key, True)
                    if shared_admin_state is not None
                    else True
                )
                up = bool(entries) and all(entry.get("up", False) for entry in entries)
                if enabled and not up:
                    degraded = True
                backend_reports.append(
                    {
                        "frontend_index": index,
                        "backend_index": backend_index,
                        "name": name,
                        "host": host,
                        "port": port,
                        "weight": max(1, backend.get("weight", 1)),
                        "enabled": enabled,
                        "up": up,
                        "status": (
                            "draining"
                            if not enabled
                            and any(entry.get("current_conns", 0) for entry in entries)
                            else "disabled" if not enabled else "up" if up else "down"
                        ),
                        "current_conns": sum(
                            entry.get("current_conns", 0) for entry in entries
                        ),
                        "last_checked": max(
                            (entry.get("last_checked", 0) for entry in entries),
                            default=0,
                        ),
                    }
                )
            if not any(
                backend["enabled"] and backend["up"] for backend in backend_reports
            ):
                degraded = True
            report["frontends"].append(
                {
                    "name": frontend.get("name") or f"frontend-{index}",
                    "listen_host": frontend.get("listen_host", "0.0.0.0"),
                    "listen_port": frontend["listen_port"],
                    "algorithm": algorithm,
                    "status": "degraded" if degraded else "ok",
                    "backends": backend_reports,
                }
            )

        if any(frontend["status"] == "degraded" for frontend in report["frontends"]):
            report["status"] = "degraded"
        return report

    for index, (frontend, pool) in enumerate(
        zip(config["frontends"], pools, strict=True)
    ):
        frontend_name = frontend.get("name") or f"frontend-{index}"
        backends = []
        degraded = False

        for backend in pool.backends:
            if backend.enabled and not backend.up:
                degraded = True
            backends.append(
                {
                    "name": backend.name,
                    "frontend_index": index,
                    "backend_index": len(backends),
                    "host": backend.host,
                    "port": backend.port,
                    "weight": max(1, backend.weight),
                    "enabled": backend.enabled,
                    "up": backend.up,
                    "status": (
                        "draining"
                        if not backend.enabled and backend.current_conns
                        else (
                            "disabled"
                            if not backend.enabled
                            else "up" if backend.up else "down"
                        )
                    ),
                    "current_conns": backend.current_conns,
                    "last_checked": backend.last_checked,
                }
            )
        if not any(backend.enabled and backend.up for backend in pool.backends):
            degraded = True

        report["frontends"].append(
            {
                "name": frontend_name,
                "listen_host": frontend.get("listen_host", "0.0.0.0"),
                "listen_port": frontend["listen_port"],
                "algorithm": pool.algorithm,
                "status": "degraded" if degraded else "ok",
                "backends": backends,
            }
        )

    has_degraded_frontend = any(
        frontend["status"] == "degraded" for frontend in report["frontends"]
    )
    if has_degraded_frontend:
        report["status"] = "degraded"
    return report


SESSION_COOKIE = "ufaflow_session"
SESSION_TTL_SECONDS = 3600
MAX_REQUEST_BODY = 64 * 1024
MAX_REQUEST_HEADERS = 64 * 1024


def dashboard_credentials() -> tuple[str, str, bytes]:
    username = os.environ.get("UFAFLOW_DASHBOARD_USERNAME", "")
    password = os.environ.get("UFAFLOW_DASHBOARD_PASSWORD", "")
    secret = os.environ.get("UFAFLOW_DASHBOARD_SESSION_SECRET", "")
    if not username or not password:
        raise ValueError(
            "Dashboard requires UFAFLOW_DASHBOARD_USERNAME and "
            "UFAFLOW_DASHBOARD_PASSWORD environment variables."
        )
    if len(secret.encode("utf-8")) < 32:
        raise ValueError(
            "UFAFLOW_DASHBOARD_SESSION_SECRET must contain at least 32 bytes."
        )
    return username, password, secret.encode("utf-8")


def _b64encode(value: bytes) -> str:
    return base64.urlsafe_b64encode(value).decode("ascii").rstrip("=")


def _session_cookie(session_id: str, secret: bytes) -> str:
    signature = hmac.new(secret, session_id.encode("ascii"), hashlib.sha256).digest()
    return f"{session_id}.{_b64encode(signature)}"


def _session_from_cookie(cookie_header: str, sessions: dict, secret: bytes):
    cookies = SimpleCookie()
    try:
        cookies.load(cookie_header)
        value = cookies[SESSION_COOKIE].value
        session_id, signature = value.rsplit(".", 1)
        expected = _session_cookie(session_id, secret).rsplit(".", 1)[1]
    except (CookieError, KeyError, ValueError):
        return None, None

    if not hmac.compare_digest(signature, expected):
        return None, None
    session = sessions.get(session_id)
    if session is None:
        return None, None
    if session["expires"] < time.time():
        sessions.pop(session_id, None)
        return None, None
    return session_id, session


def _response(
    status: str,
    body: bytes = b"",
    content_type: str = "text/plain; charset=utf-8",
    headers: Sequence[tuple[str, str]] = (),
) -> bytes:
    response_headers = [
        ("Content-Type", content_type),
        ("Content-Length", str(len(body))),
        ("Cache-Control", "no-store"),
        ("X-Content-Type-Options", "nosniff"),
        ("Referrer-Policy", "no-referrer"),
        (
            "Content-Security-Policy",
            "default-src 'self'; style-src 'unsafe-inline'; "
            "script-src 'unsafe-inline'; object-src 'none'; base-uri 'none'; "
            "frame-ancestors 'none'",
        ),
        ("Connection", "close"),
        *headers,
    ]
    head = f"HTTP/1.1 {status}\r\n".encode("ascii")
    head += b"".join(
        f"{name}: {value}\r\n".encode("ascii") for name, value in response_headers
    )
    return head + b"\r\n" + body


def _csrf_valid(session, headers: dict[str, str], body: bytes) -> bool:
    token = headers.get("x-csrf-token")
    if not token:
        form = parse_qs(body.decode("ascii", errors="ignore"))
        token = form.get("csrf_token", [""])[0]
    return hmac.compare_digest(token, session["csrf"])


def _same_origin(headers: dict[str, str]) -> bool:
    origin = headers.get("origin")
    if not origin:
        return True
    origin_host = urlsplit(origin).netloc.casefold()
    request_host = headers.get("host", "").casefold()
    return bool(origin_host and request_host and origin_host == request_host)


def _set_backend_enabled(
    config: dict,
    pools: Sequence,
    shared_admin_state,
    frontend_index: int,
    backend_index: int,
    enabled: bool,
) -> bool:
    if frontend_index >= len(config["frontends"]):
        return False
    frontend = config["frontends"][frontend_index]
    if backend_index >= len(frontend.get("backends", [])):
        return False

    key = f"{frontend_index}:{backend_index}"
    if shared_admin_state is not None:
        shared_admin_state[key] = enabled
        return True

    if pools is None:
        return False
    pools[frontend_index].backends[backend_index].enabled = enabled
    return True


async def handle_dashboard_request(
    reader: asyncio.StreamReader,
    writer: asyncio.StreamWriter,
    config: dict,
    pools: Sequence = None,
    shared_metrics=None,
    shared_admin_state=None,
    sessions: dict = None,
    credentials: tuple = None,
) -> None:
    try:
        request_line = await asyncio.wait_for(reader.readline(), timeout=10)
        if not request_line:
            return
        parts = request_line.decode("ascii").strip().split()
        if len(parts) != 3:
            writer.write(_response("400 Bad Request", b"Bad Request"))
            await writer.drain()
            return

        method, target, _ = parts
        path = urlsplit(target).path
        headers = {}
        header_bytes = 0
        while True:
            header = await asyncio.wait_for(reader.readline(), timeout=10)
            header_bytes += len(header)
            if header_bytes > MAX_REQUEST_HEADERS:
                writer.write(_response("431 Request Header Fields Too Large"))
                await writer.drain()
                return
            if header in (b"\r\n", b"\n", b""):
                break
            name, separator, value = header.decode("latin-1").partition(":")
            if not separator:
                writer.write(_response("400 Bad Request", b"Bad Request"))
                await writer.drain()
                return
            headers[name.strip().lower()] = value.strip()

        try:
            content_length = int(headers.get("content-length", "0"))
        except ValueError:
            writer.write(_response("400 Bad Request", b"Bad Request"))
            await writer.drain()
            return
        if content_length < 0 or content_length > MAX_REQUEST_BODY:
            writer.write(_response("413 Content Too Large", b"Request too large"))
            await writer.drain()
            return
        body = await asyncio.wait_for(reader.readexactly(content_length), timeout=10)

        username, password, secret = credentials or dashboard_credentials()
        sessions = sessions if sessions is not None else {}
        session_id, session = _session_from_cookie(
            headers.get("cookie", ""),
            sessions,
            secret,
        )

        if path == "/login" and method == "POST":
            if not _same_origin(headers):
                writer.write(_response("403 Forbidden", b"Origin validation failed"))
                await writer.drain()
                return
            form = parse_qs(body.decode("utf-8", errors="replace"))
            submitted_user = form.get("username", [""])[0]
            submitted_password = form.get("password", [""])[0]
            valid_user = hmac.compare_digest(submitted_user, username)
            valid_password = hmac.compare_digest(submitted_password, password)
            if not (valid_user and valid_password):
                writer.write(
                    _response(
                        "401 Unauthorized",
                        LOGIN_HTML.encode("utf-8"),
                        "text/html; charset=utf-8",
                    )
                )
                await writer.drain()
                return

            now = time.time()
            for existing_id, existing_session in list(sessions.items()):
                if existing_session["expires"] < now:
                    sessions.pop(existing_id, None)
            session_id = secrets.token_urlsafe(32)
            sessions[session_id] = {
                "csrf": secrets.token_urlsafe(32),
                "expires": now + SESSION_TTL_SECONDS,
            }
            cookie = _session_cookie(session_id, secret)
            cookie_flags = (
                f"Path=/; HttpOnly; SameSite=Strict; Max-Age={SESSION_TTL_SECONDS}"
            )
            if config.get("dashboard", {}).get("secure_cookie", False):
                cookie_flags += "; Secure"
            writer.write(
                _response(
                    "303 See Other",
                    headers=(
                        ("Location", "/"),
                        ("Set-Cookie", f"{SESSION_COOKIE}={cookie}; {cookie_flags}"),
                    ),
                )
            )
            await writer.drain()
            return

        if path == "/login" and method == "GET":
            writer.write(
                _response(
                    "200 OK",
                    LOGIN_HTML.encode("utf-8"),
                    "text/html; charset=utf-8",
                )
            )
            await writer.drain()
            return

        if path == "/logout" and method == "POST":
            if session is None:
                writer.write(_response("401 Unauthorized", b"Unauthorized"))
            elif not _csrf_valid(session, headers, body):
                writer.write(_response("403 Forbidden", b"CSRF validation failed"))
            else:
                sessions.pop(session_id, None)
                clear_cookie = (
                    f"{SESSION_COOKIE}=; Path=/; HttpOnly; "
                    "SameSite=Strict; Max-Age=0"
                )
                if config.get("dashboard", {}).get("secure_cookie", False):
                    clear_cookie += "; Secure"
                writer.write(
                    _response(
                        "303 See Other",
                        headers=(
                            ("Location", "/login"),
                            ("Set-Cookie", clear_cookie),
                        ),
                    )
                )
            await writer.drain()
            return

        if session is None:
            if path == "/" and method == "GET":
                writer.write(
                    _response(
                        "200 OK",
                        LOGIN_HTML.encode("utf-8"),
                        "text/html; charset=utf-8",
                    )
                )
            else:
                writer.write(_response("401 Unauthorized", b"Unauthorized"))
            await writer.drain()
            return

        if path == "/" and method == "GET":
            page = DASHBOARD_HTML.replace("__CSRF_TOKEN__", session["csrf"])
            writer.write(
                _response(
                    "200 OK",
                    page.encode("utf-8"),
                    "text/html; charset=utf-8",
                )
            )
        elif path == "/api/status" and method == "GET":
            snapshot = build_status(
                config,
                pools,
                shared_metrics,
                shared_admin_state,
            )
            writer.write(
                _response(
                    "200 OK",
                    json.dumps(snapshot, sort_keys=True).encode("utf-8"),
                    "application/json; charset=utf-8",
                )
            )
        elif re.fullmatch(r"/api/backends/\d+/\d+", path):
            if method != "POST":
                writer.write(
                    _response(
                        "405 Method Not Allowed",
                        b"Method Not Allowed",
                        headers=(("Allow", "POST"),),
                    )
                )
            elif not _csrf_valid(session, headers, body):
                writer.write(_response("403 Forbidden", b"CSRF validation failed"))
            else:
                frontend_index, backend_index = (
                    int(part) for part in path.rsplit("/", 2)[1:]
                )
                try:
                    request = json.loads(body)
                    enabled = request["enabled"]
                    if not isinstance(enabled, bool):
                        raise ValueError("enabled must be a boolean")
                except (json.JSONDecodeError, KeyError, ValueError) as exc:
                    writer.write(_response("400 Bad Request", str(exc).encode("utf-8")))
                else:
                    changed = _set_backend_enabled(
                        config,
                        pools,
                        shared_admin_state,
                        frontend_index,
                        backend_index,
                        enabled,
                    )
                    writer.write(
                        _response(
                            "200 OK" if changed else "404 Not Found",
                            b'{"ok":true}' if changed else b"Not Found",
                            (
                                "application/json; charset=utf-8"
                                if changed
                                else "text/plain; charset=utf-8"
                            ),
                        )
                    )
        elif path in ("/", "/api/status") and method != "GET":
            writer.write(
                _response(
                    "405 Method Not Allowed",
                    b"Method Not Allowed",
                    headers=(("Allow", "GET"),),
                )
            )
        else:
            writer.write(_response("404 Not Found", b"Not Found"))
        await writer.drain()
    except asyncio.TimeoutError:
        writer.write(_response("408 Request Timeout", b"Request timeout"))
        try:
            await writer.drain()
        except ConnectionError:
            pass
    except (
        asyncio.IncompleteReadError,
        UnicodeDecodeError,
        ConnectionResetError,
        ValueError,
    ):
        pass
    except Exception:
        logging.exception("Dashboard request failed")
    finally:
        writer.close()
        try:
            await writer.wait_closed()
        except ConnectionError:
            pass


async def start_dashboard(
    config: dict,
    pools: Sequence = None,
    shared_metrics=None,
    shared_admin_state=None,
    ready_event=None,
) -> None:
    credentials = dashboard_credentials()
    sessions = {}
    dashboard = config.get("dashboard", {})
    host = dashboard.get("listen_host", "127.0.0.1")
    port = dashboard.get("listen_port", 9090)

    async def on_client(
        reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        await handle_dashboard_request(
            reader,
            writer,
            config,
            pools,
            shared_metrics,
            shared_admin_state,
            sessions,
            credentials,
        )

    server = await asyncio.start_server(on_client, host=host, port=port)
    logging.info("Dashboard listening on http://%s:%d", host, port)
    if ready_event is not None:
        ready_event.set()
    async with server:
        await server.serve_forever()
