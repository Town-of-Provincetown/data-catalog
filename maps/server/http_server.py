"""Hardened ThreadingHTTPServer with 64 KiB streaming, client-disconnect handling, and graceful SIGTERM."""

from __future__ import annotations

import errno
import json
import logging
import re
import signal
import socket
import threading
import time
from collections.abc import Callable
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

from maps.server.app import SECURITY_HEADERS, MapsDeliveryApp
from maps.storage.errors import redact_secrets

_HTTP_VERSION_RE = re.compile(r"\AHTTP/([0-9])\.([0-9])\Z", re.ASCII)

_PARSER_ERROR_SLUGS: dict[int, str] = {
    400: "bad_request",
    414: "uri_too_long",
    431: "header_fields_too_large",
    501: "not_implemented",
    505: "http_version_not_supported",
}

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

    def handle_expect_100(self) -> bool:
        # Read-only service never accepts request bodies; suppress premature
        # HTTP/1.1 100 Continue frames before _dispatch() enforces method/path
        # checks (RFC 9110 §10.1.1).
        return True

    def parse_request(self) -> bool:
        self.raw_target = ""
        decoded_line = str(self.raw_requestline, "iso-8859-1")

        def _reject(status: HTTPStatus, line_for_state: str) -> bool:
            self.command = None
            self.requestline = line_for_state
            self.close_connection = True
            self.send_error(status)
            return False

        # Strip at most one trailing CRLF or LF (RFC 9112 §2.2); never use
        # .rstrip("\r\n"), which silently hides trailing bare CRs (\r\r\n).
        if decoded_line.endswith("\r\n"):
            raw_line = decoded_line[:-2]
        elif decoded_line.endswith("\n"):
            raw_line = decoded_line[:-1]
        else:
            return _reject(HTTPStatus.BAD_REQUEST, decoded_line)

        # Reject empty lines, bare CR/LF, and any non-SP whitespace (\t, \x0b,
        # \x0c, \x1c-\x1f, \x85, \xa0) before splitting (RFC 9112 §3 / §2.2).
        if not raw_line or any(ch != " " and ch.isspace() for ch in raw_line):
            return _reject(HTTPStatus.BAD_REQUEST, raw_line)

        # Strict RFC 9112 §3 single-SP framing: method SP request-target SP HTTP-version.
        sp_parts = raw_line.split(" ")
        if len(sp_parts) != 3 or not all(sp_parts):
            return _reject(HTTPStatus.BAD_REQUEST, raw_line)

        # Strict RFC 9112 §2.3 ABNF: HTTP-version = "HTTP/" DIGIT "." DIGIT.
        version_match = _HTTP_VERSION_RE.fullmatch(sp_parts[2])
        if version_match is None:
            return _reject(HTTPStatus.BAD_REQUEST, raw_line)
        if int(version_match.group(1)) != 1:
            return _reject(HTTPStatus.HTTP_VERSION_NOT_SUPPORTED, raw_line)

        if not super().parse_request():
            return False
        if self.request_version == "HTTP/0.9":
            self.close_connection = True
            self.send_error(HTTPStatus.HTTP_VERSION_NOT_SUPPORTED)
            return False
        # Preserve the exact SP-delimited unnormalized request-target before
        # CPython's gh-87389 leading '//' reduction mutates self.path.
        self.raw_target = sp_parts[1]
        return True

    def send_error(
        self,
        code: int,
        message: str | None = None,
        explain: str | None = None,
    ) -> None:
        status_code = int(code)
        reason = self.responses.get(status_code, ("Error", ""))[0]
        error_slug = _PARSER_ERROR_SLUGS.get(status_code, f"http_error_{status_code}")
        body = json.dumps(
            {"error": error_slug}, sort_keys=True, separators=(",", ":")
        ).encode("utf-8")

        # Always emit an HTTP/1.1 status line and full security headers even if
        # parse_request() failed while self.request_version was still "HTTP/0.9" or "".
        self.request_version = self.protocol_version
        self.close_connection = True

        server = getattr(self, "server", None)
        app = getattr(server, "app", None)
        cors_headers = (
            app.cors.response_headers(None, forbidden=True)
            if app is not None
            else [("Vary", "Origin")]
        )

        omit_body = status_code < 200 or status_code in (204, 205, 304)
        bytes_sent = 0
        try:
            self.send_response(status_code, reason)
            if not omit_body:
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            for name, value in SECURITY_HEADERS:
                self.send_header(name, value)
            for name, value in cors_headers:
                self.send_header(name, value)
            self.send_header("Connection", "close")
            self.end_headers()
            if not omit_body and self.command != "HEAD":
                self.wfile.write(body)
                bytes_sent = len(body)
            self.wfile.flush()
        except BaseException as exc:
            if is_client_disconnect(exc) or isinstance(exc, (TimeoutError, socket.timeout)):
                self.close_connection = True
                if app is not None and is_client_disconnect(exc):
                    app.metrics.record_client_disconnect()
                return
            raise

        if app is not None:
            app.metrics.record_request(status_code)
            app.metrics.record_wire_bytes(bytes_sent)
            app.log_event(
                logging.INFO,
                "http_parse_error",
                status=status_code,
                error=error_slug,
            )

    def _dispatch(self) -> None:
        server: MapsDeliveryHTTPServer = self.server  # type: ignore[assignment]
        app = server.app
        started = time.monotonic()
        raw_headers = list(self.headers.items())
        raw_target = getattr(self, "raw_target", self.path)
        response = app.handle_request(self.command, raw_target, raw_headers)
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
                    path=raw_target.partition("?")[0],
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
                    path=raw_target.partition("?")[0],
                    status=response.status,
                    bytes_sent=bytes_sent,
                )
            else:
                self.close_connection = True
                app.log_event(
                    logging.ERROR,
                    "response_stream_error",
                    method=self.command,
                    path=raw_target.partition("?")[0],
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
                path=raw_target.partition("?")[0],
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

    def _shutdown_worker(signum: int) -> None:
        try:
            server.app.log_event(
                logging.INFO,
                "server_shutdown_signal",
                signal=signum,
            )
        finally:
            server.shutdown()

    def _request_shutdown(signum: int, _frame: Any) -> None:
        if not shutdown_triggered.is_set():
            shutdown_triggered.set()
            # Never call server.shutdown() or stdio logging directly inside a signal handler
            # because serve_forever() is paused on the main thread (deadlock / stdio reentrancy).
            threading.Thread(
                target=_shutdown_worker,
                args=(signum,),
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
