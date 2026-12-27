"""HTTP server entrypoint (`python -B -m observations.api.server`) for V4 Railway deployment (#144, #139)."""

from __future__ import annotations

import os
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

from observations.storage import MemoryObservationArchiveStore, PostgresObservationStore
from observations.water_forecast.api import WaterForecastAPI
from observations.water_forecast.store import ForecastRunStore

from .app import ObservationAPI, build_default_api


def create_http_server(
    api: ObservationAPI,
    *,
    host: str = "0.0.0.0",
    port: int = 8080,
) -> ThreadingHTTPServer:
    class RequestHandler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def _dispatch(self, method: str) -> None:
            path, _, qs = self.path.partition("?")
            forwarded = self.headers.get("X-Forwarded-For", "").split(",")[0].strip()
            client_ip = forwarded or (self.client_address[0] if self.client_address else "client")
            status, headers, body = api.handle_request(
                method,
                path,
                query_string=qs,
                client_ip=client_ip,
            )
            self.send_response(status)
            for k, v in headers.items():
                self.send_header(k, v)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            if method != "HEAD":
                self.wfile.write(body)

        def do_GET(self) -> None:
            self._dispatch("GET")

        def do_HEAD(self) -> None:
            self._dispatch("HEAD")

        def do_POST(self) -> None:
            self._dispatch("POST")

        def log_message(self, format: str, *args: Any) -> None:
            # Suppress unredacted stdlib logging; api.audit_log holds redacted events
            return

    return ThreadingHTTPServer((host, port), RequestHandler)


def build_store_from_env() -> Any:
    dsn = os.environ.get("OBS_DB_READ_URL") or os.environ.get("OBS_DB_MIGRATE_URL")
    env_mode = os.environ.get("OBS_ENV", "development").lower()
    store_mode = "live" if env_mode == "production" else "test"
    if dsn:
        return PostgresObservationStore(dsn, mode=store_mode)
    return MemoryObservationArchiveStore(mode=store_mode)


def build_water_forecast_from_env() -> WaterForecastAPI | None:
    dsn = os.environ.get("OBS_DB_READ_URL") or os.environ.get("OBS_DB_MIGRATE_URL")
    if not dsn or os.environ.get("OBS_ENABLE_NWPS", "false").lower() != "true":
        return None
    return WaterForecastAPI(ForecastRunStore(dsn))


def main() -> int:
    port = int(os.environ.get("PORT", "8080"))
    host = os.environ.get("OBS_API_HOST", "0.0.0.0")
    enable_usgs = os.environ.get("OBS_ENABLE_USGS", "true").lower() == "true"
    enable_wl = os.environ.get("OBS_ENABLE_WEATHERLINK", "false").lower() == "true"
    store = build_store_from_env()
    api = build_default_api(
        store,
        allow_synthetic=(os.environ.get("OBS_ENV", "development").lower() != "production"),
        enable_usgs=enable_usgs,
        enable_weatherlink=enable_wl,
        water_forecast=build_water_forecast_from_env(),
    )
    server = create_http_server(api, host=host, port=port)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
