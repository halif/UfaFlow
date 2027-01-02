<h1 align="center">UfaFlow</h1>

<p align="center">
  <a href="https://pypi.org/project/ufaflow/"><img src="https://img.shields.io/pypi/v/ufaflow?style=for-the-badge" alt="PyPI version" /></a>
  <img src="https://img.shields.io/pyversions/ufaflow?style=for-the-badge" alt="Python versions" />
  <a href="https://github.com/halif/UfaFlow/actions/workflows/ci.yml"><img src="https://github.com/halif/UfaFlow/actions/workflows/ci.yml/badge.svg?branch=main&event=push" alt="CI status" /></a>
  <a href="https://github.com/halif/UfaFlow/releases/latest"><img src="https://img.shields.io/github/v/release/halif/UfaFlow?style=for-the-badge" alt="Latest release" /></a>
</p>

UfaFlow is a lightweight, asynchronous worker manager and load balancer for Python services. It runs from a YAML configuration, supports single-process and multi-worker modes, and provides a status command for runtime checks.

## Features

- Round-robin and least-connections backend balancing
- Weighted backends and periodic TCP health checks
- Single-process and Unix-like multi-worker modes
- Read-only web dashboard in single-process mode
- JSON runtime status for frontend and backend health

## Requirements

- Python 3.11 or newer
- Linux or macOS for full multi-worker support
- Windows is supported for single-process usage

## Installation

Install the latest published version from PyPI:

```bash
python -m pip install --upgrade ufaflow
```

On Windows, you can use a virtual environment:

```powershell
py -3.11 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install --upgrade ufaflow
```

## Quick start

Create a file named `config.yaml`:

```yaml
health_interval: 5
health_timeout: 2
frontends:
  - name: local
    listen_host: "127.0.0.1"
    listen_port: 8080
    algorithm: round_robin
    backends:
      - host: "127.0.0.1"
        port: 8001
      - host: "127.0.0.1"
        port: 8002
```

Start UfaFlow with one worker:

```bash
python -m ufaflow.cli config.yaml
```

The configured backend services should be running and reachable at the listed host and port addresses. Stop the process with `Ctrl+C`.

## Legacy entrypoints

The root-level `lb.py` script and `ufaflow.ufaflow_server` module are deprecated
legacy implementations. They remain available for compatibility, but may not
include current features and will not receive new functionality. Use
`python -m ufaflow.cli` for supported operation; invoking either legacy path
prints a deprecation warning.

## Web dashboard

An optional authenticated dashboard is available in single-process and
multi-worker modes. Enable it in `config.yaml`:

```yaml
dashboard:
  enabled: true
  listen_host: "127.0.0.1"
  listen_port: 9090
```

When enabled, set dashboard credentials before starting UfaFlow. On Linux or
macOS:

```bash
export UFAFLOW_DASHBOARD_USERNAME=admin
export UFAFLOW_DASHBOARD_PASSWORD='use-a-strong-password'
export UFAFLOW_DASHBOARD_SESSION_SECRET="$(python -c 'import secrets; print(secrets.token_hex(32))')"
```

In PowerShell:

```powershell
$env:UFAFLOW_DASHBOARD_USERNAME = "admin"
$env:UFAFLOW_DASHBOARD_PASSWORD = "use-a-strong-password"
$env:UFAFLOW_DASHBOARD_SESSION_SECRET = python -c "import secrets; print(secrets.token_hex(32))"
```

Open `http://127.0.0.1:9090/` to log in and view frontend/backend status,
health, weights, active connections, and worker count. Authenticated users
can disable a backend from receiving new connections or re-enable it.
Existing connections are allowed to finish; these changes are runtime-only.
The dashboard runs in both single-process and multi-worker modes. In
multi-worker mode it runs as a manager-owned process and aggregates metrics
from workers.

For all dashboard settings, see [docs/CONFIGURATION.md](docs/CONFIGURATION.md).

On Linux or macOS, you can start multiple worker processes:

```bash
python -m ufaflow.cli config.yaml --workers 4
```

## Check backend status

UfaFlow can check whether the configured backend ports accept a TCP connection and print a JSON report:

```bash
python -m ufaflow.cli status config.yaml
```

The report's overall status is `ok` when all checked backends are reachable and `degraded` when one or more are unavailable. This command checks TCP connectivity, not HTTP or application-level health.

## Troubleshooting

If something does not work as expected, see [docs/TROUBLESHOOTING.md](docs/TROUBLESHOOTING.md) for the most common setup and runtime issues.

## Run from a source checkout

After cloning the repository, install the project and test dependencies, then run the test suite:

```bash
python -m pip install -e . pytest
python -m pytest -q
```

## License

MIT. See the [LICENSE](LICENSE) file.
