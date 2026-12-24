import asyncio
import json
import logging
import time
from typing import Sequence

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
  </style>
</head>
<body>
  <h1>UfaFlow Dashboard</h1>
  <div id="status">Loading...</div>
  <script>
    async function refresh() {
      const response = await fetch('/api/status', {cache: 'no-store'});
      const report = await response.json();
      let html = `<p>Overall: <strong>${report.status}</strong></p>`;
      if (report.workers !== undefined) {
        html += `<p>Active workers: <strong>${report.workers}</strong></p>`;
      }
      for (const frontend of report.frontends) {
        html += `<h2>${frontend.name}</h2>`;
        html += `<p>${frontend.listen_host}:${frontend.listen_port}`;
        html += ` · ${frontend.algorithm}</p>`;
        html += '<table><thead><tr><th>Backend</th><th>Address</th>';
        html += '<th>Weight</th><th>Status</th><th>Connections</th>';
        html += '</tr></thead><tbody>';
        for (const backend of frontend.backends) {
          const statusClass = backend.up ? 'up' : 'down';
          const statusText = backend.up ? 'UP' : 'DOWN';
          html += `<tr><td>${backend.name}</td>`;
          html += `<td>${backend.host}:${backend.port}</td>`;
          html += `<td>${backend.weight}</td>`;
          html += `<td class="${statusClass}">${statusText}</td>`;
          html += `<td>${backend.current_conns}</td></tr>`;
        }
        html += '</tbody></table>';
      }
      document.getElementById('status').innerHTML = html;
    }
    refresh();
    setInterval(refresh, 2000);
  </script>
</body>
</html>
"""


def build_status(config: dict, pools: Sequence = None, shared_metrics=None) -> dict:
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
                up = bool(entries) and all(entry.get("up", False) for entry in entries)
                if not up:
                    degraded = True
                backend_reports.append(
                    {
                        "name": name,
                        "host": host,
                        "port": port,
                        "weight": max(1, backend.get("weight", 1)),
                        "up": up,
                        "status": "up" if up else "down",
                        "current_conns": sum(
                            entry.get("current_conns", 0) for entry in entries
                        ),
                        "last_checked": max(
                            (entry.get("last_checked", 0) for entry in entries),
                            default=0,
                        ),
                    }
                )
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
            if not backend.up:
                degraded = True
            backends.append(
                {
                    "name": backend.name,
                    "host": backend.host,
                    "port": backend.port,
                    "weight": max(1, backend.weight),
                    "up": backend.up,
                    "status": "up" if backend.up else "down",
                    "current_conns": backend.current_conns,
                    "last_checked": backend.last_checked,
                }
            )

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


async def handle_dashboard_request(
    reader: asyncio.StreamReader,
    writer: asyncio.StreamWriter,
    config: dict,
    pools: Sequence = None,
    shared_metrics=None,
) -> None:
    try:
        request_line = await reader.readline()
        if not request_line:
            return

        parts = request_line.decode("ascii", errors="replace").strip().split()
        if len(parts) != 3:
            return

        method, path, _ = parts
        if method != "GET":
            writer.write(
                b"HTTP/1.1 405 Method Not Allowed\r\n"
                b"Content-Length: 0\r\n"
                b"Allow: GET\r\n\r\n"
            )
            await writer.drain()
            return

        while True:
            header = await reader.readline()
            if header in (b"\r\n", b"\n", b""):
                break

        if path == "/api/status":
            body = json.dumps(
                build_status(config, pools, shared_metrics),
                sort_keys=True,
            ).encode("utf-8")
            headers = (
                b"HTTP/1.1 200 OK\r\n"
                b"Content-Type: application/json; charset=utf-8\r\n"
                b"Cache-Control: no-store\r\n"
                + f"Content-Length: {len(body)}\r\n".encode("ascii")
                + b"Connection: close\r\n\r\n"
            )
        elif path == "/":
            body = DASHBOARD_HTML.encode("utf-8")
            headers = (
                b"HTTP/1.1 200 OK\r\n"
                b"Content-Type: text/html; charset=utf-8\r\n"
                b"Cache-Control: no-store\r\n"
                + f"Content-Length: {len(body)}\r\n".encode("ascii")
                + b"Connection: close\r\n\r\n"
            )
        else:
            body = b"Not Found"
            headers = (
                b"HTTP/1.1 404 Not Found\r\n"
                b"Content-Type: text/plain; charset=utf-8\r\n"
                + f"Content-Length: {len(body)}\r\n".encode("ascii")
                + b"Connection: close\r\n\r\n"
            )

        writer.write(headers + body)
        await writer.drain()
    except (asyncio.IncompleteReadError, UnicodeDecodeError, ConnectionResetError):
        pass
    except Exception as exc:
        logging.exception("Dashboard request failed: %s", exc)
    finally:
        writer.close()
        try:
            await writer.wait_closed()
        except Exception:
            pass


async def start_dashboard(
    config: dict,
    pools: Sequence = None,
    shared_metrics=None,
) -> None:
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
        )

    server = await asyncio.start_server(on_client, host=host, port=port)
    logging.info("Dashboard listening on http://%s:%d", host, port)
    async with server:
        await server.serve_forever()
