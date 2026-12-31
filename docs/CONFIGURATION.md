# Configuration

UfaFlow reads a YAML file whose top-level `frontends` value is a non-empty list. Each frontend listens for incoming TCP connections and forwards them to its configured backends.

## Example

```yaml
health_interval: 5
health_timeout: 2
dashboard:
  enabled: true
  listen_host: "127.0.0.1"
  listen_port: 9090
frontends:
  - name: local
    listen_host: "127.0.0.1"
    listen_port: 8080
    algorithm: round_robin
    backends:
      - name: app-1
        host: "127.0.0.1"
        port: 8001
        weight: 1
      - name: app-2
        host: "127.0.0.1"
        port: 8002
        weight: 2
```

The repository also includes a runnable template at [`config.yaml`](../config.yaml).

## Platform notes

- Single-process mode is the recommended option on Windows.
- Multi-worker mode (`--workers N`) is designed for Unix-like systems where the OS supports inherited listening sockets across multiprocessing workers.
- On Windows, prefer `python -m ufaflow.cli config.yaml` without `--workers` unless you explicitly need to test a Unix-like environment.

## Options

### Top-level settings

| Setting | Required | Default | Description |
| --- | --- | --- | --- |
| `frontends` | Yes | — | Non-empty list of frontend listener definitions. |
| `health_interval` | No | `5` seconds | Delay between TCP connection checks for configured backends. |
| `health_timeout` | No | `2` seconds | Maximum time allowed for an individual backend connection check. |
| `dashboard` | No | disabled | Optional authenticated web dashboard settings. |

### Dashboard settings

| Setting | Required | Default | Description |
| --- | --- | --- | --- |
| `enabled` | No | `false` | Enables the dashboard in single-process or multi-worker mode. |
| `listen_host` | No | `127.0.0.1` | Local address for the dashboard HTTP listener. |
| `listen_port` | No | `9090` | Dashboard HTTP port; must be an integer from 1 to 65535. |
| `secure_cookie` | No | `false` | Adds the `Secure` cookie flag. Enable when HTTPS is terminated by a trusted reverse proxy. |

The dashboard is available at `http://127.0.0.1:9090/` when enabled with the
example settings. It provides an authenticated HTML overview and
`GET /api/status` JSON endpoint. Authentication requires these environment
variables whenever the dashboard is enabled:

- `UFAFLOW_DASHBOARD_USERNAME`
- `UFAFLOW_DASHBOARD_PASSWORD`
- `UFAFLOW_DASHBOARD_SESSION_SECRET` (at least 32 bytes; keep it private)

The dashboard uses expiring, signed, HttpOnly sessions with `SameSite=Strict`
cookies and CSRF tokens for state-changing requests. Authenticated users can
disable a backend from receiving new connections and re-enable it later.
Existing connections are allowed to finish; a disabled backend is displayed
as `DRAINING` until they close. These administrative changes are runtime-only
and reset when UfaFlow restarts.

In multi-worker mode, the manager starts a dashboard process that aggregates
live health and connection metrics shared by all worker processes.
Keep the dashboard bound to `127.0.0.1` unless it is protected by a trusted
HTTPS reverse proxy and appropriate network controls.

### Frontend settings

| Setting | Required | Default | Description |
| --- | --- | --- | --- |
| `name` | No | `frontend-<index>` | Label used in status output and logs. |
| `listen_host` | No | `0.0.0.0` | Local address to bind. Use `127.0.0.1` for local-only access. |
| `listen_port` | Yes | — | TCP port to bind; must be an integer from 1 to 65535. |
| `algorithm` | No | `round_robin` | Backend selection: `round_robin` or `least_conn`. Any value other than `least_conn` currently follows the round-robin path. |
| `backends` | Yes | — | Non-empty list of backend endpoints. |

### Backend settings

| Setting | Required | Default | Description |
| --- | --- | --- | --- |
| `host` | Yes | — | Backend hostname or IP address. |
| `port` | Yes | — | Backend TCP port; must be an integer from 1 to 65535. |
| `name` | No | `<host>:<port>` | Label used in logs and status output. |
| `weight` | No | `1` | Relative selection weight in the round-robin mode. Values below 1 are treated as 1 by the current implementation. |

## Run and inspect

Start the proxy using the configuration file:

```bash
python -m ufaflow.cli config.yaml
```

On Unix-like systems, use multiple worker processes as needed:

```bash
python -m ufaflow.cli config.yaml --workers 4
```

Check whether configured backend TCP ports accept connections:

```bash
python -m ufaflow.cli status config.yaml
```

The `status` command prints JSON with an overall `ok` or `degraded` state and per-backend connection results. It checks TCP connectivity only; it does not send an HTTP request or validate application health.

## Notes

- Start the backend services before expecting proxy traffic to reach them.
- `listen_host: "0.0.0.0"` exposes the listener on all network interfaces. Restrict access with your network or firewall configuration as appropriate.
- Health checks make TCP connections to each backend at the configured interval; ensure those ports are reachable from the UfaFlow process.
