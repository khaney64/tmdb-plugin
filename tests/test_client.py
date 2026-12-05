import json
import sys
import urllib.error
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from client import TmdbClient, TmdbError, TtlCache  # noqa: E402

TOKEN = "secret-token-value"


class Transport:
    def __init__(self, *responses):
        self.responses = list(responses)
        self.calls = []

    def __call__(self, url, headers, timeout):
        self.calls.append((url, headers))
        response = self.responses.pop(0)
        if isinstance(response, Exception):
            raise response
        status, body, *rest = response
        return status, (rest[0] if rest else {}), json.dumps(body).encode()


def query(url):
    return {k: v[0] for k, v in parse_qs(urlsplit(url).query).items()}


def test_sends_the_token_as_a_bearer_header_and_never_in_the_url():
    transport = Transport((200, {"results": []}))
    TmdbClient(TOKEN, transport=transport).get("/search/person", {"query": "Tom Hanks"})
    url, headers = transport.calls[0]
    assert headers["Authorization"] == f"Bearer {TOKEN}"
    assert TOKEN not in url
    assert url.startswith("https://api.themoviedb.org/3/search/person?")


def test_encodes_booleans_keeps_dotted_names_and_drops_empty_values():
    transport = Transport((200, {}))
    TmdbClient(TOKEN, transport=transport).get("/discover/movie", {
        "include_adult": False, "primary_release_date.gte": "2015-01-01", "with_cast": "31|5344",
        "certification": None, "with_genres": ""})
    assert query(transport.calls[0][0]) == {
        "include_adult": "false", "primary_release_date.gte": "2015-01-01", "with_cast": "31|5344"}


def test_retries_429_using_retry_after():
    sleeps = []
    transport = Transport((429, {"status_message": "slow down"}, {"Retry-After": "2"}), (200, {"ok": 1}))
    data = TmdbClient(TOKEN, transport=transport, sleep=sleeps.append).get("/movie/550")
    assert data == {"ok": 1}
    assert sleeps == [2.0]


def test_gives_up_after_repeated_429():
    transport = Transport(*[(429, {"status_message": "slow down"})] * 3)
    with pytest.raises(TmdbError) as ex:
        TmdbClient(TOKEN, transport=transport, sleep=lambda s: None).get("/movie/550")
    assert ex.value.status == 429
    assert len(transport.calls) == 3


def test_reports_tmdb_status_message_without_the_token():
    transport = Transport((401, {"status_code": 7, "status_message": "Invalid API key"}))
    with pytest.raises(TmdbError) as ex:
        TmdbClient(TOKEN, transport=transport).get("/movie/550")
    assert str(ex.value) == "TMDB error 401: Invalid API key"
    assert TOKEN not in str(ex.value)


def test_network_failure_becomes_tmdb_error():
    transport = Transport(urllib.error.URLError("no route"))
    with pytest.raises(TmdbError, match="no route"):
        TmdbClient(TOKEN, transport=transport).get("/movie/550")


def test_caches_only_when_a_ttl_is_given():
    transport = Transport((200, {"n": 1}), (200, {"n": 2}), (200, {"n": 3}))
    client = TmdbClient(TOKEN, transport=transport, cache=TtlCache())
    assert client.get("/genre/movie/list", ttl=60) == {"n": 1}
    assert client.get("/genre/movie/list", ttl=60) == {"n": 1}
    assert client.get("/genre/movie/list") == {"n": 2}
    assert len(transport.calls) == 2


def test_cache_entries_expire():
    now = [0.0]
    cache = TtlCache(clock=lambda: now[0])
    cache.set("k", "v", ttl=10)
    assert cache.get("k") == "v"
    now[0] = 11
    assert cache.get("k") is None
