"""Unit tests for parser.py: helpers, row mappers and the CSV pipeline."""

import asyncio
import json
from base64 import b32encode
from types import SimpleNamespace
from typing import Any

import httpx2
import pytest

from torrent_search.wrapper import parser

MAGNET_40 = f"magnet:?xt=urn:btih:{'a' * 40}&dn=x"


class _FakeResponse:
    def __init__(self, content: bytes, encoding: str | None = "utf-8") -> None:
        self.content = content
        self.encoding = encoding
        self.status_code = 200
        self.headers: dict[str, str] = {}

    def raise_for_status(self) -> None:
        return None

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args: object) -> None:
        return None

    async def aiter_bytes(self):
        yield self.content


class _StatusResponse(_FakeResponse):
    def __init__(self, status_code: int, headers: dict[str, str] | None = None) -> None:
        super().__init__(b"")
        self.status_code = status_code
        self.headers = headers or {}

    def raise_for_status(self) -> None:
        if self.status_code >= 400:
            request = httpx2.Request("GET", "http://x")
            raise httpx2.HTTPStatusError(
                f"HTTP {self.status_code}",
                request=request,
                response=httpx2.Response(self.status_code, request=request),
            )


def _extract(source: str, out: str) -> list[Any]:
    return parser.extract_torrents([f"SOURCE -> {source}\n{out}"])


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def test_merge_trackers() -> None:
    merged = parser._merge_trackers(
        "# comment\nudp://tracker.remote.example:1337/announce\n\n"
        "udp://\nhttp://:80/announce\nudp://tracker:bad/announce\njavascript:alert(1)\n"
        "udp://tracker.opentrackr.org:1337/announce\nudp://tracker.remote.example:1337/announce\n"
    )
    assert merged[0] == "udp://tracker.opentrackr.org:1337/announce"  # base first
    assert "udp://tracker.remote.example:1337/announce" in merged
    assert len(merged) == len(set(merged))  # deduplicated
    assert "#" not in "".join(merged)
    assert "javascript:" not in merged
    assert "udp://" not in merged


@pytest.mark.asyncio
async def test_ensure_trackers_enriches(monkeypatch: Any) -> None:
    remote = "udp://tracker.remote.example:1337/announce\n"
    monkeypatch.setattr(parser, "_get_text", _fake(remote))
    await parser.ensure_trackers()
    assert "udp://tracker.remote.example:1337/announce" in parser._trackers
    assert parser._trackers_loaded


@pytest.mark.asyncio
async def test_ensure_trackers_falls_back_on_failure(monkeypatch: Any) -> None:
    async def boom(_url: str, _params: Any = None) -> str:
        raise RuntimeError("network down")

    monkeypatch.setattr(parser, "_get_text", boom)
    await parser.ensure_trackers()
    assert parser._trackers == parser.TRACKERS
    assert parser._trackers_loaded  # only tried once per process


@pytest.mark.asyncio
async def test_ensure_trackers_timeout_uses_static_list(monkeypatch: Any) -> None:
    async def slow(_url: str, params: dict[str, str] | None = None) -> str:
        await asyncio.sleep(1)
        return ""

    monkeypatch.setattr(parser, "_get_text", slow)
    monkeypatch.setattr(parser, "TRACKER_TIMEOUT", 0.01)
    monkeypatch.setattr(parser, "_trackers_loaded", False)
    monkeypatch.setattr(parser, "_trackers", list(parser.TRACKERS))
    await parser.ensure_trackers()
    assert parser._trackers == parser.TRACKERS
    assert parser._trackers_loaded


@pytest.mark.asyncio
async def test_ensure_trackers_idempotent_after_load(monkeypatch: Any) -> None:
    calls: list[str] = []

    async def spy(_url: str, _params: Any = None) -> str:
        calls.append(_url)
        return "udp://tracker.remote.example:1337/announce\n"

    monkeypatch.setattr(parser, "_get_text", spy)
    parser._trackers_loaded = True
    await parser.ensure_trackers()
    await parser.ensure_trackers()
    assert calls == []  # already loaded, no fetch


def test_get_client_reuses_instance() -> None:
    parser._client = None
    first = parser._get_client()
    second = parser._get_client()
    assert first is second
    assert isinstance(first, httpx2.AsyncClient)
    parser._client = None


@pytest.mark.asyncio
async def test_aclose_client_closes_and_resets() -> None:
    parser._client = None
    client = parser._get_client()
    await parser.aclose_client()
    assert parser._client is None
    assert client.is_closed
    await parser.aclose_client()  # idempotent when nothing is open


@pytest.mark.asyncio
async def test_get_text_and_get_json(monkeypatch: Any) -> None:
    def fake_stream(
        method: str, url: str, params: dict[str, str] | None = None
    ) -> _FakeResponse:
        return _FakeResponse(b'{"ok": 1}')

    monkeypatch.setattr(
        parser, "_get_client", lambda: SimpleNamespace(stream=fake_stream)
    )
    assert await parser._get_text("http://x") == '{"ok": 1}'
    assert await parser._get_json("http://x") == {"ok": 1}


@pytest.mark.asyncio
async def test_get_text_retries_transport_errors(monkeypatch: Any) -> None:
    calls: list[str] = []

    def flaky(
        method: str, url: str, params: dict[str, str] | None = None
    ) -> _FakeResponse:
        calls.append(url)
        if len(calls) == 1:
            raise httpx2.ConnectError("reset")
        return _FakeResponse(b"ok")

    monkeypatch.setattr(parser, "_get_client", lambda: SimpleNamespace(stream=flaky))
    monkeypatch.setattr(parser, "RETRY_DELAY", 0)
    assert await parser._get_text("http://x") == "ok"
    assert len(calls) == 2


@pytest.mark.asyncio
async def test_get_text_surfaces_last_transport_error(monkeypatch: Any) -> None:
    calls: list[str] = []

    def always_down(
        method: str, url: str, params: dict[str, str] | None = None
    ) -> _FakeResponse:
        calls.append(url)
        raise httpx2.ConnectError("down")

    monkeypatch.setattr(
        parser, "_get_client", lambda: SimpleNamespace(stream=always_down)
    )
    monkeypatch.setattr(parser, "RETRY_DELAY", 0)
    with pytest.raises(httpx2.ConnectError):
        await parser._get_text("http://x")
    assert len(calls) == 2


@pytest.mark.asyncio
async def test_get_text_does_not_retry_read_timeouts(monkeypatch: Any) -> None:
    calls: list[str] = []

    def timeout(
        method: str, url: str, params: dict[str, str] | None = None
    ) -> _FakeResponse:
        calls.append(url)
        raise httpx2.ReadTimeout("slow")

    monkeypatch.setattr(parser, "_get_client", lambda: SimpleNamespace(stream=timeout))
    with pytest.raises(httpx2.ReadTimeout):
        await parser._get_text("http://x")
    assert len(calls) == 1


@pytest.mark.asyncio
async def test_get_text_retries_retry_status(monkeypatch: Any) -> None:
    responses = iter([_StatusResponse(429, {"retry-after": "0"}), _FakeResponse(b"ok")])
    calls: list[str] = []

    def fake_stream(
        method: str, url: str, params: dict[str, str] | None = None
    ) -> _FakeResponse:
        calls.append(url)
        return next(responses)

    monkeypatch.setattr(
        parser, "_get_client", lambda: SimpleNamespace(stream=fake_stream)
    )
    assert await parser._get_text("http://x") == "ok"
    assert len(calls) == 2


@pytest.mark.asyncio
async def test_get_text_raises_after_repeated_retry_status(monkeypatch: Any) -> None:
    calls: list[str] = []

    def always(
        method: str, url: str, params: dict[str, str] | None = None
    ) -> _FakeResponse:
        calls.append(url)
        return _StatusResponse(503)

    monkeypatch.setattr(parser, "_get_client", lambda: SimpleNamespace(stream=always))
    monkeypatch.setattr(parser, "RETRY_DELAY", 0)
    with pytest.raises(httpx2.HTTPStatusError):
        await parser._get_text("http://x")
    assert len(calls) == 2


def test_retry_after_seconds_parsing() -> None:
    assert parser._retry_after_seconds(None, 0.2) == 0.2
    assert parser._retry_after_seconds("7", 0.2) == 7.0
    assert parser._retry_after_seconds("999", 0.2) == parser.MAX_RETRY_DELAY
    assert (
        parser._retry_after_seconds("Mon, 21 Oct 2099 07:28:00", 0.2)
        == parser.MAX_RETRY_DELAY
    )
    assert parser._retry_after_seconds("Wed, 21 Oct 2015 07:28:00 GMT", 0.2) == 0.0
    assert parser._retry_after_seconds("not a date", 0.2) == 0.2


def test_is_rss() -> None:
    assert parser._is_rss("<rss><channel></channel></rss>")
    assert parser._is_rss("<feed></feed>")
    assert not parser._is_rss("<html>Just a moment...</html>")


@pytest.mark.asyncio
async def test_get_text_rejects_oversized_response(monkeypatch: Any) -> None:
    def huge(
        method: str, url: str, params: dict[str, str] | None = None
    ) -> _FakeResponse:
        return _FakeResponse(b"x" * (parser.MAX_RESPONSE_BYTES + 1))

    monkeypatch.setattr(parser, "_get_client", lambda: SimpleNamespace(stream=huge))
    with pytest.raises(ValueError, match="too large"):
        await parser._get_text("http://x")


@pytest.mark.asyncio
async def test_get_text_stops_reading_at_byte_limit(monkeypatch: Any) -> None:
    class ChunkedResponse(_FakeResponse):
        def __init__(self) -> None:
            super().__init__(b"")
            self.chunks_read = 0

        async def aiter_bytes(self):
            for chunk in (b"1234", b"56", b"789"):
                self.chunks_read += 1
                yield chunk

    response = ChunkedResponse()
    monkeypatch.setattr(parser, "MAX_RESPONSE_BYTES", 4)
    monkeypatch.setattr(
        parser,
        "_get_client",
        lambda: SimpleNamespace(stream=lambda *args, **kwargs: response),
    )
    with pytest.raises(ValueError, match="too large"):
        await parser._get_text("http://x")
    assert response.chunks_read == 2


