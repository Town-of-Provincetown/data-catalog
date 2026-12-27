"""Bounded, cached reads of the public services the catalog already approves."""
from __future__ import annotations

from collections import OrderedDict
from hashlib import sha256
import json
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
    """Small time-limited cache. It keeps parsed results so repeat questions cost nothing upstream."""

    def __init__(self, size: int = 128) -> None:
        self._size = size
        self._items: OrderedDict[str, tuple[float, Any]] = OrderedDict()
        self._lock = threading.Lock()

    def get(self, key: str, ttl: float, load: Callable[[], Any]) -> Any:
        now = time.monotonic()
        with self._lock:
            item = self._items.get(key)
            if item and item[0] > now:
                self._items.move_to_end(key)
                return item[1]
        value = load()
        with self._lock:
            self._items[key] = (now + ttl, value)
            self._items.move_to_end(key)
            while len(self._items) > self._size:
                self._items.popitem(last=False)
        return value

    def clear(self) -> None:
        with self._lock:
            self._items.clear()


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
