"""CLI entrypoint for the read-only V5 map HTTP Range & CORS delivery service (`python -B -m maps.server`)."""

from __future__ import annotations

import logging
import sys

from maps.server.app import MapsDeliveryApp
from maps.server.config import DeliveryConfig, build_published_store_from_env
from maps.server.http_server import create_server, serve_forever_with_signals
from maps.storage.errors import StorageError, redact_secrets


def _configure_logging() -> logging.Logger:
    logger = logging.getLogger("maps.delivery")
    if not logger.handlers:
        handler = logging.StreamHandler(sys.stdout)
        handler.setFormatter(logging.Formatter("%(message)s"))
        logger.addHandler(handler)
    logger.setLevel(logging.INFO)
    logger.propagate = False
    return logger


def main() -> int:
    logger = _configure_logging()
    try:
        config = DeliveryConfig.from_env()
        store = build_published_store_from_env(config)
        app = MapsDeliveryApp(store, config, logger=logger)
        server = create_server(app)
    except StorageError as exc:
        print(
            f"maps-delivery configuration error: {redact_secrets(str(exc))}",
            file=sys.stderr,
        )
        return 2
    serve_forever_with_signals(server)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