@pytest.mark.asyncio
async def test_get_text_follows_same_host_redirect(monkeypatch: Any) -> None:
    redirect = _FakeResponse(b"")
    redirect.status_code = 302
    redirect.headers["location"] = "/next"
    responses = iter([redirect, _FakeResponse(b"ok")])
    seen: list[str] = []

    def fake_stream(
        method: str, url: str, params: dict[str, str] | None = None
    ) -> _FakeResponse:
        seen.append(url)
        return next(responses)

    monkeypatch.setattr(
        parser, "_get_client", lambda: SimpleNamespace(stream=fake_stream)
    )
    assert await parser._get_text("https://source.example/start") == "ok"
    assert seen == ["https://source.example/start", "https://source.example/next"]


@pytest.mark.asyncio
async def test_get_text_drops_params_after_redirect(monkeypatch: Any) -> None:
    redirect = _FakeResponse(b"")
    redirect.status_code = 302
    redirect.headers["location"] = "/next?x=1"
    responses = iter([redirect, _FakeResponse(b"ok")])
    calls: list[tuple[str, dict[str, str] | None]] = []

    def fake_stream(
        method: str, url: str, params: dict[str, str] | None = None
    ) -> _FakeResponse:
        calls.append((url, params))
        return next(responses)

    monkeypatch.setattr(
        parser, "_get_client", lambda: SimpleNamespace(stream=fake_stream)
    )
    assert await parser._get_text("https://source.example/start", {"a": "1"}) == "ok"
    assert calls == [
        ("https://source.example/start", {"a": "1"}),
        ("https://source.example/next?x=1", None),
    ]


def test_next_source_url_rejects_port_and_userinfo() -> None:
    with pytest.raises(httpx2.HTTPError, match="unsafe"):
        parser._next_source_url(
            "https://source.example/start", "https://source.example:8443/next"
        )
    with pytest.raises(httpx2.HTTPError, match="unsafe"):
        parser._next_source_url(
            "https://source.example/start", "https://user:pass@source.example/next"
        )


@pytest.mark.asyncio
async def test_get_text_rejects_cross_host_redirect(monkeypatch: Any) -> None:
    redirect = _FakeResponse(b"")
    redirect.status_code = 302
    redirect.headers["location"] = "https://127.0.0.1/internal"
    calls = 0

    def fake_stream(
        method: str, url: str, params: dict[str, str] | None = None
    ) -> _FakeResponse:
        nonlocal calls
        calls += 1
        return redirect

    monkeypatch.setattr(
        parser, "_get_client", lambda: SimpleNamespace(stream=fake_stream)
    )
    with pytest.raises(httpx2.HTTPError, match="unsafe"):
        await parser._get_text("https://source.example/start")
    assert calls == 1


@pytest.mark.asyncio
async def test_get_text_rejects_redirect_without_location(monkeypatch: Any) -> None:
    redirect = _FakeResponse(b"")
    redirect.status_code = 302
    monkeypatch.setattr(
        parser,
        "_get_client",
        lambda: SimpleNamespace(stream=lambda *args, **kwargs: redirect),
    )
    with pytest.raises(httpx2.HTTPError, match="without a location"):
        await parser._get_text("https://source.example/start")


@pytest.mark.asyncio
async def test_get_text_limits_redirect_loop(monkeypatch: Any) -> None:
    redirect = _FakeResponse(b"")
    redirect.status_code = 302
    redirect.headers["location"] = "/next"
    monkeypatch.setattr(parser, "MAX_REDIRECTS", 0)
    monkeypatch.setattr(
        parser,
        "_get_client",
        lambda: SimpleNamespace(stream=lambda *args, **kwargs: redirect),
    )
    with pytest.raises(httpx2.HTTPError, match="too many"):
        await parser._get_text("https://source.example/start")


def test_build_magnet() -> None:
    magnet = parser.build_magnet("a" * 40, "My Torrent & File")
    assert magnet.startswith(f"magnet:?xt=urn:btih:{'a' * 40}&dn=")
    assert "My%20Torrent%20%26%20File" in magnet
    assert "tracker.opentrackr.org" in magnet
    assert parser.build_magnet("not-a-hash", "x") == ""
    assert parser.build_magnet("", "x") == ""


def test_build_magnet_respects_length_limit(monkeypatch: Any) -> None:
    monkeypatch.setattr(parser, "MAX_MAGNET_LENGTH", 100)
    monkeypatch.setattr(parser, "_trackers", ["udp://" + "x" * 200 + ":80/announce"])
    magnet = parser.build_magnet("a" * 40, "x")
    assert len(magnet) <= 100
    assert "&tr=" not in magnet


def test_human_size() -> None:
    assert parser.human_size(0) == "N/A"
    assert parser.human_size(512) == "512 B"
    assert parser.human_size(487900000) == "465.3 MiB"
    assert parser.human_size(150389060754) == "140.1 GiB"
    assert parser.human_size("150389060754") == "140.1 GiB"
    assert parser.human_size("bogus") == "N/A"
    assert parser.human_size(float("nan")) == "N/A"
    assert parser.human_size(float("inf")) == "N/A"
    assert parser.human_size(10**400) == "N/A"
    assert parser.human_size(True) == "N/A"


def test_fmt_date() -> None:
    assert parser.fmt_date(None) == "N/A"
    assert parser.fmt_date(0) == "N/A"
    assert parser.fmt_date(True) == "N/A"
    assert parser.fmt_date(1614202551) == "2021-02-24T21:35:51+00:00"
    assert parser.fmt_date(1614202551000) == "2021-02-24T21:35:51+00:00"
    assert (
        parser.fmt_date("2026-03-02T10:06:49.527547+00:00")
        == "2026-03-02T10:06:49.527547+00:00"
    )
    assert (
        parser.fmt_date("Sat, 08 Aug 2026 18:16:12 +0000")
        == "2026-08-08T18:16:12+00:00"
    )
    assert parser.fmt_date("2026-01-01") == "2026-01-01"
    assert parser.fmt_date("garbage") == "N/A"
    assert parser.fmt_date(10**20) == "N/A"  # out-of-range timestamp
    assert parser.fmt_date(float("nan")) == "N/A"
    assert parser.fmt_date(float("inf")) == "N/A"
    assert parser.fmt_date(10**400) == "N/A"
    assert parser.fmt_date("2026-02-32") == "N/A"
    assert parser.fmt_date("2026-03-02T10:06:49+02:00") == ("2026-03-02T08:06:49+00:00")
    assert parser.fmt_date("2026-03-02T10:06:49") == "2026-03-02T10:06:49+00:00"


def test_rss_field_handles_cdata_and_case() -> None:
    item = "<item><title><![CDATA[My &amp; Title]]></title><nyaa:infoHash>abc</nyaa:infoHash></item>"
    assert parser._rss_field(item, "title") == "My &amp; Title"
    assert parser._rss_field(item, "nyaa:infohash") == "abc"
    assert parser._rss_field(item, "missing") == ""


def test_magnet_from_html_accepts_quotes_and_entities() -> None:
    magnet = f"magnet:?xt=urn:btih:{'a' * 40}&dn=Show&tr=udp%3A%2F%2Ft"
    assert parser._magnet_from_html(f"<a href='{magnet}'>m</a>") == magnet
    assert (
        parser._magnet_from_html(f'<a href="{magnet.replace("&", "&amp;")}">m</a>')
        == magnet
    )
    assert parser._magnet_from_html('<a href="javascript:alert(1)">x</a>') == ""


def test_counters_and_zero_downloads() -> None:
    assert parser._as_int(-5) == 0
    row = parser._row("Name", "Anime", "1 GB", -1, -2, 0, None, MAGNET_40)
    assert row[3:6] == ["0", "0", "0"]


def test_row_sanitizes_semicolons() -> None:
    row = parser._row("Name;With;Semi", "Video", "1 GB", 1, 2, None, None, MAGNET_40)
    assert row[0] == "Name,With,Semi"
    assert row[5] == "N/A"
    assert row[6] == "N/A"
    assert row[3] == "1"
    assert row[4] == "2"
    assert row[8] == ""


def test_row_flattens_newlines_and_protects_url_fields() -> None:
    row = parser._row(
        "Line\nBreak",
        "Cat\tegory",
        "1\nGB",
        True,
        "1,234",
        "5\n0",
        None,
        "magnet:?xt=urn:btih:" + "a" * 40 + "&dn=x;y",
        "https://example.com/a\nb;c",
    )
    assert row[0] == "Line Break"
    assert row[1] == "Cat egory"
    assert row[2] == "1 GB"
    assert row[3] == "1"
    assert row[4] == "1234"
    assert row[5] == "5 0"
    assert row[7].endswith("%3By")
    assert row[8] == "https://example.com/ab%3Bc"


def test_url_helpers_and_query_matching() -> None:
    assert parser._csv_url("https://x/a;b\nc") == "https://x/a%3Bbc"
    assert parser._csv_url("https://x/a\u2028b") == "https://x/ab"
    assert parser._query_tokens("The Matrix 4K") == ["the", "matrix", "4k"]
    assert parser._matches_query("The.Matrix.1999", "the matrix")
    assert not parser._matches_query("Other Movie", "matrix")
    assert parser._matches_query("Anything", "a")  # 1-char tokens are noise


# ---------------------------------------------------------------------------
# HTTP fetch helpers
# ---------------------------------------------------------------------------


def _fake(value: Any) -> Any:
    async def fake_fn(*_args: Any, **_kwargs: Any) -> Any:
        if isinstance(value, Exception):
            raise value
        return value

    return fake_fn


@pytest.mark.asyncio
async def test_first_host_rotation(monkeypatch: Any) -> None:
    calls: list[str] = []

    async def flaky(url: str, params: dict[str, str] | None = None) -> str:
        calls.append(url)
        if "bad1" in url:
            raise httpx2.ConnectError("down")
        return "ok"

    monkeypatch.setattr(parser, "_get_text", flaky)
    assert await parser._first_host(["bad1.example", "good.example"], "/path") == (
        "good.example",
        "ok",
    )
    assert len(calls) == 2


@pytest.mark.asyncio
async def test_first_host_prefers_last_good_host(monkeypatch: Any) -> None:
    calls: list[str] = []
    hosts = ["bad.example", "good.example"]
    parser._last_good_host[tuple(hosts)] = "bad.example"

    async def flaky(url: str, params: dict[str, str] | None = None) -> str:
        calls.append(url)
        if "bad.example" in url:
            raise httpx2.ConnectError("down")
        return "ok"

    monkeypatch.setattr(parser, "_get_text", flaky)
    assert await parser._first_host(hosts, "/path") == ("good.example", "ok")
    assert calls == ["https://bad.example/path", "https://good.example/path"]


