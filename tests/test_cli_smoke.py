import json
import socket
import subprocess
import sys
from unittest.mock import Mock, call

import pytest

from ufaflow import __version__
from ufaflow.cli import _stop_process, _worker_restart_delay, validate_config


def test_package_version_is_exposed():
    assert __version__
    assert isinstance(__version__, str)
    assert __version__.count(".") >= 1


def test_validate_config_accepts_valid_config():
    config = {
        "frontends": [
            {
                "listen_host": "0.0.0.0",
                "listen_port": 8080,
                "backends": [
                    {"host": "127.0.0.1", "port": 8001},
                    {"host": "127.0.0.1", "port": 8002},
                ],
            }
        ]
    }

    validated = validate_config(config)

    assert validated["frontends"][0]["listen_port"] == 8080
    assert len(validated["frontends"][0]["backends"]) == 2


def test_validate_config_reports_frontend_context_on_invalid_backend():
    config = {"frontends": [{"listen_port": 8080, "backends": [{"host": "x"}]}]}

    with pytest.raises(ValueError, match=r"frontend\[0\].*backend\[0\]"):
        validate_config(config)


def test_validate_config_accepts_dashboard_settings():
    config = {
        "frontends": [{"listen_port": 8080, "backends": [{"host": "x", "port": 8001}]}],
        "dashboard": {
            "enabled": True,
            "listen_host": "127.0.0.1",
            "listen_port": 9090,
        },
    }

    assert validate_config(config)["dashboard"]["listen_port"] == 9090


@pytest.mark.parametrize(
    "dashboard",
    [
        {"enabled": "yes"},
        {"enabled": True, "listen_host": ""},
        {"enabled": True, "listen_port": 70000},
        "invalid",
    ],
)
def test_validate_config_rejects_invalid_dashboard_settings(dashboard):
    config = {
        "frontends": [{"listen_port": 8080, "backends": [{"host": "x", "port": 8001}]}],
        "dashboard": dashboard,
    }

    with pytest.raises(ValueError, match="dashboard"):
        validate_config(config)


def test_validate_config_requires_secure_cookie_to_be_boolean():
    config = {
        "frontends": [{"listen_port": 8080, "backends": [{"host": "x", "port": 8001}]}],
        "dashboard": {"enabled": True, "secure_cookie": "yes"},
    }

    with pytest.raises(ValueError, match="secure_cookie"):
        validate_config(config)


def test_status_command_reports_frontend_and_backend_state(tmp_path):
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as server:
        server.bind(("127.0.0.1", 0))
        server.listen(1)
        port = server.getsockname()[1]

        config_path = tmp_path / "config.yaml"
        config_path.write_text(
            """
frontends:
  - name: sample_frontend
    listen_host: "0.0.0.0"
    listen_port: 18080
    algorithm: round_robin
    backends:
      - host: "127.0.0.1"
        port: %d
      - host: "127.0.0.1"
        port: 65535
""" % port,
            encoding="utf-8",
        )

        result = subprocess.run(
            [sys.executable, "-m", "ufaflow.cli", "status", str(config_path)],
            capture_output=True,
            text=True,
            check=False,
        )

    assert result.returncode == 0, result.stderr
    payload = json.loads(result.stdout)
    assert payload["status"] == "degraded"
    assert payload["frontends"][0]["status"] == "degraded"
    assert any(b["status"] == "up" for b in payload["frontends"][0]["backends"])
    assert any(b["status"] == "down" for b in payload["frontends"][0]["backends"])


def test_cli_help_runs_successfully():
    result = subprocess.run(
        [sys.executable, "-m", "ufaflow.cli", "--help"],
        capture_output=True,
        text=True,
        check=False,
    )

    assert result.returncode == 0
    assert "usage:" in result.stdout.lower()
    assert "UfaFlow" in result.stdout


def test_legacy_lb_script_warns_and_points_to_supported_cli():
    result = subprocess.run(
        [sys.executable, "lb.py"],
        capture_output=True,
        text=True,
        check=False,
    )

    assert result.returncode == 1
    assert "deprecated" in result.stderr
    assert "python -m ufaflow.cli" in result.stderr


def test_legacy_server_module_warns_and_points_to_supported_cli():
    result = subprocess.run(
        [sys.executable, "-c", "import ufaflow.ufaflow_server"],
        capture_output=True,
        text=True,
        check=False,
    )

    assert result.returncode == 0
    assert "deprecated" in result.stderr
    assert "python -m ufaflow.cli" in result.stderr


@pytest.mark.parametrize(
    ("attempt", "expected_delay"),
    [(1, 1.0), (2, 2.0), (3, 4.0), (5, 16.0), (8, 30.0), (20, 30.0)],
)
def test_worker_restart_delay_is_exponential_and_capped(attempt, expected_delay):
    assert _worker_restart_delay(attempt) == expected_delay


def test_stop_process_escalates_after_graceful_shutdown_timeout():
    process = Mock(pid=321, exitcode=-9)
    process.is_alive.side_effect = [True, True, False]

    _stop_process(process, "worker")

    process.terminate.assert_called_once_with()
    process.kill.assert_called_once_with()
    process.join.assert_has_calls([call(timeout=5), call(timeout=5)])
