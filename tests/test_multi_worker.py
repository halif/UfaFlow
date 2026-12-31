import http.cookiejar
import json
import os
import re
import signal
import socket
import subprocess
import sys
import threading
import time
import urllib.parse
import urllib.request

import pytest

from ufaflow.cli import _validate_worker_platform


def test_multi_worker_rejects_windows_platform():
    with pytest.raises(ValueError, match="Unix-like systems"):
        _validate_worker_platform(2, platform="nt")


def test_multi_worker_runs_without_dashboard_credentials(tmp_path):
    if os.name == "nt":
        pytest.skip("Multi-worker mode is Unix-only")

    backend = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    backend.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    backend.bind(("127.0.0.1", 0))
    backend.listen()
    backend.settimeout(0.2)
    backend_port = backend.getsockname()[1]
    stop_backend = threading.Event()

    def serve_backend():
        while not stop_backend.is_set():
            try:
                connection, _ = backend.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            with connection:
                data = connection.recv(1024)
                if data:
                    connection.sendall(b"echo:" + data)

    backend_thread = threading.Thread(target=serve_backend, daemon=True)
    backend_thread.start()

    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as reservation:
        reservation.bind(("127.0.0.1", 0))
        listen_port = reservation.getsockname()[1]

    config_path = tmp_path / "config.yaml"
    config_path.write_text(
        "frontends:\n"
        "  - name: test\n"
        '    listen_host: "127.0.0.1"\n'
        f"    listen_port: {listen_port}\n"
        "    backends:\n"
        '      - host: "127.0.0.1"\n'
        f"        port: {backend_port}\n",
        encoding="utf-8",
    )
    worker_env = os.environ.copy()
    for variable in (
        "UFAFLOW_DASHBOARD_USERNAME",
        "UFAFLOW_DASHBOARD_PASSWORD",
        "UFAFLOW_DASHBOARD_SESSION_SECRET",
    ):
        worker_env.pop(variable, None)

    process = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "ufaflow.cli",
            "--workers",
            "2",
            str(config_path),
        ],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        start_new_session=True,
        env=worker_env,
    )
    try:
        deadline = time.monotonic() + 10
        last_error = None
        while time.monotonic() < deadline:
            if process.poll() is not None:
                pytest.fail(f"manager exited early: {process.stderr.read()}")
            try:
                with socket.create_connection(
                    ("127.0.0.1", listen_port), timeout=0.5
                ) as client:
                    client.settimeout(2)
                    client.sendall(b"probe")
                    if client.recv(1024) == b"echo:probe":
                        break
            except OSError as exc:
                last_error = exc
                time.sleep(0.1)
        else:
            pytest.fail(f"multi-worker listener did not proxy traffic: {last_error}")
    finally:
        if process.poll() is None:
            try:
                process.terminate()
                process.wait(timeout=10)
            except subprocess.TimeoutExpired:
                os.killpg(process.pid, signal.SIGKILL)
                process.wait(timeout=5)
        stop_backend.set()
        backend.close()
        backend_thread.join(timeout=2)

    assert process.returncode == 0, process.stderr.read()


def test_single_worker_is_allowed_on_windows():
    _validate_worker_platform(1, platform="nt")