@pytest.mark.asyncio
async def test_first_host_all_hosts_fail(monkeypatch: Any) -> None:
    async def flaky(url: str, params: dict[str, str] | None = None) -> str:
        raise httpx2.ConnectError("down")

    monkeypatch.setattr(parser, "_get_text", flaky)
    with pytest.raises(httpx2.HTTPError):
        await parser._first_host(["a.example", "b.example"], "/path")


@pytest.mark.asyncio
async def test_first_host_no_hosts_raises() -> None:
    with pytest.raises(RuntimeError, match="no hosts"):
        await parser._first_host([], "/path")


@pytest.mark.asyncio
async def test_first_host_validator_rotates(monkeypatch: Any) -> None:
    async def flaky(url: str, params: dict[str, str] | None = None) -> str:
        return (
            "<html>challenge</html>"
            if "bad" in url
            else '<table class="table-list"></table>'
        )

    monkeypatch.setattr(parser, "_get_text", flaky)
    host, text = await parser._first_host(
        ["badv.example", "goodv.example"],
        "/path",
        validate=lambda value: "table-list" in value,
    )
    assert host == "goodv.example"
    assert "table-list" in text


@pytest.mark.asyncio
async def test_first_json_skips_invalid_payloads(monkeypatch: Any) -> None:
    calls: list[str] = []
    hosts = ["badjson.example", "goodjson.example"]

    async def flaky(url: str, params: dict[str, str] | None = None) -> str:
        calls.append(url)
        return "<html>challenge</html>" if "badjson" in url else '{"ok": true}'

    monkeypatch.setattr(parser, "_get_text", flaky)
    assert await parser._first_json(hosts, "/api") == {"ok": True}
    assert calls == [
        "https://badjson.example/api",
        "https://goodjson.example/api",
    ]
    assert parser._last_good_host[tuple(hosts)] == "goodjson.example"


@pytest.mark.asyncio
async def test_first_json_all_invalid_raises(monkeypatch: Any) -> None:
    async def invalid(url: str, params: dict[str, str] | None = None) -> str:
        return "not json"

    monkeypatch.setattr(parser, "_get_text", invalid)
    with pytest.raises(ValueError):
        await parser._first_json(["a.example", "b.example"], "/api")


@pytest.mark.asyncio
async def test_first_json_no_hosts_raises() -> None:
    with pytest.raises(RuntimeError, match="no hosts"):
        await parser._first_json([], "/api")


@pytest.mark.asyncio
async def test_gather_pages_keeps_successes_and_raises_only_when_all_fail() -> None:
    async def ok(value: Any) -> Any:
        return value

    async def down() -> Any:
        raise httpx2.ConnectError("down")

    assert await parser._gather_pages([ok(1), down()]) == [1]
    with pytest.raises(httpx2.ConnectError):
        await parser._gather_pages([down(), down()])


# ---------------------------------------------------------------------------
# CSV extraction (extract_torrents)
# ---------------------------------------------------------------------------


def test_extract_torrents_from_csv_text() -> None:
    text = (
        "SOURCE -> apibay.org\n"
        + parser.CSV_HEADER
        + "\n"
        + "Sample Show S01 1080p;Video - Movies;1.2 GB;10;5;100;2026-01-01;magnet:?xt=urn:btih:aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa&dn=x;\n"
        + "Sample Series S01 720p;Video - TV shows;800 MB;3;1;50;2025-06-01;magnet:?xt=urn:btih:ffffffffffffffffffffffffffffffffffffffff&dn=y;"
    )
    torrents = parser.extract_torrents([text])
    assert len(torrents) == 2
    assert torrents[0].filename == "Sample Show S01 1080p"
    assert torrents[0].source == "apibay.org"
    assert torrents[0].seeders == 10
    assert torrents[0].date == "2026-01-01"
    assert (
        torrents[0].magnet_link
        == "magnet:?xt=urn:btih:aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa&dn=x"
    )


def test_extract_torrents_skips_text_without_source_header() -> None:
    assert parser.extract_torrents(["", "junk", "SOURCE -> nyaa.si\n"]) == []


def test_extract_torrents_skips_no_results() -> None:
    torrents = parser.extract_torrents(
        [
            "SOURCE -> eztvx.to\nNo results",
            f"SOURCE -> yts.mx\n{parser.CSV_HEADER}\nx;y;z;1;1;1;d;m",
        ]
    )
    assert len(torrents) == 1


def test_extract_torrents_keeps_rows_mentioning_no_results() -> None:
    """Only the standalone marker skips a source; filenames may contain it."""
    text = (
        "SOURCE -> nyaa.si\n"
        f"{parser.CSV_HEADER}\n"
        "Movie - No results found here;Anime;1 GB;5;1;0;2026-01-01;magnet:?xt=urn:btih:aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa&dn=x"
    )
    torrents = parser.extract_torrents([text])
    assert [t.filename for t in torrents] == ["Movie - No results found here"]


def test_extract_torrents_trims_trailing_empty_values() -> None:
    text = (
        "SOURCE -> nyaa.si\n"
        f"{parser.CSV_HEADER}\n"
        "Name;Anime;1 GB;2;1;50;2026-01-01;magnet:?xt=urn:btih:aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa&dn=x;;"
    )
    torrents = parser.extract_torrents([text])
    assert len(torrents) == 1
    assert torrents[0].filename == "Name"


def test_extract_torrents_coerces_bad_counters_to_zero() -> None:
    text = (
        "SOURCE -> nyaa.si\n"
        f"{parser.CSV_HEADER}\n"
        "Good;Anime;1 GB;2;1;50;2026-01-01;magnet:?xt=urn:btih:aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa&dn=x\n"
        "Bad;Anime;1 GB;not-a-number;1;50;2026-01-01;magnet:?xt=urn:btih:bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb&dn=x"
    )
    torrents = parser.extract_torrents([text])
    assert [t.filename for t in torrents] == ["Good", "Bad"]
    assert torrents[1].seeders == 0


def test_extract_torrents_merges_filename_overflow() -> None:
    # Extra fields beyond the header length are absorbed back into the row
    # (the overflow branch merges the filename parts and zip drops the tail).
    text = (
        "SOURCE -> nyaa.si\n"
        f"{parser.CSV_HEADER}\n"
        "Name;Anime;1 GB;2;1;50;2026-01-01;magnet:?xt=urn:btih:aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa&dn=x;;extra"
    )
    torrents = parser.extract_torrents([text])
    assert len(torrents) == 1
    assert torrents[0].filename == "Name"
    assert (
        torrents[0].magnet_link
        == "magnet:?xt=urn:btih:aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa&dn=x"
    )


# ---------------------------------------------------------------------------
# YTS
# ---------------------------------------------------------------------------


def test_yts_rows() -> None:
    data = {
        "data": {
            "movies": [
                {
                    "title_long": "Sample Show (2008)",
                    "date_uploaded_unix": 1614202551,
                    "torrents": [
                        {
                            "hash": "b" * 40,
                            "quality": "1080p",
                            "type": "webrip",
                            "size_bytes": 1_500_000_000,
                            "seeds": 5,
                            "peers": 2,
                        },
                        {
                            "hash": "c" * 40,
                            "quality": "720p",
                            "type": "bluray",
                            "size_bytes": 800_000_000,
                            "seeds": 1,
                            "peers": 0,
                        },
                    ],
                },
                {
                    "title_long": "No Torrents",
                    "torrents": [
                        {"quality": "1080p", "type": "webrip", "size_bytes": 1},
                        {"hash": "", "quality": "720p", "type": "web", "size_bytes": 1},
                    ],
                },
            ]
        }
    }
    rows = parser.yts_rows(data)
    assert len(rows) == 2
    assert rows[0][0] == "Sample Show (2008) [1080p webrip]"
    assert rows[0][1] == "Video - Movies"
    assert rows[0][6] == "2021-02-24T21:35:51+00:00"
    assert rows[0][7].startswith(f"magnet:?xt=urn:btih:{'b' * 40}")
    assert rows[0][8] == ""


def test_yts_rows_skips_malformed_payloads() -> None:
    assert parser.yts_rows({"data": None}) == []
    assert parser.yts_rows({"data": {"movies": 1}}) == []
    rows = parser.yts_rows(
        {
            "data": {
                "movies": [
                    "junk",
                    {"title": "No Torrents", "torrents": ["junk", {"quality": "720p"}]},
                    {"title": "Bad Torrents", "torrents": 1},
                    {
                        "title": "Good",
                        "torrents": [{"hash": "a" * 40, "quality": "1080p"}],
                    },
                ]
            }
        }
    )
    assert len(rows) == 1
    assert rows[0][0] == "Good [1080p]"


def test_yts_rows_supports_new_schema_dates_and_url() -> None:
    rows = parser.yts_rows(
        {
            "data": {
                "movies": [
                    {
                        "title_long": "New Schema (2026)",
                        "date_uploaded": "2026-12-26T21:35:31.609Z",
                        "url": "https://movies-api.accel.li/movie/new-schema",
                        "torrents": [
                            {
                                "hash": "a" * 40,
                                "quality": "1080p",
                                "type": "web",
                                "size_bytes": 1000,
                            }
                        ],
                    }
                ]
            }
        }
    )
    assert rows[0][6] == "2026-12-26T21:35:31.609000+00:00"
    assert rows[0][8] == "https://movies-api.accel.li/movie/new-schema"
    assert parser.YTS_HOSTS == ["movies-api.accel.li", "yts.pw"]
    assert parser.EZTV_HOSTS == [
        "eztvx.to",
        "eztv1.xyz",
        "eztv.wf",
        "eztv.tf",
        "eztv.yt",
    ]


@pytest.mark.asyncio
async def test_yts_parse(monkeypatch: Any) -> None:
    payload = json.dumps(
        {
            "data": {
                "movies": [
                    {
                        "title": "Test",
                        "torrents": [
                            {
                                "hash": "d" * 40,
                                "quality": "720p",
                                "type": "web",
                                "size_bytes": 1000,
                                "seeds": 3,
                                "peers": 1,
                            }
                        ],
                    }
                ]
            }
        }
    )
    monkeypatch.setattr(parser, "_first_json", _fake(json.loads(payload)))
    out = await parser.yts_parse("test")
    assert out.splitlines()[0] == parser.CSV_HEADER
    assert _extract("yts.mx", out)[0].filename == "Test [720p web]"


