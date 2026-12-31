import asyncio
import logging
import socket
import time
from dataclasses import dataclass
from typing import List, Optional

logging.getLogger().setLevel(logging.INFO)


@dataclass
class Backend:
    host: str
    port: int
    weight: int = 1
    name: Optional[str] = None
    up: bool = True
    current_conns: int = 0
    last_checked: float = 0.0
    enabled: bool = True

    def __post_init__(self):
        if not self.name:
            self.name = f"{self.host}:{self.port}"

    def addr(self):
        return (self.host, self.port)


class BackendPool:
    def __init__(self, backends: List[Backend], algorithm: str = "round_robin"):
        self.backends = backends
        self.algorithm = algorithm
        self._rr_state = 0

    def available(self) -> List[Backend]:
        return [b for b in self.backends if b.up and b.enabled]

    def choose(self, client_ip: Optional[str] = None) -> Optional[Backend]:
        av = self.available()
        if not av:
            return None
        if self.algorithm == "least_conn":
            return min(av, key=lambda b: b.current_conns)
        # simple weighted round-robin
        choices = []
        for b in av:
            choices.extend([b] * max(1, b.weight))
        self._rr_state = (self._rr_state + 1) % len(choices)
        return choices[self._rr_state]


def update_shared_backend(
    shared_metrics,
    worker_id: Optional[int],
    frontend_index: Optional[int],
    backend_index: Optional[int],
    backend: Backend,
    connection_delta: int = 0,
) -> None:
    if (
        shared_metrics is None
        or worker_id is None
        or frontend_index is None
        or backend_index is None
    ):
        return

    key = f"{worker_id}:{frontend_index}:{backend_index}"
    snapshot = dict(shared_metrics.get(key, {}))
    snapshot.update(
        {
            "worker_id": worker_id,
            "frontend_index": frontend_index,
            "backend_index": backend_index,
            "up": backend.up,
            "enabled": backend.enabled,
            "current_conns": max(
                0,
                snapshot.get("current_conns", 0) + connection_delta,
            ),
            "last_checked": backend.last_checked,
            "heartbeat": time.time(),
        }
    )
    shared_metrics[key] = snapshot


async def relay_stream(
    reader: asyncio.StreamReader,
    writer: asyncio.StreamWriter,
):
    try:
        while True:
            data = await reader.read(64 * 1024)
            if not data:
                break
            writer.write(data)
            await writer.drain()
    except (asyncio.CancelledError, ConnectionResetError, BrokenPipeError):
        pass
    finally:
        try:
            writer.close()
            await writer.wait_closed()
        except Exception:
            pass


async def handle_client(
    client_reader: asyncio.StreamReader,
    client_writer: asyncio.StreamWriter,
    pool: BackendPool,
    timeout: float = 10.0,
    shared_metrics=None,
    worker_id: Optional[int] = None,
    frontend_index: Optional[int] = None,
    backend_index: Optional[int] = None,
):
    peer = client_writer.get_extra_info("peername")
    backend = pool.choose(client_ip=peer[0] if peer else None)
    if not backend:
        logging.warning("No available backend for connection from %s", peer)
        try:
            client_writer.close()
            await client_writer.wait_closed()
        except Exception:
            pass
        return

    if backend_index is None:
        try:
            backend_index = pool.backends.index(backend)
        except ValueError:
            backend_index = None

    logging.info("Proxying %s -> %s", peer, backend.name)
    backend.current_conns += 1
    update_shared_backend(
        shared_metrics,
        worker_id,
        frontend_index,
        backend_index,
        backend,
        connection_delta=1,
    )
    try:
        try:
            backend_reader, backend_writer = await asyncio.wait_for(
                asyncio.open_connection(backend.host, backend.port),
                timeout=timeout,
            )
        except Exception as e:
            logging.warning("Failed to connect to backend %s: %s", backend.name, e)
            backend.up = False
            return

        t1 = asyncio.create_task(relay_stream(client_reader, backend_writer))
        t2 = asyncio.create_task(relay_stream(backend_reader, client_writer))
        await asyncio.wait(
            [t1, t2],
            return_when=asyncio.FIRST_COMPLETED,
        )
        for t in (t1, t2):
            if not t.done():
                t.cancel()
    finally:
        backend.current_conns = max(0, backend.current_conns - 1)
        update_shared_backend(
            shared_metrics,
            worker_id,
            frontend_index,
            backend_index,
            backend,
            connection_delta=-1,
        )
        try:
            client_writer.close()
            await client_writer.wait_closed()
        except Exception:
            pass


async def tcp_health_check_periodic(
    backends: List[Backend],
    interval: int,
    timeout: float,
    shared_metrics=None,
    worker_id: Optional[int] = None,
    backend_locations=None,
):
    while True:
        for b in backends:
            try:
                b.last_checked = time.time()
                fut = asyncio.open_connection(b.host, b.port)
                r, w = await asyncio.wait_for(fut, timeout=timeout)
                try:
                    w.close()
                    await w.wait_closed()
                except Exception:
                    pass
                if not b.up:
                    logging.info("Backend %s is up", b.name)
                b.up = True
            except Exception:
                if b.up:
                    logging.warning("Backend %s is down", b.name)
                b.up = False
            if backend_locations is not None:
                frontend_index, backend_index = backend_locations[id(b)]
                update_shared_backend(
                    shared_metrics,
                    worker_id,
                    frontend_index,
                    backend_index,
                    b,
                )
        await asyncio.sleep(interval)


