"""Minimal TMDB v3 client on the standard library (no third-party dependencies).

Authenticates with the API Read Access Token as a Bearer header, so the credential never appears in
a URL, a log line or an error message. Retries HTTP 429 a couple of times, honouring Retry-After.
"""

from __future__ import annotations

import json
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

API_BASE = "https://api.themoviedb.org/3"
IMAGE_BASE = "https://image.tmdb.org/t/p/"
DEFAULT_TIMEOUT_SECONDS = 15
MAX_RETRIES = 2
DEFAULT_RETRY_SECONDS = 1.0
MAX_RETRY_SECONDS = 5.0
USER_AGENT = "hermes-tmdb-plugin/0.1"


class TmdbError(Exception):
    def __init__(self, message: str, status: int | None = None):
        super().__init__(message)
        self.status = status


def http_get(url: str, headers: dict, timeout: float) -> tuple[int, dict, bytes]:
    request = urllib.request.Request(url, headers=headers)
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return response.status, dict(response.headers), response.read()
    except urllib.error.HTTPError as ex:
        return ex.code, dict(ex.headers or {}), ex.read()


class TtlCache:
    """Thread-safe in-memory cache; the Hermes gateway is long-lived, so lookups survive across turns."""

    def __init__(self, clock=time.monotonic, max_entries: int = 2000):
        self._clock = clock
        self._max_entries = max_entries
        self._entries: dict[str, tuple[float, object]] = {}
        self._lock = threading.Lock()

    def get(self, key: str):
        with self._lock:
            entry = self._entries.get(key)
            if entry is None:
                return None
            expires, value = entry
            if expires < self._clock():
                del self._entries[key]
                return None
            return value

    def set(self, key: str, value, ttl: float) -> None:
        with self._lock:
            if len(self._entries) >= self._max_entries:
                self._entries.clear()
            self._entries[key] = (self._clock() + ttl, value)


def _encode(value) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    return str(value)


def _retry_seconds(headers: dict) -> float:
    for name, value in headers.items():
        if name.lower() == "retry-after":
            try:
                return min(max(float(value), 0.0), MAX_RETRY_SECONDS)
            except (TypeError, ValueError):
                break
    return DEFAULT_RETRY_SECONDS


def _error_message(status: int, body: bytes) -> str:
    try:
        detail = json.loads(body).get("status_message")
    except (ValueError, AttributeError):
        detail = None
    return f"TMDB error {status}: {detail or 'request failed'}"


class TmdbClient:
    def __init__(self, token: str, *, cache: TtlCache | None = None, transport=http_get,
                 sleep=time.sleep, timeout: float = DEFAULT_TIMEOUT_SECONDS):
        self._token = token
        self._cache = cache
        self._transport = transport
        self._sleep = sleep
        self._timeout = timeout

    def get(self, path: str, params: dict | None = None, ttl: float | None = None) -> dict:
        """GET ``path`` (e.g. ``/discover/movie``). ``params`` may use TMDB's dotted names such as
        ``primary_release_date.gte``; None and empty values are dropped. ``ttl`` caches the result."""
        query = {k: _encode(v) for k, v in (params or {}).items() if v is not None and v != ""}
        url = API_BASE + path
        if query:
            url += "?" + urllib.parse.urlencode(sorted(query.items()))
        if ttl and self._cache is not None:
            cached = self._cache.get(url)
            if cached is not None:
                return cached
        headers = {"Authorization": f"Bearer {self._token}", "Accept": "application/json",
                   "User-Agent": USER_AGENT}
        for attempt in range(MAX_RETRIES + 1):
            try:
                status, response_headers, body = self._transport(url, headers, self._timeout)
            except (urllib.error.URLError, OSError) as ex:
                raise TmdbError(f"TMDB request failed: {getattr(ex, 'reason', ex)}") from None
            if status == 429 and attempt < MAX_RETRIES:
                self._sleep(_retry_seconds(response_headers))
                continue
            break
        if status >= 400:
            raise TmdbError(_error_message(status, body), status)
        try:
            data = json.loads(body)
        except ValueError:
            raise TmdbError("TMDB returned a response that is not JSON", status) from None
        if ttl and self._cache is not None:
            self._cache.set(url, data, ttl)
        return data