@pytest.mark.asyncio
async def test_yts_parse_browse_sets_sort_by(monkeypatch: Any) -> None:
    seen: list[dict[str, str]] = []

    async def spy(
        hosts: list[str], path: str, params: dict[str, str] | None = None
    ) -> Any:
        seen.append(params or {})
        return {"data": {"movies": []}}

    monkeypatch.setattr(parser, "_first_json", spy)
    assert await parser.yts_parse("") == "No results"
    assert [p["sort_by"] for p in seen] == ["date_added", "date_added"]
    assert [p["page"] for p in seen] == ["1", "2"]


@pytest.mark.asyncio
async def test_popular_yts_uses_download_count_sort(monkeypatch: Any) -> None:
    """YTS ignores seeds/peers sorts; download_count is the popular one."""
    seen: list[dict[str, str]] = []

    async def spy(
        hosts: list[str], path: str, params: dict[str, str] | None = None
    ) -> Any:
        seen.append(params or {})
        return {"data": {"movies": []}}

    monkeypatch.setattr(parser, "_first_json", spy)
    assert await parser.POPULAR_SOURCES["yts.mx"](5) == "No results"
    assert all(p["sort_by"] == "download_count" for p in seen)


@pytest.mark.asyncio
async def test_yts_parse_raises_when_all_pages_fail(monkeypatch: Any) -> None:
    async def down(
        hosts: list[str], path: str, params: dict[str, str] | None = None
    ) -> Any:
        raise httpx2.ConnectError("down")

    monkeypatch.setattr(parser, "_first_json", down)
    with pytest.raises(httpx2.ConnectError):
        await parser.yts_parse("show")


@pytest.mark.asyncio
async def test_yts_parse_skips_malformed_pages(monkeypatch: Any) -> None:
    async def spy(
        hosts: list[str], path: str, params: dict[str, str] | None = None
    ) -> Any:
        if params and params.get("page") == "1":
            return ["not a dict"]
        return {"data": None}

    monkeypatch.setattr(parser, "_first_json", spy)
    assert await parser.yts_parse("show") == "No results"


# ---------------------------------------------------------------------------
# apibay
# ---------------------------------------------------------------------------


def test_apibay_rows() -> None:
    items: list[Any] = [
        {"id": "bad", "info_hash": 123},
        {
            "id": "1",
            "info_hash": "d" * 40,
            "name": "Show S01 1080p",
            "category": "205",
            "size": "1500000000",
            "seeders": "100",
            "leechers": "10",
            "added": "1614202551",
        },
        {
            "id": "0",
            "info_hash": "e" * 40,
            "name": "dead",
            "category": "0",
            "size": "0",
            "seeders": "0",
            "leechers": "0",
            "added": "0",
        },
        {
            "id": "2",
            "info_hash": "0" * 40,
            "name": "zero hash",
            "category": "0",
            "size": "0",
            "seeders": "0",
            "leechers": "0",
            "added": "0",
        },
        {
            "id": "3",
            "info_hash": "f" * 40,
            "name": "weird cat",
            "category": "zzz",
            "size": "0",
            "seeders": "0",
            "leechers": "0",
            "added": "0",
        },
        {
            # Precompiled top100 files send ints (both id and category).
            "id": 4,
            "info_hash": "b" * 40,
            "name": "HD show",
            "category": 208,
            "size": "0",
            "seeders": "0",
            "leechers": "0",
            "added": "0",
        },
        {
            "id": 0,
            "info_hash": "c" * 40,
            "name": "int dead",
            "category": 207,
            "size": "0",
            "seeders": "0",
            "leechers": "0",
            "added": "0",
        },
        {
            "id": "5",
            "info_hash": "a" * 40,
            "name": "Album",
            "category": "101",
            "size": "1000",
            "seeders": "1",
            "leechers": "0",
            "added": "0",
        },
        {
            "id": "6",
            "info_hash": "9" * 40,
            "name": "Game",
            "category": 400,
            "size": "1000",
            "seeders": "1",
            "leechers": "0",
            "added": "0",
        },
        "junk",  # type: ignore[list-item]
    ]
    rows = parser.apibay_rows(items)
    assert len(rows) == 5
    assert rows[0][1] == "Video - TV shows"
    assert rows[0][3] == "100"
    assert rows[0][8] == "https://thepiratebay.org/description.php?id=1"
    assert rows[1][1] == "Other"
    assert rows[2][1] == "Video - TV shows HD"
    assert rows[2][8] == "https://thepiratebay.org/description.php?id=4"
    assert rows[3][1] == "Audio - Music"
    assert rows[4][1] == "Games"


def test_apibay_rows_omits_page_url_without_id() -> None:
    rows = parser.apibay_rows(
        [
            {
                "info_hash": "a" * 40,
                "name": "missing id",
                "category": "200",
                "size": "1000",
                "seeders": "1",
                "leechers": "0",
                "added": "0",
            }
        ]
    )
    assert len(rows) == 1
    assert rows[0][8] == ""


@pytest.mark.asyncio
async def test_apibay_parse_search(monkeypatch: Any) -> None:
    payload = json.dumps(
        [
            {
                "id": "1",
                "info_hash": "d" * 40,
                "name": "Show",
                "category": "201",
                "size": "1000",
                "seeders": "1",
                "leechers": "0",
                "added": "0",
            }
        ]
    )
    monkeypatch.setattr(parser, "_get_json", _fake(json.loads(payload)))
    out = await parser.apibay_parse("sample show")
    assert _extract("apibay.org", out)[0].category == "Video - Movies"


@pytest.mark.asyncio
async def test_apibay_parse_raises_when_all_popular_pages_fail(
    monkeypatch: Any,
) -> None:
    async def down(url: str, params: dict[str, str] | None = None) -> Any:
        raise httpx2.ConnectError("down")

    monkeypatch.setattr(parser, "_get_json", down)
    with pytest.raises(httpx2.ConnectError):
        await parser.apibay_parse("")


@pytest.mark.asyncio
async def test_apibay_parse_browse_merges_top100(monkeypatch: Any) -> None:
    movies = json.dumps(
        [
            {
                "id": "1",
                "info_hash": "d" * 40,
                "name": "Movie",
                "category": "207",
                "size": "1000",
                "seeders": "1",
                "leechers": "0",
                "added": "0",
            }
        ]
    )
    tv = json.dumps(
        [
            {
                "id": 2,
                "info_hash": "e" * 40,
                "name": "Show",
                "category": 208,
                "size": "1000",
                "seeders": "2",
                "leechers": "0",
                "added": "0",
            }
        ]
    )

    async def fake_json(url: str, params: dict[str, str] | None = None) -> Any:
        if "207" in url:
            return json.loads(movies)
        if "208" in url:
            return json.loads(tv)
        return []

    monkeypatch.setattr(parser, "_get_json", fake_json)
    out = await parser.apibay_parse("")
    torrents = _extract("apibay.org", out)
    assert len(torrents) == 2
    assert [t.category for t in torrents] == [
        "Video - Movies HD",
        "Video - TV shows HD",
    ]


# ---------------------------------------------------------------------------
# EZTV
# ---------------------------------------------------------------------------


def test_eztv_rows() -> None:
    data = {
        "torrents": [
            {
                "hash": "f" * 40,
                "filename": "Show S01E01 1080p",
                "magnet_url": f"magnet:?xt=urn:btih:{'f' * 40}&dn=provided",
                "size_bytes": "1500000000",
                "seeds": 50,
                "peers": 5,
                "date_released_unix": 1614202551,
            },
            {"hash": "", "filename": "no hash"},
            {"hash": 123, "filename": "numeric hash"},
            {
                "hash": "a" * 40,
                "filename": "bad magnet",
                "magnet_url": "javascript:alert(1)",
            },
            {
                "hash": "a" * 40,
                "filename": "mismatched magnet",
                "magnet_url": f"magnet:?xt=urn:btih:{'b' * 40}&dn=wrong",
            },
            "junk",
        ]
    }
    rows = parser.eztv_rows(data)
    assert parser.eztv_rows({"torrents": 1}) == []
    assert len(rows) == 3
    assert rows[0][7] == f"magnet:?xt=urn:btih:{'f' * 40}&dn=provided"
    assert rows[0][1] == "Video - TV shows"
    assert rows[1][7].startswith(f"magnet:?xt=urn:btih:{'a' * 40}")
    assert rows[2][7].startswith(f"magnet:?xt=urn:btih:{'a' * 40}")
    assert "wrong" not in rows[2][7]


def test_eztv_rows_caps_provided_magnets(monkeypatch: Any) -> None:
    monkeypatch.setattr(parser, "MAX_MAGNET_LENGTH", 20)
    provided = f"magnet:?xt=urn:btih:{'f' * 40}&dn=" + "x" * 50
    rows = parser.eztv_rows(
        {
            "torrents": [
                {
                    "hash": "f" * 40,
                    "filename": "Show S01E01",
                    "magnet_url": provided,
                }
            ]
        }
    )
    assert rows[0][7] != provided
    assert rows[0][7].startswith(f"magnet:?xt=urn:btih:{'f' * 40}")


@pytest.mark.asyncio
async def test_eztv_parse_filters_client_side(monkeypatch: Any) -> None:
    payload = {
        "torrents": [
            {
                "hash": "f" * 40,
                "filename": "Show S01E01 1080p",
                "magnet_url": f"magnet:?xt=urn:btih:{'f' * 40}&dn=show",
            },
            {
                "hash": "e" * 40,
                "filename": "Other Show 720p",
                "magnet_url": f"magnet:?xt=urn:btih:{'e' * 40}&dn=other",
            },
        ]
    }
    monkeypatch.setattr(parser, "_first_json", _fake(payload))

    out = await parser.eztv_parse("show")
    assert len(_extract("eztvx.to", out)) == 2  # both contain "show"

    out = await parser.eztv_parse("other 720")
    torrents = _extract("eztvx.to", out)
    assert len(torrents) == 1
    assert torrents[0].filename == "Other Show 720p"

    assert await parser.eztv_parse("sample show") == "No results"


