"""Hardened ThreadingHTTPServer with 64 KiB streaming, client-disconnect handling, and graceful SIGTERM."""

from __future__ import annotations

import errno
import logging
import signal
import socket
import threading
import time
from collections.abc import Callable
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

from maps.server.app import MapsDeliveryApp
from maps.storage.errors import redact_secrets

_DISCONNECT_ERRNOS = frozenset(
    code
    for code in (
        getattr(errno, "EPIPE", None),
        getattr(errno, "ECONNRESET", None),
        getattr(errno, "ECONNABORTED", None),
        getattr(errno, "ESHUTDOWN", None),
    )
    if code is not None
)


def is_client_disconnect(exc: BaseException) -> bool:
    """Return True if ``exc`` indicates the HTTP peer closed the socket mid-response."""
    if isinstance(exc, (BrokenPipeError, ConnectionResetError, ConnectionAbortedError)):
        return True
    if isinstance(exc, OSError) and exc.errno in _DISCONNECT_ERRNOS:
        return True
    return False


class _MapsDeliveryRequestHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "maps-delivery"
    sys_version = ""

    def setup(self) -> None:
        super().setup()
        timeout = getattr(self.server, "socket_timeout", 30.0)
        self.request.settimeout(timeout)

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
        # Suppress default unredacted stderr logging; structured JSON events are emitted via app.logger.
        return

    def _dispatch(self) -> None:
        server: MapsDeliveryHTTPServer = self.server  # type: ignore[assignment]
        app = server.app
        started = time.monotonic()
        raw_headers = list(self.headers.items())
        response = app.handle_request(self.command, self.path, raw_headers)
        bytes_sent = 0
        disconnected = False

        try:
            self.send_response(response.status)
            for name, value in response.headers:
                self.send_header(name, value)
            self.send_header("Connection", "close")
            self.end_headers()
            self.close_connection = True

            if response.stream is not None:
                for chunk in response.stream:
                    if not chunk:
                        continue
                    self.wfile.write(chunk)
                    bytes_sent += len(chunk)
            elif response.body_bytes:
                self.wfile.write(response.body_bytes)
                bytes_sent = len(response.body_bytes)
        except BaseException as exc:
            if is_client_disconnect(exc):
                disconnected = True
                self.close_connection = True
                app.metrics.record_client_disconnect()
                app.log_event(
                    logging.DEBUG,
                    "client_disconnect",
                    method=self.command,
                    path=self.path.partition("?")[0],
                    status=response.status,
                    bytes_sent=bytes_sent,
                )
            elif isinstance(exc, (TimeoutError, socket.timeout)):
                disconnected = True
                self.close_connection = True
                app.log_event(
                    logging.DEBUG,
                    "client_timeout",
                    method=self.command,
                    path=self.path.partition("?")[0],
                    status=response.status,
                    bytes_sent=bytes_sent,
                )
            else:
                self.close_connection = True
                app.log_event(
                    logging.ERROR,
                    "response_stream_error",
                    method=self.command,
                    path=self.path.partition("?")[0],
                    status=response.status,
                    error=redact_secrets(str(exc)),
                )
                raise
        finally:
            response.close()

        app.metrics.record_request(response.status)
        app.metrics.record_wire_bytes(bytes_sent)
        if not disconnected:
            elapsed_ms = round((time.monotonic() - started) * 1000.0, 2)
            app.log_event(
                logging.INFO,
                "http_request",
                method=self.command,
                path=self.path.partition("?")[0],
                status=response.status,
                bytes_sent=bytes_sent,
                elapsed_ms=elapsed_ms,
            )

    def do_GET(self) -> None:
        self._dispatch()

    def do_HEAD(self) -> None:
        self._dispatch()

    def do_OPTIONS(self) -> None:
        self._dispatch()

    def do_POST(self) -> None:
        self._dispatch()

    def do_PUT(self) -> None:
        self._dispatch()

    def do_DELETE(self) -> None:
        self._dispatch()

    def do_PATCH(self) -> None:
        self._dispatch()

    def do_TRACE(self) -> None:
        self._dispatch()

    def __getattr__(self, name: str) -> Callable[[], None]:
        if name.startswith("do_"):
            return self._dispatch
        raise AttributeError(f"{type(self).__name__!r} object has no attribute {name!r}")


class MapsDeliveryHTTPServer(ThreadingHTTPServer):
    """Multi-threaded HTTP/1.1 delivery server with socket timeouts and deterministic shutdown."""

    allow_reuse_address = True
    daemon_threads = True
    request_queue_size = 64

    def __init__(
        self,
        app: MapsDeliveryApp,
        *,
        host: str | None = None,
        port: int | None = None,
    ) -> None:
        self.app = app
        self.socket_timeout = app.config.socket_timeout_seconds
        bind_host = app.config.host if host is None else host
        bind_port = app.config.port if port is None else port
        super().__init__((bind_host, bind_port), _MapsDeliveryRequestHandler)

    @property
    def bound_host(self) -> str:
        return str(self.server_address[0])

    @property
    def bound_port(self) -> int:
        return int(self.server_address[1])

    @property
    def base_url(self) -> str:
        host = "127.0.0.1" if self.bound_host in ("0.0.0.0", "") else self.bound_host
        return f"http://{host}:{self.bound_port}"


def create_server(
    app: MapsDeliveryApp,
    *,
    host: str | None = None,
    port: int | None = None,
) -> MapsDeliveryHTTPServer:
    """Create a configured MapsDeliveryHTTPServer bound to ``host:port``."""
    return MapsDeliveryHTTPServer(app, host=host, port=port)


def serve_forever_with_signals(
    server: MapsDeliveryHTTPServer,
    *,
    poll_interval: float = 0.2,
) -> None:
    """Run ``server.serve_forever()`` with deadlock-free SIGTERM/SIGINT shutdown handling."""
    shutdown_triggered = threading.Event()

    def _request_shutdown(signum: int, _frame: Any) -> None:
        if not shutdown_triggered.is_set():
            shutdown_triggered.set()
            server.app.log_event(
                logging.INFO,
                "server_shutdown_signal",
                signal=signum,
            )
            # Never call server.shutdown() directly on the main thread inside a signal handler
            # because serve_forever() is paused on the main thread and would deadlock.
            threading.Thread(
                target=server.shutdown,
                name="maps-delivery-shutdown",
                daemon=True,
            ).start()

    prev_handlers: dict[int, Any] = {}
    in_main_thread = threading.current_thread() is threading.main_thread()
    if in_main_thread:
        for sig in (signal.SIGTERM, signal.SIGINT):
            prev_handlers[sig] = signal.getsignal(sig)
            signal.signal(sig, _request_shutdown)

    try:
        server.app.log_event(
            logging.INFO,
            "server_listening",
            host=server.bound_host,
            port=server.bound_port,
            env=server.app.config.env,
        )
        server.serve_forever(poll_interval=poll_interval)
    finally:
        server.server_close()
        if in_main_thread:
            for sig, prev in prev_handlers.items():
                signal.signal(sig, prev)