def test_multi_worker_proxies_traffic_and_shuts_down(tmp_path):
    if os.name == "nt":
        pytest.skip("Multi-worker mode is Unix-only")

    backend = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    backend.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    backend.bind(("127.0.0.1", 0))
    backend.listen()
    backend.settimeout(0.2)
    backend_port = backend.getsockname()[1]
    stop_backend = threading.Event()

    def serve_backend():
        while not stop_backend.is_set():
            try:
                connection, _ = backend.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            with connection:
                try:
                    data = connection.recv(1024)
                    if data:
                        connection.sendall(b"echo:" + data)
                except OSError:
                    pass

    backend_thread = threading.Thread(target=serve_backend, daemon=True)
    backend_thread.start()

    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as reservation:
        reservation.bind(("127.0.0.1", 0))
        listen_port = reservation.getsockname()[1]
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as reservation:
        reservation.bind(("127.0.0.1", 0))
        dashboard_port = reservation.getsockname()[1]

    config_path = tmp_path / "config.yaml"
    config_path.write_text(
        "dashboard:\n"
        "  enabled: true\n"
        '  listen_host: "127.0.0.1"\n'
        f"  listen_port: {dashboard_port}\n"
        "frontends:\n"
        "  - name: test\n"
        '    listen_host: "127.0.0.1"\n'
        f"    listen_port: {listen_port}\n"
        "    backends:\n"
        '      - host: "127.0.0.1"\n'
        f"        port: {backend_port}\n",
        encoding="utf-8",
    )

    process = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "ufaflow.cli",
            "--workers",
            "2",
            str(config_path),
        ],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        start_new_session=True,
        env={
            **os.environ,
            "UFAFLOW_DASHBOARD_USERNAME": "admin",
            "UFAFLOW_DASHBOARD_PASSWORD": "test-password",
            "UFAFLOW_DASHBOARD_SESSION_SECRET": "test-session-secret-" * 2,
        },
    )
    try:
        deadline = time.monotonic() + 10
        last_error = None
        while time.monotonic() < deadline:
            if process.poll() is not None:
                pytest.fail(f"manager exited early: {process.stderr.read()}")
            try:
                with socket.create_connection(
                    ("127.0.0.1", listen_port), timeout=0.5
                ) as client:
                    client.settimeout(2)
                    client.sendall(b"probe")
                    response = client.recv(1024)
                    if response == b"echo:probe":
                        break
            except OSError as exc:
                last_error = exc
                time.sleep(0.1)
        else:
            pytest.fail(f"multi-worker listener did not proxy traffic: {last_error}")

        cookie_jar = http.cookiejar.CookieJar()
        dashboard_opener = urllib.request.build_opener(
            urllib.request.HTTPCookieProcessor(cookie_jar)
        )
        login_request = urllib.request.Request(
            f"http://127.0.0.1:{dashboard_port}/login",
            data=urllib.parse.urlencode(
                {"username": "admin", "password": "test-password"}
            ).encode(),
            headers={"Content-Type": "application/x-www-form-urlencoded"},
            method="POST",
        )
        login_response = dashboard_opener.open(login_request, timeout=3)
        dashboard_html = login_response.read().decode()
        csrf_token = re.search(
            r'<input type="hidden" name="csrf_token" value="([^"]+)"',
            dashboard_html,
        )[1]

        dashboard_deadline = time.monotonic() + 10
        last_dashboard_payload = None
        last_dashboard_error = None
        while time.monotonic() < dashboard_deadline:
            try:
                status_request = urllib.request.Request(
                    f"http://127.0.0.1:{dashboard_port}/api/status"
                )
                with dashboard_opener.open(status_request, timeout=1) as response:
                    payload = response.read()
                    last_dashboard_payload = payload
                    if json.loads(payload)["workers"] == 2:
                        break
            except Exception as exc:
                last_dashboard_error = exc
                time.sleep(0.1)
        else:
            process.terminate()
            process.wait(timeout=10)
            pytest.fail(
                "multi-worker dashboard did not report active workers: "
                f"payload={last_dashboard_payload!r}, error={last_dashboard_error!r}, "
                f"stderr={process.stderr.read()}"
            )

        disable_request = urllib.request.Request(
            f"http://127.0.0.1:{dashboard_port}/api/backends/0/0",
            data=json.dumps({"enabled": False}).encode(),
            headers={
                "Content-Type": "application/json",
                "X-CSRF-Token": csrf_token,
            },
            method="POST",
        )
        with dashboard_opener.open(disable_request, timeout=3) as response:
            assert response.status == 200

        with dashboard_opener.open(status_request, timeout=3) as response:
            status = json.loads(response.read())
        assert status["frontends"][0]["backends"][0]["enabled"] is False

        drain_deadline = time.monotonic() + 5
        while time.monotonic() < drain_deadline:
            try:
                with socket.create_connection(
                    ("127.0.0.1", listen_port), timeout=1
                ) as client:
                    client.settimeout(1)
                    client.sendall(b"after-disable")
                    if client.recv(1024) == b"":
                        break
            except ConnectionResetError:
                break
            time.sleep(0.1)
        else:
            pytest.fail("disabled backend continued receiving proxy traffic")
    finally:
        if process.poll() is None:
            try:
                process.terminate()
                process.wait(timeout=10)
            except subprocess.TimeoutExpired:
                # The manager normally terminates its workers. As a last resort,
                # clean up the entire session so a failed test cannot leak workers.
                os.killpg(process.pid, signal.SIGKILL)
                process.wait(timeout=5)
        stop_backend.set()
        backend.close()
        backend_thread.join(timeout=2)

    assert process.returncode == 0, process.stderr.read()