@pytest.mark.asyncio
async def test_eztv_parse_browse_keeps_all_rows(monkeypatch: Any) -> None:
    payload = {
        "torrents": [
            {"hash": "f" * 40, "filename": "Show S01E01"},
            {"hash": "e" * 40, "filename": "Other Show"},
        ]
    }
    monkeypatch.setattr(parser, "_first_json", _fake(payload))
    assert len(_extract("eztvx.to", await parser.eztv_parse(""))) == 2


@pytest.mark.asyncio
async def test_eztv_parse_raises_when_all_pages_fail(monkeypatch: Any) -> None:
    async def down(
        hosts: list[str], path: str, params: dict[str, str] | None = None
    ) -> Any:
        raise httpx2.ConnectError("down")

    monkeypatch.setattr(parser, "_first_json", down)
    with pytest.raises(httpx2.ConnectError):
        await parser.eztv_parse("show")


@pytest.mark.asyncio
async def test_eztv_parse_skips_failed_pages(monkeypatch: Any) -> None:
    payload = {
        "torrents": [
            {"hash": "f" * 40, "filename": "Show S01E01", "magnet_url": MAGNET_40}
        ]
    }
    calls = iter([RuntimeError("down"), payload])

    async def flaky(
        hosts: list[str], path: str, params: dict[str, str] | None = None
    ) -> Any:
        value = next(calls)
        if isinstance(value, Exception):
            raise value
        return value

    monkeypatch.setattr(parser, "_first_json", flaky)
    out = await parser.eztv_parse("show")
    assert len(_extract("eztvx.to", out)) == 1


@pytest.mark.asyncio
async def test_eztv_parse_ignores_non_dict_pages(monkeypatch: Any) -> None:
    payload = {
        "torrents": [
            {"hash": "f" * 40, "filename": "Show S01E01", "magnet_url": MAGNET_40}
        ]
    }
    calls = iter([[], payload])

    async def flaky(
        hosts: list[str], path: str, params: dict[str, str] | None = None
    ) -> Any:
        return next(calls)

    monkeypatch.setattr(parser, "_first_json", flaky)
    out = await parser.eztv_parse("show")
    assert len(_extract("eztvx.to", out)) == 1


# ---------------------------------------------------------------------------
# uIndex
# ---------------------------------------------------------------------------


UINDEX_ROW = (
    '<tr class="top"><td class="c-rank">1</td>'
    '<td class="c-cat"><a class="uk-cat c2" href="/top.php?c=2">'
    '<svg class="ux-i" aria-hidden="true"><use href="#uki-c2"/></svg> TV</a></td>'
    '<td class="c-name"><div class="uk-name">'
    '<a class="uk-mag" href="magnet:?xt=urn:btih:{hash}&amp;dn=Name" title="Magnet">m</a>'
    '<a class="uk-link" href="/details.php?id=123" title="{name}">{name}</a>'
    '<span class="uk-new">New</span></div></td>'
    '<td class="c-size">517.00 MB</td>'
    '<td class="c-age"><time datetime="2026-12-07T16:28Z" title="2026-12-07 16:28 UTC">1 d</time></td>'
    '<td class="c-seed"><span class="uk-sprite"></span><span class="uk-s s3">12,422</span></td>'
    '<td class="c-leech"><span class="uk-l l1">21,234</span></td></tr>'
)


def test_uindex_rows() -> None:
    html_text = (
        UINDEX_ROW.format(hash="a" * 40, name="Show S01E01 1080p")
        + '<tr><td class="c-rank">9</td>'
        + '<td class="c-name"><a class="uk-link" href="/details.php?id=2">No Magnet</a></td></tr>'
        + '<tr><td class="c-rank">10</td>'
        + '<td class="c-name"><a class="uk-mag" href="magnet:?xt=urn:btih:'
        + "b" * 40
        + '">m</a></td></tr>'
        + "<tr><td>not a listing row</td></tr>"
    )
    rows = parser.uindex_rows(html_text)
    assert len(rows) == 1
    assert rows[0][0] == "Show S01E01 1080p"
    assert rows[0][1] == "TV"
    assert rows[0][2] == "517.00 MB"
    assert rows[0][3] == "12422"
    assert rows[0][4] == "21234"
    assert rows[0][6] == "2026-12-07T16:28:00+00:00"
    assert rows[0][7].startswith(f"magnet:?xt=urn:btih:{'a' * 40}")
    assert rows[0][8] == "https://uindex.org/details.php?id=123"


def test_uindex_rows_decodes_category_entities() -> None:
    html = UINDEX_ROW.format(hash="a" * 40, name="Show").replace(
        "> TV</a>", "> TV &amp; Movies</a>"
    )
    assert parser.uindex_rows(html)[0][1] == "TV & Movies"


def test_uindex_rows_handles_missing_optional_cells() -> None:
    html = (
        '<tr><td class="c-rank">2</td><td class="c-name">'
        f'<a class="uk-mag" href="magnet:?xt=urn:btih:{"b" * 40}">m</a>'
        '<a class="uk-link" href="/details.php?id=9">Minimal</a></td></tr>'
    )
    row = parser.uindex_rows(html)[0]
    assert row[0] == "Minimal"
    assert row[1:7] == ["N/A", "N/A", "0", "0", "N/A", "N/A"]


@pytest.mark.asyncio
async def test_uindex_parse_filters_client_side(monkeypatch: Any) -> None:
    body = UINDEX_ROW.format(
        hash="a" * 40, name="Sample OS 24.04 LTS Desktop"
    ) + UINDEX_ROW.format(hash="b" * 40, name="Other Distro")
    monkeypatch.setattr(parser, "_get_text", _fake(body))

    out = await parser.uindex_parse("")
    assert len(_extract("uindex.org", out)) == 2

    out = await parser.uindex_parse("sample os lts")
    torrents = _extract("uindex.org", out)
    assert len(torrents) == 1
    assert torrents[0].filename == "Sample OS 24.04 LTS Desktop"

    assert await parser.uindex_parse("sample show") == "No results"


@pytest.mark.asyncio
async def test_uindex_parse_merges_query_ranges(monkeypatch: Any) -> None:
    monkeypatch.setattr(parser, "_last_good_host", {})
    assert parser.UINDEX_HOSTS == ["uindex.org", "uindex.net"]
    other = UINDEX_ROW.format(hash="f" * 40, name="Other")
    pages = {
        "": UINDEX_ROW.format(hash="a" * 40, name="Sample A")
        + UINDEX_ROW.format(hash="b" * 40, name="Sample B"),
        "?t=30d": UINDEX_ROW.format(hash="b" * 40, name="Sample B")
        + UINDEX_ROW.format(hash="c" * 40, name="Sample C"),
        "?t=all": UINDEX_ROW.format(hash="d" * 40, name="Sample D"),
    }
    seen: list[str] = []

    async def spy(url: str, params: dict[str, str] | None = None) -> str:
        seen.append(url)
        return pages.get(url.split("/top.php", 1)[1], other)

    monkeypatch.setattr(parser, "_get_text", spy)
    torrents = _extract("uindex.org", await parser.uindex_parse("sample"))
    assert [t.filename for t in torrents] == [
        "Sample A",
        "Sample B",
        "Sample C",
        "Sample D",
    ]
    assert [url.split("/top.php", 1)[1] for url in seen] == list(
        parser.UINDEX_QUERY_RANGES
    )
    assert all(url.startswith("https://uindex.org/top.php") for url in seen)


@pytest.mark.asyncio
async def test_uindex_parse_uses_mirror_host(monkeypatch: Any) -> None:
    monkeypatch.setattr(parser, "_last_good_host", {})
    seen: list[str] = []

    async def flaky(url: str, params: dict[str, str] | None = None) -> str:
        seen.append(url)
        if "https://uindex.org/" in url:
            raise httpx2.ConnectError("down")
        return UINDEX_ROW.format(hash="a" * 40, name="Sample")

    monkeypatch.setattr(parser, "_get_text", flaky)
    out = await parser.uindex_parse("sample")
    assert len(_extract("uindex.org", out)) == 1
    assert "https://uindex.net/top.php" in seen


@pytest.mark.asyncio
async def test_uindex_parse_skips_failed_ranges(monkeypatch: Any) -> None:
    async def flaky(url: str, params: dict[str, str] | None = None) -> str:
        if url.endswith("?t=30d"):
            raise httpx2.ConnectError("down")
        return UINDEX_ROW.format(hash="a" * 40, name="Sample")

    monkeypatch.setattr(parser, "_get_text", flaky)
    assert len(_extract("uindex.org", await parser.uindex_parse("sample"))) == 1


@pytest.mark.asyncio
async def test_uindex_parse_raises_when_all_ranges_fail(monkeypatch: Any) -> None:
    async def down(url: str, params: dict[str, str] | None = None) -> str:
        raise httpx2.ConnectError("down")

    monkeypatch.setattr(parser, "_get_text", down)
    with pytest.raises(httpx2.ConnectError):
        await parser.uindex_parse("sample")


# ---------------------------------------------------------------------------
# FitGirl
# ---------------------------------------------------------------------------


def test_fitgirl_rows() -> None:
    xml = f"""<rss><channel><item>
        <title>Game Repack</title>
        <pubDate>Sat, 08 Aug 2026 18:16:12 +0000</pubDate>
        <description><a href="magnet:?xt=urn:btih:{"a" * 40}&amp;dn=game&amp;tr=udp%3A%2F%2Ftracker%2Fannounce">magnet</a></description>
    </item><item><title>No Magnet</title></item></channel></rss>"""
    rows = parser.fitgirl_rows(xml)
    assert len(rows) == 1
    assert rows[0][0] == "Game Repack"
    assert rows[0][1] == "Games"
    assert "&dn=game" in rows[0][7]
    assert "&amp;" not in rows[0][7]
    assert rows[0][6] == "2026-08-08T18:16:12+00:00"
    assert rows[0][8] == ""


def test_fitgirl_rows_handles_item_attributes_and_entities() -> None:
    xml = (
        "<rss><item id='1'><title>Game</title>"
        "<link>https://fitgirl-repacks.site/?a=1&amp;b=2</link>"
        f"<description><a href='magnet:?xt=urn:btih:{'a' * 40}'>m</a></description>"
        "</item></rss>"
    )
    rows = parser.fitgirl_rows(xml)
    assert rows[0][8] == "https://fitgirl-repacks.site/?a=1&b=2"