async def sync_backend_admin_state_periodic(
    pools,
    shared_admin_state,
    interval: float = 0.25,
) -> None:
    while True:
        for frontend_index, (_, pool) in enumerate(pools):
            for backend_index, backend in enumerate(pool.backends):
                key = f"{frontend_index}:{backend_index}"
                backend.enabled = shared_admin_state.get(key, True)
        await asyncio.sleep(interval)


async def start_servers_from_config(config: dict):
    frontends = config.get("frontends", [])
    pools = []
    tasks = []
    for fe in frontends:
        be_cfgs = fe.get("backends", [])
        backends = [
            Backend(
                b["host"],
                b["port"],
                b.get("weight", 1),
                name=b.get("name"),
            )
            for b in be_cfgs
        ]
        pool = BackendPool(
            backends,
            algorithm=fe.get("algorithm", "round_robin"),
        )
        pools.append((fe, pool))

    all_backends = [b for _, p in pools for b in p.backends]
    # healthcheck task
    tasks.append(
        asyncio.create_task(
            tcp_health_check_periodic(
                all_backends,
                config.get("health_interval", 5),
                config.get("health_timeout", 2),
            )
        )
    )

    if config.get("dashboard", {}).get("enabled", False):
        from .dashboard import start_dashboard

        tasks.append(
            asyncio.create_task(start_dashboard(config, [pool for _, pool in pools]))
        )

    # start frontends
    servers = []
    for fe, pool in pools:
        host = fe.get("listen_host", "0.0.0.0")
        port = fe["listen_port"]
        # We'll create server sockets externally (in worker mode) and pass them
        # into start_server via sock param.
        # For single-process mode, use default start_server (no sock).
        servers.append((host, port, pool))
    return servers, tasks


async def run_worker_with_sockets(
    config: dict,
    sockets: List[socket.socket],
    shared_metrics=None,
    worker_id: Optional[int] = None,
    shared_admin_state=None,
):
    """
    sockets: list of listening sockets (must correspond to config frontends order)
    """
    # set up uvloop already done by CLI
    frontends = config.get("frontends", [])
    pools = []
    for fe in frontends:
        be_cfgs = fe.get("backends", [])
        backends = [
            Backend(
                b["host"],
                b["port"],
                b.get("weight", 1),
                name=b.get("name"),
            )
            for b in be_cfgs
        ]
        pool = BackendPool(
            backends,
            algorithm=fe.get("algorithm", "round_robin"),
        )
        pools.append((fe, pool))

    all_backends = []
    backend_locations = {}
    for frontend_index, (_, pool) in enumerate(pools):
        for backend_index, backend in enumerate(pool.backends):
            all_backends.append(backend)
            backend_locations[id(backend)] = (frontend_index, backend_index)
            update_shared_backend(
                shared_metrics,
                worker_id,
                frontend_index,
                backend_index,
                backend,
            )
    tasks = [
        asyncio.create_task(
            tcp_health_check_periodic(
                all_backends,
                config.get("health_interval", 5),
                config.get("health_timeout", 2),
                shared_metrics,
                worker_id,
                backend_locations,
            )
        )
    ]
    if shared_admin_state is not None:
        tasks.append(
            asyncio.create_task(
                sync_backend_admin_state_periodic(
                    pools,
                    shared_admin_state,
                )
            )
        )

    servers = []
    try:
        # Create servers using provided sockets shared by the process manager.
        if len(pools) != len(sockets):
            raise ValueError(
                f"Expected {len(pools)} listening socket(s), got {len(sockets)}"
            )
        for frontend_index, ((fe, pool), sock) in enumerate(
            zip(pools, sockets, strict=True)
        ):
            server = await asyncio.start_server(
                lambda r, w, p=pool, fi=frontend_index: handle_client(
                    r,
                    w,
                    p,
                    shared_metrics=shared_metrics,
                    worker_id=worker_id,
                    frontend_index=fi,
                ),
                sock=sock,
            )
            addrs = ", ".join(str(s.getsockname()) for s in server.sockets)
            logging.info(
                "Worker listening on %s (frontend %s:%d)",
                addrs,
                fe.get("listen_host", "0.0.0.0"),
                fe["listen_port"],
            )
            servers.append(server)

        await asyncio.gather(*[s.serve_forever() for s in servers], *tasks)
    except asyncio.CancelledError:
        logging.info("Worker cancelled, shutting down servers")
    finally:
        for server in servers:
            server.close()
        if servers:
            await asyncio.gather(
                *(server.wait_closed() for server in servers), return_exceptions=True
            )
        for task in tasks:
            task.cancel()
        if tasks:
            # Cancellation is expected during shutdown; consume it so the worker
            # exits cleanly instead of surfacing CancelledError from run_until_complete.
            await asyncio.gather(*tasks, return_exceptions=True)
