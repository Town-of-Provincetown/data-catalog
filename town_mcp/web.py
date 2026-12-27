"""Bounded, cached reads of the public services the catalog already approves."""
from __future__ import annotations

from collections import OrderedDict
from concurrent.futures import Future
from hashlib import sha256
import json
import pickle
import threading
import time
from typing import Any, Callable
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from mcp.server.mcpserver.exceptions import ToolError

MAX_BYTES = 32 * 1024 * 1024
TIMEOUT = 25


def download(url: str) -> bytes:
    request = Request(url, headers={"User-Agent": "provincetown-data-catalog-mcp", "Accept": "*/*"})
    host = url.split("/")[2]
    try:
        with urlopen(request, timeout=TIMEOUT) as response:
            data = response.read(MAX_BYTES + 1)
    except HTTPError as error:
        if error.code == 404:
            raise ToolError(f"{host} has no data at this address (404).") from error
        if error.code == 429:
            raise ToolError(f"{host} is limiting requests. Wait a few minutes and try again.") from error
        raise ToolError(f"{host} answered with error {error.code}. Try again later.") from error
    except (URLError, TimeoutError, OSError) as error:
        raise ToolError(f"{host} did not answer. Try again later.") from error
    if len(data) > MAX_BYTES:
        raise ToolError(f"{host} returned too much data. Ask for a shorter period.")
    return data


class Cache:
    """Small time-limited cache. It keeps parsed results so repeat questions cost nothing upstream.

    The server has 512 MB. Parsed data takes about six times its pickled size, so `max_bytes` holds the cache
    near 100 MB. `loads` limits how many answers are fetched and parsed at once, for the same reason."""

    def __init__(self, max_bytes: int = 16_000_000, loads: int = 4, wait: float = 20) -> None:
        self._max_bytes, self._wait = max_bytes, wait
        self._items: OrderedDict[str, tuple[float, int, Any]] = OrderedDict()
        self._bytes = 0
        self._loading: dict[str, Future] = {}
        self._slots = threading.BoundedSemaphore(loads)
        self._lock = threading.Lock()

    def get(self, key: str, ttl: float, load: Callable[[], Any]) -> Any:
        with self._lock:
            item = self._items.get(key)
            if item and item[0] > time.monotonic():
                self._items.move_to_end(key)
                return item[2]
            pending = self._loading.get(key)
            if not pending:
                mine = self._loading[key] = Future()
        if pending:
            return pending.result()  # Someone else is already fetching this, so share the answer or the error.
        try:
            value = self._load(load)
            self._keep(key, ttl, value)
        except BaseException as error:
            mine.set_exception(error)
            raise
        else:
            mine.set_result(value)
            return value
        finally:
            with self._lock:
                del self._loading[key]

    def _load(self, load: Callable[[], Any]) -> Any:
        if not self._slots.acquire(timeout=self._wait):
            raise ToolError("The server is busy. Try again in a minute.")
        try:
            return load()
        finally:
            self._slots.release()

    def _keep(self, key: str, ttl: float, value: Any) -> None:
        size = len(pickle.dumps(value))
        with self._lock:
            self._drop(key)
            if size > self._max_bytes:
                return
            self._items[key] = (time.monotonic() + ttl, size, value)
            self._bytes += size
            while self._bytes > self._max_bytes:
                self._drop(next(iter(self._items)))

    def _drop(self, key: str) -> None:
        if key in self._items:
            self._bytes -= self._items.pop(key)[1]

    def clear(self) -> None:
        with self._lock:
            self._items.clear()
            self._bytes = 0


cache = Cache()


def read_json(url: str, ttl: float = 300) -> Any:
    return cache.get(url, ttl, lambda: json.loads(download(url)))


def read_verified(url: str, digest: str) -> Any:
    """Read an immutable archive object and check it against its published SHA-256."""
    def load() -> Any:
        data = download(url)
        if sha256(data).hexdigest() != digest:
            raise ToolError("An archived forecast file failed its integrity check, so it was not used.")
        return json.loads(data)

    return cache.get(url, 86400, load)