@pytest.mark.asyncio
async def test_fitgirl_parse_search_and_browse_urls(monkeypatch: Any) -> None:
    seen: list[str] = []
    xml = "<rss></rss>"

    async def spy(url: str, params: dict[str, str] | None = None) -> str:
        seen.append(url)
        return xml

    monkeypatch.setattr(parser, "_get_text", spy)
    assert await parser.fitgirl_parse("assassin") == "No results"
    assert "s=assassin" in seen[0]
    assert await parser.fitgirl_parse("") == "No results"
    assert seen[1].endswith("/feed/")


@pytest.mark.asyncio
async def test_fitgirl_parse_falls_back_to_feed(monkeypatch: Any) -> None:
    seen: list[str] = []
    xml = f"""<rss><item><title>Matrix Game</title>
    <description><a href='magnet:?xt=urn:btih:{"a" * 40}&amp;dn=x'>m</a></description>
    </item></rss>"""

    async def flaky(url: str, params: dict[str, str] | None = None) -> str:
        seen.append(url)
        if "?s=" in url:
            raise httpx2.ConnectError("search down")
        return xml

    monkeypatch.setattr(parser, "_get_text", flaky)
    out = await parser.fitgirl_parse("matrix")
    assert [t.filename for t in _extract("fitgirl-repacks.site", out)] == [
        "Matrix Game"
    ]
    assert len(seen) == 2
    assert seen[1].endswith("/feed/")


@pytest.mark.asyncio
async def test_fitgirl_parse_falls_back_when_search_returns_html(
    monkeypatch: Any,
) -> None:
    seen: list[str] = []
    xml = f"""<rss><item><title>Matrix Game</title>
    <description><a href='magnet:?xt=urn:btih:{"a" * 40}&amp;dn=x'>m</a></description>
    </item></rss>"""

    async def flaky(url: str, params: dict[str, str] | None = None) -> str:
        seen.append(url)
        if "?s=" in url:
            return "<html>Just a moment...</html>"
        return xml

    monkeypatch.setattr(parser, "_get_text", flaky)
    out = await parser.fitgirl_parse("matrix")
    assert [t.filename for t in _extract("fitgirl-repacks.site", out)] == [
        "Matrix Game"
    ]
    assert len(seen) == 2


@pytest.mark.asyncio
async def test_fitgirl_parse_rejects_invalid_feed(monkeypatch: Any) -> None:
    async def challenge(url: str, params: dict[str, str] | None = None) -> str:
        return "<html>Just a moment...</html>"

    monkeypatch.setattr(parser, "_get_text", challenge)
    with pytest.raises(httpx2.HTTPError, match="invalid RSS"):
        await parser.fitgirl_parse("matrix")


@pytest.mark.asyncio
async def test_fitgirl_parse_filters_irrelevant_search_results(
    monkeypatch: Any,
) -> None:
    xml = f"""<rss><channel>
    <item><title>Matrix Game</title><description><a href="magnet:?xt=urn:btih:{"a" * 40}&amp;dn=x">m</a></description></item>
    <item><title>Unrelated Game</title><description><a href="magnet:?xt=urn:btih:{"b" * 40}&amp;dn=x">m</a></description></item>
    </channel></rss>"""
    monkeypatch.setattr(parser, "_get_text", _fake(xml))
    out = await parser.fitgirl_parse("matrix")
    assert [t.filename for t in _extract("fitgirl-repacks.site", out)] == [
        "Matrix Game"
    ]


# ---------------------------------------------------------------------------
# SubsPlease
# ---------------------------------------------------------------------------


def test_subsplease_rows() -> None:
    data = {
        "Show - 1173": {
            "show": "Show",
            "episode": "1173",
            "page": "show",
            "release_date": "Sun, 09 Aug 2026 16:03:43 +0000",
            "downloads": [
                {
                    "res": "480",
                    "magnet": f"magnet:?xt=urn:btih:{'b' * 40}&xl=376124912",
                },
                {
                    "res": "1080",
                    "magnet": f"magnet:?xt=urn:btih:{'a' * 40}&xl=1500000000",
                },
            ],
        },
        "Broken": {"show": "Broken", "downloads": [{"res": "480"}]},
        "NotADict": "junk",
        "BadDownloads": {"show": "Bad", "downloads": 1},
        "BadMagnet": {
            "show": "Bad",
            "downloads": [{"res": "720", "magnet": 123}],
        },
    }
    rows = parser.subsplease_rows(data)
    assert len(rows) == 1
    assert rows[0][0] == "Show - 1173 [1080p]"
    assert rows[0][2] == "1.4 GiB"
    assert rows[0][6] == "2026-08-09T16:03:43+00:00"
    assert rows[0][8] == "https://subsplease.org/shows/show/"


def test_subsplease_accepts_base32_magnets() -> None:
    data = {
        "Show - 1": {
            "show": "Show",
            "episode": "1",
            "downloads": [
                {
                    "res": "1080",
                    "magnet": "magnet:?xt=urn:btih:"
                    + b32encode(bytes.fromhex("a" * 40)).decode(),
                }
            ],
        }
    }
    torrents = _extract("subsplease.org", parser._format(parser.subsplease_rows(data)))
    assert len(torrents) == 1
    assert torrents[0].magnet_link is not None
    assert torrents[0].info_hash == "a" * 40


def test_pick_download_falls_back() -> None:
    valid = f"magnet:?xt=urn:btih:{'a' * 40}&xl=1"
    downloads = [
        {"res": "1080", "magnet": "magnet:?xt=urn:btih:short"},
        {"res": "480", "magnet": valid},
    ]
    picked = parser._pick_download(downloads)
    assert picked is not None and picked["res"] == "480"
    assert parser._pick_download([]) is None


@pytest.mark.asyncio
async def test_subsplease_parse_search_and_latest(monkeypatch: Any) -> None:
    assert parser.SUBS_HOSTS == ["subsplease.org", "www.subsplease.org"]
    payload = json.dumps(
        {
            "Show - 1": {
                "show": "Show",
                "episode": "1",
                "downloads": [
                    {"res": "720", "magnet": f"magnet:?xt=urn:btih:{'a' * 40}&xl=1000"}
                ],
            }
        }
    )
    monkeypatch.setattr(parser, "_first_json", _fake(json.loads(payload)))
    out = await parser.subsplease_parse("sample show")
    assert _extract("subsplease.org", out)[0].filename == "Show - 1 [720p]"
    out = await parser.subsplease_parse("")
    assert _extract("subsplease.org", out)[0].filename == "Show - 1 [720p]"


SUBS_RSS = """<rss><channel>
<item><title>[SubsPlease] Romelia Senki (01-12) (1080p) [Batch]</title>
<link>magnet:?xt=urn:btih:7W5DPYH2ESQDQ5IIQ5HKE3EMJSEELRKA&amp;dn=Romelia&amp;xl=1000</link>
<guid>7W5DPYH2ESQDQ5IIQ5HKE3EMJSEELRKA</guid>
<pubDate>Sun, 27 Dec 2026 11:27:01 +0000</pubDate>
<category>Other</category>
<subsplease:size>14.29 GiB</subsplease:size></item>
<item><title>No Magnet</title></item>
<item><title>Bad Magnet</title><link>magnet:?xt=urn:btih:short</link></item>
</channel></rss>"""


def test_subsplease_rss_rows() -> None:
    rows = parser.subsplease_rss_rows(SUBS_RSS)
    assert len(rows) == 1
    assert rows[0][0] == "[SubsPlease] Romelia Senki (01-12) (1080p) [Batch]"
    assert rows[0][1] == "Anime"
    assert rows[0][2] == "14.29 GiB"
    assert rows[0][6] == "2026-12-27T11:27:01+00:00"
    assert rows[0][7].startswith("magnet:?xt=urn:btih:7W5DPYH2ESQDQ5IIQ5HKE3EMJSEELRKA")


@pytest.mark.asyncio
async def test_subsplease_parse_falls_back_to_rss(monkeypatch: Any) -> None:
    seen: list[str] = []
    monkeypatch.setattr(parser, "_last_good_host", {})

    async def broken(*_args: Any, **_kwargs: Any) -> Any:
        raise ValueError("bad json")

    async def rss(url: str, params: dict[str, str] | None = None) -> str:
        seen.append(url)
        return SUBS_RSS

    monkeypatch.setattr(parser, "_first_json", broken)
    monkeypatch.setattr(parser, "_get_text", rss)
    out = await parser.subsplease_parse("romelia")
    assert [t.filename for t in _extract("subsplease.org", out)] == [
        "[SubsPlease] Romelia Senki (01-12) (1080p) [Batch]"
    ]
    assert seen == ["https://subsplease.org/rss/"]
    assert await parser.subsplease_parse("nope") == "No results"
    assert len(_extract("subsplease.org", await parser.subsplease_parse(""))) == 1


@pytest.mark.asyncio
async def test_subsplease_parse_rejects_invalid_rss(monkeypatch: Any) -> None:
    monkeypatch.setattr(parser, "_last_good_host", {})

    async def broken(*_args: Any, **_kwargs: Any) -> Any:
        raise httpx2.HTTPError("down")

    async def challenge(url: str, params: dict[str, str] | None = None) -> str:
        return "<html>Just a moment...</html>"

    monkeypatch.setattr(parser, "_first_json", broken)
    monkeypatch.setattr(parser, "_get_text", challenge)
    with pytest.raises(httpx2.HTTPError, match="invalid source response"):
        await parser.subsplease_parse("show")


@pytest.mark.asyncio
async def test_subsplease_parse_rotates_api_host(monkeypatch: Any) -> None:
    monkeypatch.setattr(parser, "_last_good_host", {})
    seen: list[str] = []
    payload = {
        "Show - 1": {
            "show": "Show",
            "episode": "1",
            "downloads": [{"res": "720", "magnet": f"magnet:?xt=urn:btih:{'a' * 40}"}],
        }
    }

    async def flaky(url: str, params: dict[str, str] | None = None) -> str:
        seen.append(url)
        if "https://subsplease.org/" in url:
            raise httpx2.ConnectError("down")
        return json.dumps(payload)

    monkeypatch.setattr(parser, "_get_text", flaky)
    out = await parser.subsplease_parse("show")
    assert _extract("subsplease.org", out)[0].filename == "Show - 1 [720p]"
    assert seen == [
        "https://subsplease.org/api/",
        "https://www.subsplease.org/api/",
    ]


@pytest.mark.asyncio
async def test_subsplease_parse_rotates_rss_host(monkeypatch: Any) -> None:
    monkeypatch.setattr(parser, "_last_good_host", {})
    seen: list[str] = []

    async def flaky(url: str, params: dict[str, str] | None = None) -> str:
        seen.append(url)
        if "https://www.subsplease.org/rss/" in url:
            return SUBS_RSS
        return "<html>Just a moment...</html>"

    monkeypatch.setattr(parser, "_get_text", flaky)
    out = await parser.subsplease_parse("romelia")
    assert len(_extract("subsplease.org", out)) == 1
    assert seen == [
        "https://subsplease.org/api/",
        "https://www.subsplease.org/api/",
        "https://subsplease.org/rss/",
        "https://www.subsplease.org/rss/",
    ]


# ---------------------------------------------------------------------------
# Nyaa
# ---------------------------------------------------------------------------


def test_nyaa_rss_rows() -> None:
    xml = f"""<rss><channel><item>
        <title>Sample.Show.E1173.1080p.WEBRip.x265</title>
        <link>https://nyaa.si/download/123456.torrent</link>
        <guid isPermaLink="true">https://nyaa.si/view/123456</guid>
        <pubDate>Mon, 10 Aug 2026 08:09:35 -0000</pubDate>
        <nyaa:infoHash>{"c" * 40}</nyaa:infoHash>
        <nyaa:category>Anime - English-translated</nyaa:category>
        <nyaa:size>487.9 MiB</nyaa:size>
        <nyaa:seeders>75</nyaa:seeders>
        <nyaa:leechers>3</nyaa:leechers>
        <nyaa:downloads>153</nyaa:downloads>
    </item></channel></rss>"""
    rows = parser.nyaa_rss_rows(xml)
    assert len(rows) == 1
    assert rows[0][0] == "Sample.Show.E1173.1080p.WEBRip.x265"
    assert rows[0][1] == "Anime - English-translated"
    assert rows[0][2] == "487.9 MiB"
    assert rows[0][3] == "75"
    assert rows[0][5] == "153"
    assert rows[0][7].startswith(f"magnet:?xt=urn:btih:{'c' * 40}")
    assert rows[0][8] == "https://nyaa.si/view/123456"


@pytest.mark.asyncio
async def test_nyaa_parse(monkeypatch: Any) -> None:
    assert parser.NYAA_HOSTS == ["nyaa.si", "nyaa.net"]
    xml = f"<rss><item><title>T</title><nyaa:infoHash>{'c' * 40}</nyaa:infoHash></item></rss>"
    monkeypatch.setattr(parser, "_get_text", _fake(xml))
    out = await parser.nyaa_parse("sample show")
    assert _extract("nyaa.si", out)[0].filename == "T"


@pytest.mark.asyncio
async def test_nyaa_parse_falls_back_to_rss_mirror(monkeypatch: Any) -> None:
    monkeypatch.setattr(parser, "_last_good_host", {})
    seen: list[str] = []
    xml = (
        f"<rss><item><title>Mirror Show</title>"
        f"<nyaa:infoHash>{'c' * 40}</nyaa:infoHash></item></rss>"
    )

    async def flaky(url: str, params: dict[str, str] | None = None) -> str:
        seen.append(url)
        if "nyaa.si" in url:
            raise httpx2.ConnectError("down")
        return xml

    monkeypatch.setattr(parser, "_get_text", flaky)
    out = await parser.nyaa_parse("sample")
    assert _extract("nyaa.si", out)[0].filename == "Mirror Show"
    assert seen == ["https://nyaa.si/", "https://nyaa.net/"]


@pytest.mark.asyncio
async def test_nyaa_parse_falls_back_to_html(monkeypatch: Any) -> None:
    monkeypatch.setattr(parser, "_last_good_host", {})
    seen: list[dict[str, str]] = []
    row = (
        "<tr><td><a href='/?c=1_0'>Anime</a></td>"
        "<td colspan='2'><a href='/view/1' title='Fallback Show'>x</a>"
        f"<a href='magnet:?xt=urn:btih:{'a' * 40}&amp;dn=x'>m</a></td>"
        + "".join(
            "<td class='text-center'>" + value + "</td>"
            for value in ("dl", "1 GB", "2026-01-01", "5", "1", "10")
        )
        + "</tr>"
    )

    async def flaky(url: str, params: dict[str, str] | None = None) -> str:
        seen.append(params or {})
        if params and params.get("page") == "rss":
            raise httpx2.ReadTimeout("rss down")
        return f"<table>{row}</table>"

    monkeypatch.setattr(parser, "_get_text", flaky)
    out = await parser.nyaa_parse("fallback")
    torrents = _extract("nyaa.si", out)
    assert [t.filename for t in torrents] == ["Fallback Show"]
    assert seen[-1]["q"] == "fallback"


@pytest.mark.asyncio
async def test_nyaa_parse_falls_back_when_rss_returns_html(monkeypatch: Any) -> None:
    monkeypatch.setattr(parser, "_last_good_host", {})
    seen: list[dict[str, str]] = []
    row = (
        "<tr><td><a href='/?c=1_0'>Anime</a></td>"
        "<td colspan='2'><a href='/view/1' title='Fallback Show'>x</a>"
        f"<a href='magnet:?xt=urn:btih:{'a' * 40}&amp;dn=x'>m</a></td>"
        "<td class='text-center'>dl</td><td class='text-center'>1 GB</td>"
        "<td class='text-center'>2026-01-01</td><td class='text-center'>5</td>"
        "<td class='text-center'>1</td><td class='text-center'>10</td></tr>"
    )

    async def flaky(url: str, params: dict[str, str] | None = None) -> str:
        seen.append(params or {})
        if params and params.get("page") == "rss":
            return "<html>Just a moment...</html>"
        return f"<table>{row}</table>"

    monkeypatch.setattr(parser, "_get_text", flaky)
    out = await parser.nyaa_parse("fallback")
    assert [t.filename for t in _extract("nyaa.si", out)] == ["Fallback Show"]
    assert seen[0]["page"] == "rss"


@pytest.mark.asyncio
async def test_nyaa_parse_rejects_invalid_html(monkeypatch: Any) -> None:
    async def challenge(url: str, params: dict[str, str] | None = None) -> str:
        return "<html>Just a moment...</html>"

    monkeypatch.setattr(parser, "_get_text", challenge)
    with pytest.raises(httpx2.HTTPError, match="invalid HTML"):
        await parser.nyaa_parse("show")
    with pytest.raises(httpx2.HTTPError, match="invalid HTML"):
        await parser.nyaa_popular()


def test_nyaa_rss_rows_decodes_guid_entities() -> None:
    xml = (
        "<rss><item id='1'><title>Show</title>"
        f"<nyaa:infoHash>{'a' * 40}</nyaa:infoHash>"
        "<guid>https://nyaa.si/view/1?a=1&amp;b=2</guid></item></rss>"
    )
    assert parser.nyaa_rss_rows(xml)[0][8] == "https://nyaa.si/view/1?a=1&b=2"


def test_nyaa_rss_rows_skips_items_without_hash_or_name() -> None:
    xml = (
        "<rss><item><title>No Hash</title></item>"
        "<item><nyaa:infoHash>" + "c" * 40 + "</nyaa:infoHash></item>"
        "<item><title>OK</title><nyaa:infoHash>"
        + "d" * 40
        + "</nyaa:infoHash></item></rss>"
    )
    rows = parser.nyaa_rss_rows(xml)
    assert len(rows) == 1
    assert rows[0][0] == "OK"


@pytest.mark.asyncio
async def test_nyaa_popular_parses_html_table(monkeypatch: Any) -> None:
    tr = (
        '<tr><td><a href="/?c=1_2">cat</a></td>'
        '<td colspan="2"><a href="/view/123" title="Show S01E01">x</a></td>'
        '<td class="text-center"><a href="/download/123.torrent">dl</a>'
        f'<a href="magnet:?xt=urn:btih:{MAGNET_40[20:]}&amp;dn=x">m</a></td>'
        '<td class="text-center">1.5 GiB</td>'
        '<td class="text-center" data-timestamp="1787497286">2026-08-23 15:01</td>'
        '<td class="text-center">3,442</td>'
        '<td class="text-center">91</td>'
        '<td class="text-center">12954</td></tr>'
    )
    seen: dict[str, Any] = {}

    async def spy(url: str, params: dict[str, str] | None = None) -> str:
        seen.update({"url": url, "params": params})
        return f"<table>{tr}{tr}</table>"

    monkeypatch.setattr(parser, "_get_text", spy)

    out = await parser.nyaa_popular()
    torrents = _extract("nyaa.si", out)
    assert len(torrents) == 2
    assert torrents[0].filename == "Show S01E01"
    assert torrents[0].category == "cat"
    assert torrents[0].size == "1.5 GiB"
    assert torrents[0].seeders == 3442
    assert torrents[0].leechers == 91
    assert torrents[0].downloads == "12954"
    assert torrents[0].date == "2026-08-23T15:01:26+00:00"
    assert torrents[0].page_url == "https://nyaa.si/view/123"
    assert torrents[0].magnet_link
    assert seen["url"] == parser.NYAA_POPULAR_URL
    assert seen["params"] == parser.NYAA_POPULAR_PARAMS


def test_nyaa_html_rows_reads_category_title_attribute() -> None:
    tr = (
        '<tr><td><a href="/?c=1_2" title="Anime - English-translated">'
        '<img src="x" alt="Anime"></a></td>'
        '<td colspan="2"><a href="/view/1" title="Show">x</a>'
        f'<a href="magnet:?xt=urn:btih:{"a" * 40}&amp;dn=x">m</a></td>'
        + "".join(
            f'<td class="text-center">{c}</td>'
            for c in ("dl", "1 GB", "2026-01-01", "5", "1", "10")
        )
        + "</tr>"
    )
    rows = parser.nyaa_html_rows(f"<table>{tr}</table>")
    assert rows[0][1] == "Anime - English-translated"


def test_nyaa_html_rows_skips_malformed_cells() -> None:
    no_cells = '<tr><td><a href="/view/1" title="No Cells">x</a></td></tr>'
    short = (
        '<tr><td colspan="2"><a href="/view/9" title="Short">x</a>'
        f'<a href="magnet:?xt=urn:btih:{"d" * 40}&amp;dn=x">m</a></td>'
        '<td class="text-center">1 GB</td></tr>'
    )
    ok = (
        '<tr><td><a href="/view/2" title="Good">x</a></td>'
        '<td colspan="2"><a href="/view/2" title="Good">x</a>'
        f'<a href="magnet:?xt=urn:btih:{"d" * 40}&amp;dn=x">m</a></td>'
        + "".join(
            f'<td class="text-center">{c}</td>'
            for c in ("dl", "1 GB", "2026-01-01", "5", "1", "10")
        )
        + "</tr>"
    )
    rows = parser.nyaa_html_rows(f"<table>{no_cells}{short}{ok}</table>")
    assert [r[0] for r in rows] == ["Good"]


# ---------------------------------------------------------------------------
# 1337x
# ---------------------------------------------------------------------------

X1337_HTML = """<table class="table-list">
    <tr><td><a href="/sub/movies/HD/1/">Movies</a>
        <a href="/torrent/111/1/">Show S01 1080p</a></td>
        <td class="coll-2 seeds">1,234</td>
        <td class="coll-3 leeches">45</td>
        <td class="coll-4 size">1.2 GiB</td></tr>
    <tr><td><a href="/torrent/222/1/">Show S01 720p</a></td>
        <td class="coll-2 seeds">10</td>
        <td class="coll-3 leeches">5</td>
        <td class="coll-4 size">800 MB</td></tr>
    <tr><td><a href="/sub/unknown/1/">Unknown</a>
        <a href="/torrent/333/1/">Other</a></td>
        <td class="coll-2 seeds">1</td>
        <td class="coll-3 leeches">1</td>
        <td class="coll-4 size">1 MB</td></tr>
    <tr><td><a href="/details/444">Not a torrent link</a></td>
        <td class="coll-2 seeds">1</td><td class="coll-3 leeches">1</td></tr>
</table>"""


def test_x1337_rows() -> None:
    assert parser.X1337_HOSTS == ["1337x.la", "1337x.fi"]
    rows = parser.x1337_rows(X1337_HTML)
    assert len(rows) == 3
    assert rows[0] == [
        "Show S01 1080p",
        "/torrent/111/1/",
        "1.2 GiB",
        "1234",
        "45",
        "Video - Movies",
    ]
    assert rows[1] == ["Show S01 720p", "/torrent/222/1/", "800 MB", "10", "5", ""]
    assert rows[2][5] == "Other"
    assert parser.x1337_rows("<p>no table here</p>") == []


def test_x1337_upload_date() -> None:
    assert (
        parser.x1337_upload_date(
            "<strong>Date uploaded</strong><span>Jun. 26th  '26</span>"
        )
        == "2026-06-26"
    )
    assert parser.x1337_upload_date("<p>nothing</p>") == "N/A"
    assert (
        parser.x1337_upload_date(
            "<strong>Date uploaded</strong><span>Xxx. 26th  '26</span>"
        )
        == "N/A"
    )


@pytest.mark.asyncio
async def test_x1337_fetch_and_detail(monkeypatch: Any) -> None:
    async def flaky(url: str, params: dict[str, str] | None = None) -> str:
        if "good" in url:
            return f'<table class="table-list"></table><a href="magnet:?xt=urn:btih:{MAGNET_40[20:]}" />'
        if "nomagnet" in url:
            return "<html><p>no magnet here</p></html>"
        if "invalid" in url:
            return '<a href="magnet:?xt=urn:btih:short" />'
        raise httpx2.ConnectError("down")

    monkeypatch.setattr(parser, "_get_text", flaky)

    base, html_text = await parser._x1337_fetch("/good")
    assert base == "https://1337x.la"
    assert "magnet:" in html_text

    with pytest.raises(httpx2.HTTPError):
        await parser._x1337_fetch("/bad")

    assert await parser._x1337_detail(base, "/good") is not None
    assert await parser._x1337_detail(base, "/bad") is None
    assert await parser._x1337_detail(base, "/nomagnet") is None
    assert await parser._x1337_detail(base, "/invalid") is None


@pytest.mark.asyncio
async def test_x1337_candidates_skips_failed_pages(monkeypatch: Any) -> None:
    async def fake_fetch(path: str) -> tuple[str, str]:
        if path == "/bad":
            raise httpx2.ConnectError("down")
        return "https://1337x.la", X1337_HTML

    monkeypatch.setattr(parser, "_x1337_fetch", fake_fetch)
    candidates = await parser._x1337_candidates([("/bad", ""), ("/good", "")], [])
    assert len(candidates) == 3


@pytest.mark.asyncio
async def test_x1337_parse_browse(monkeypatch: Any) -> None:
    async def fake_fetch(path: str) -> tuple[str, str]:
        html = X1337_HTML if "trending" in path else "<p>no results</p>"
        return "https://1337xx.to", html

    async def fake_detail(base: str, path: str) -> tuple[str, str] | None:
        return f"magnet:?xt=urn:btih:{'d' * 40}&dn=x", "2026-06-26"

    monkeypatch.setattr(parser, "_x1337_fetch", fake_fetch)
    monkeypatch.setattr(parser, "_x1337_detail", fake_detail)
    out = await parser.x1337_parse("")
    torrents = _extract("1337x.to", out)
    assert len(torrents) == 3
    assert torrents[0].category == "Video - Movies"


@pytest.mark.asyncio
async def test_x1337_parse_limits_detail_fetches(monkeypatch: Any) -> None:
    calls: list[str] = []

    async def fake_fetch(path: str) -> tuple[str, str]:
        return "https://1337xx.to", X1337_HTML

    async def fake_detail(base: str, path: str) -> tuple[str, str] | None:
        calls.append(path)
        return f"magnet:?xt=urn:btih:{'d' * 40}&dn=x", "2026-06-26"

    monkeypatch.setattr(parser, "_x1337_fetch", fake_fetch)
    monkeypatch.setattr(parser, "_x1337_detail", fake_detail)
    torrents = _extract("1337x.to", await parser.x1337_parse("", max_items=1))
    assert len(torrents) == 1
    assert len(calls) == 1


@pytest.mark.asyncio
async def test_x1337_parse_limits_by_swarm_health(monkeypatch: Any) -> None:
    html = (
        '<table class="table-list">'
        '<tr><td><a href="/torrent/1/">A</a></td>'
        '<td class="coll-4 size">1 GB</td><td class="coll-2 seeds">100</td>'
        '<td class="coll-3 leeches">0</td></tr>'
        '<tr><td><a href="/torrent/2/">B</a></td>'
        '<td class="coll-4 size">1 GB</td><td class="coll-2 seeds">99</td>'
        '<td class="coll-3 leeches">1000</td></tr></table>'
    )

    async def fake_fetch(path: str) -> tuple[str, str]:
        return "https://1337x.example", html

    async def fake_detail(base: str, path: str) -> tuple[str, str]:
        digit = "a" if path.endswith("/1/") else "b"
        return f"magnet:?xt=urn:btih:{digit * 40}", "2026-01-01"

    monkeypatch.setattr(parser, "_x1337_fetch", fake_fetch)
    monkeypatch.setattr(parser, "_x1337_detail", fake_detail)
    torrents = _extract("1337x.to", await parser.x1337_parse("", max_items=1))
    assert [torrent.filename for torrent in torrents] == ["B"]


@pytest.mark.asyncio
async def test_x1337_parse_query(monkeypatch: Any) -> None:
    seen: list[str] = []

    async def fake_fetch(path: str) -> tuple[str, str]:
        seen.append(path)
        html = X1337_HTML if "/search/" in path else "<p>no results</p>"
        return "https://1337x.la", html

    async def fake_detail(base: str, path: str) -> tuple[str, str] | None:
        return f"magnet:?xt=urn:btih:{'d' * 40}&dn=x", "2026-06-26"

    monkeypatch.setattr(parser, "_x1337_fetch", fake_fetch)
    monkeypatch.setattr(parser, "_x1337_detail", fake_detail)
    out = await parser.x1337_parse("show s01")
    torrents = _extract("1337x.to", out)
    assert len(torrents) == 2
    assert torrents[0].seeders == 1234
    assert torrents[0].category == "Video - Movies"
    assert torrents[0].date == "2026-06-26"
    assert torrents[0].page_url == "https://1337x.la/torrent/111/1/"
    assert seen == ["/search/show+s01/1/"]


@pytest.mark.asyncio
async def test_x1337_parse_skips_failed_details(monkeypatch: Any) -> None:
    async def fake_fetch(path: str) -> tuple[str, str]:
        html = X1337_HTML if "/search/" in path else "<p>no results</p>"
        return "https://1337x.la", html

    async def fake_detail(base: str, path: str) -> tuple[str, str] | None:
        return None if path == "/torrent/222/1/" else (MAGNET_40, "2026-06-26")

    monkeypatch.setattr(parser, "_x1337_fetch", fake_fetch)
    monkeypatch.setattr(parser, "_x1337_detail", fake_detail)
    out = await parser.x1337_parse("show")
    assert len(_extract("1337x.to", out)) == 1


@pytest.mark.asyncio
async def test_x1337_parse_keeps_partial_page_success(monkeypatch: Any) -> None:
    async def fake_fetch(path: str) -> tuple[str, str]:
        if "trending" in path:
            return "https://1337x.example", X1337_HTML
        raise httpx2.ConnectError("down")

    async def fake_detail(base: str, path: str) -> tuple[str, str]:
        return f"magnet:?xt=urn:btih:{'d' * 40}", "2026-01-01"

    monkeypatch.setattr(parser, "_x1337_fetch", fake_fetch)
    monkeypatch.setattr(parser, "_x1337_detail", fake_detail)
    assert len(_extract("1337x.to", await parser.x1337_parse(""))) == 3


@pytest.mark.asyncio
async def test_x1337_parse_all_fetches_fail(monkeypatch: Any) -> None:
    async def fake_fetch(path: str) -> tuple[str, str]:
        raise RuntimeError("blocked")

    monkeypatch.setattr(parser, "_x1337_fetch", fake_fetch)
    with pytest.raises(RuntimeError, match="blocked"):
        await parser.x1337_parse("show")
