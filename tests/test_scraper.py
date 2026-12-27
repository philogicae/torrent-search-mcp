"""Unit tests for scraper.py: registry, source dispatch and search pipeline."""

import asyncio
from typing import Any

import httpx2
import pytest

from torrent_search.wrapper import scraper
from torrent_search.wrapper.parser import CSV_HEADER


def test_websites_registry_complete() -> None:
    assert list(scraper.WEBSITES) == [
        "nyaa.si",
        "yts.mx",
        "apibay.org",
        "eztvx.to",
        "fitgirl-repacks.site",
        "subsplease.org",
        "uindex.org",
        "1337x.to",
    ]
    for parser_fn in scraper.WEBSITES.values():
        assert callable(parser_fn)


@pytest.mark.asyncio
async def test_scrape_source_parser_path() -> None:
    async def fake_parser(query: str) -> str:
        return f"{CSV_HEADER}\nfake;{query}"

    result, outcome = await scraper._scrape_source_outcome(
        "yts.mx", fake_parser, "test"
    )
    assert result == "SOURCE -> yts.mx\n" + f"{CSV_HEADER}\nfake;test"
    assert outcome.status == "ok"
    assert outcome.rows == 1


@pytest.mark.asyncio
async def test_scrape_source_parser_failure_logs_and_returns_none(
    monkeypatch: Any, caplog: Any
) -> None:
    async def broken_parser(query: str) -> str:
        raise RuntimeError("boom")

    with caplog.at_level("WARNING", logger="Torrent Search"):
        result, outcome = await scraper._scrape_source_outcome(
            "yts.mx", broken_parser, "test"
        )
    assert result is None
    assert outcome.status == "error"
    assert "Error scraping yts.mx" in caplog.text
    assert "boom" in caplog.text


@pytest.mark.asyncio
async def test_scrape_source_timeout_cuts_slow_source(monkeypatch: Any) -> None:
    monkeypatch.setattr(scraper, "SOURCE_TIMEOUT", 0.01)

    async def slow_parser(query: str) -> str:
        await asyncio.sleep(5)
        return f"{CSV_HEADER}\nfake;{query}"

    result, outcome = await scraper._scrape_source_outcome(
        "yts.mx", slow_parser, "test"
    )
    assert result is None
    assert outcome.status == "timeout"


@pytest.mark.asyncio
async def test_scrape_source_http_timeout_maps_to_timeout() -> None:
    async def timed_out_parser(query: str) -> str:
        raise httpx2.ReadTimeout("slow source")

    result, outcome = await scraper._scrape_source_outcome(
        "nyaa.si", timed_out_parser, "test"
    )
    assert result is None
    assert outcome.status == "timeout"


def _fake_parser(text: str) -> Any:
    async def fake(query: str = "") -> str:
        return text

    return fake


@pytest.mark.asyncio
async def test_scrape_torrents_runs_all_sources_in_parallel(monkeypatch: Any) -> None:
    monkeypatch.setattr(scraper, "ensure_trackers", _fake_parser(""))

    async def fake_parser(query: str) -> str:
        return f"{CSV_HEADER}\nresult;{query}"

    for name in scraper.WEBSITES:
        monkeypatch.setitem(scraper.WEBSITES, name, fake_parser)

    results, outcomes = await scraper.scrape_torrents_detailed("test")
    assert len(results) == len(scraper.WEBSITES)
    assert len(outcomes) == len(scraper.WEBSITES)
    sources = {r.split("\n", 1)[0].removeprefix("SOURCE -> ") for r in results}
    assert sources == set(scraper.WEBSITES)


@pytest.mark.asyncio
async def test_empty_source_selection_skips_trackers(monkeypatch: Any) -> None:
    async def unexpected() -> str:
        raise AssertionError("tracker refresh must not run")

    monkeypatch.setattr(scraper, "ensure_trackers", unexpected)
    assert await scraper.scrape_torrents_detailed("show", sources=[]) == ([], ())
    assert await scraper.popular_torrents(sources=[]) == []


@pytest.mark.asyncio
async def test_search_detailed_extraction_failure_keeps_outcomes(
    monkeypatch: Any,
) -> None:
    outcomes = (scraper.SourceOutcome("nyaa.si", "ok", 1),)

    async def fake_scrape(
        query: str, sources: list[str] | None = None
    ) -> tuple[list[str], tuple[Any, ...]]:
        return ["SOURCE -> nyaa.si\nbroken"], outcomes

    def broken_extract(_texts: list[str]) -> list[Any]:
        raise ValueError("broken rows")

    monkeypatch.setattr(scraper, "scrape_torrents_detailed", fake_scrape)
    monkeypatch.setattr(scraper, "extract_torrents", broken_extract)
    assert await scraper.search_torrents_detailed("show") == ([], outcomes)


@pytest.mark.asyncio
async def test_scrape_torrents_detailed_reports_source_statuses(
    monkeypatch: Any,
) -> None:
    monkeypatch.setattr(scraper, "ensure_trackers", _fake_parser(""))
    monkeypatch.setattr(scraper, "SOURCE_TIMEOUT", 0.01)

    async def ok(query: str) -> str:
        return f"{CSV_HEADER}\nShow;Anime;1 GB;5;1;0;2026-01-01;magnet:?xt=urn:btih:{'a' * 40}"

    async def empty(query: str) -> str:
        return "No results"

    async def timeout(query: str) -> str:
        await asyncio.sleep(1)
        return "No results"

    async def error(query: str) -> str:
        raise RuntimeError("down")

    monkeypatch.setattr(
        scraper,
        "WEBSITES",
        {"ok": ok, "empty": empty, "timeout": timeout, "error": error},
    )
    texts, outcomes = await scraper.scrape_torrents_detailed("show")
    assert len(texts) == 2
    assert [outcome.status for outcome in outcomes] == [
        "ok",
        "empty",
        "timeout",
        "error",
    ]
    assert outcomes[0].rows == 1


@pytest.mark.asyncio
async def test_popular_deduplicates_across_sources(monkeypatch: Any) -> None:
    monkeypatch.setattr(scraper, "ensure_trackers", _fake_parser(""))

    def listing(seeders: int, source: str) -> str:
        return (
            f"{CSV_HEADER}\nShow;Anime;1 GB;{seeders};0;0;2026-01-01;"
            f"magnet:?xt=urn:btih:{'a' * 40}&dn={source}"
        )

    async def low(_: int | None) -> str:
        return listing(5, "low")

    async def high(_: int | None) -> str:
        return listing(50, "high")

    monkeypatch.setattr(scraper, "POPULAR_SOURCES", {"nyaa.si": low, "yts.mx": high})
    torrents = await scraper.popular_torrents()
    assert len(torrents) == 1
    assert torrents[0].seeders == 50
    assert torrents[0].source == "yts.mx"


@pytest.mark.asyncio
async def test_search_torrents_detailed_returns_torrents_and_outcomes(
    monkeypatch: Any,
) -> None:
    monkeypatch.setattr(scraper, "ensure_trackers", _fake_parser(""))

    async def ok(query: str) -> str:
        return f"{CSV_HEADER}\nShow;Anime;1 GB;5;1;0;2026-01-01;magnet:?xt=urn:btih:{'a' * 40}"

    monkeypatch.setattr(scraper, "WEBSITES", {"ok": ok})
    torrents, outcomes = await scraper.search_torrents_detailed("show")
    assert [torrent.filename for torrent in torrents] == ["Show"]
    assert outcomes[0].status == "ok"


@pytest.mark.asyncio
async def test_popular_torrents_per_source(monkeypatch: Any) -> None:
    async def fake_popular_listing() -> str:
        rows = "\n".join(
            f"Name{i};Anime;1 GB;{100 - i};{i};10;2026-01-01;magnet:?xt=urn:btih:{i + 1:040x}&dn=x"
            for i in range(5)
        )
        return f"{CSV_HEADER}\n{rows}"

    monkeypatch.setattr(scraper, "ensure_trackers", _fake_parser(""))
    monkeypatch.setattr(
        scraper,
        "POPULAR_SOURCES",
        {"nyaa.si": lambda _: fake_popular_listing()},
    )

    torrents = await scraper.popular_torrents(per_source=3)
    assert len(torrents) == 3
    assert [t.seeders for t in torrents] == [100, 99, 98]


@pytest.mark.asyncio
async def test_popular_torrents_default_keeps_everything(monkeypatch: Any) -> None:
    async def fake_popular_listing() -> str:
        rows = "\n".join(
            f"Name{i};Anime;1 GB;{100 - i};{i};10;2026-01-01;magnet:?xt=urn:btih:{i + 1:040x}&dn=x"
            for i in range(5)
        )
        return f"{CSV_HEADER}\n{rows}"

    monkeypatch.setattr(scraper, "ensure_trackers", _fake_parser(""))
    monkeypatch.setattr(
        scraper,
        "POPULAR_SOURCES",
        {"nyaa.si": lambda _: fake_popular_listing()},
    )

    torrents = await scraper.popular_torrents()
    assert [t.seeders for t in torrents] == [100, 99, 98, 97, 96]


@pytest.mark.asyncio
async def test_popular_torrents_skips_failing_source(monkeypatch: Any) -> None:
    def broken(_: int | None) -> Any:
        raise RuntimeError("boom")

    async def ok(_: int | None) -> str:
        return f"{CSV_HEADER}\nGood;Anime;1 GB;7;2;10;2026-01-01;magnet:?xt=urn:btih:{'a' * 40}&dn=x"

    monkeypatch.setattr(scraper, "ensure_trackers", _fake_parser(""))
    monkeypatch.setattr(scraper, "POPULAR_SOURCES", {"bad.example": broken, "ok": ok})
    assert [t.filename for t in await scraper.popular_torrents()] == ["Good"]


@pytest.mark.asyncio
async def test_popular_torrents_skips_unparsable_listing(monkeypatch: Any) -> None:
    async def garbage(_: int | None) -> str:
        return ""  # no header line -> extraction raises for this source

    async def ok(_: int | None) -> str:
        return f"{CSV_HEADER}\nGood;Anime;1 GB;7;2;10;2026-01-01;magnet:?xt=urn:btih:{'a' * 40}&dn=x"

    monkeypatch.setattr(scraper, "ensure_trackers", _fake_parser(""))
    monkeypatch.setattr(scraper, "POPULAR_SOURCES", {"bad.example": garbage, "ok": ok})
    assert [t.filename for t in await scraper.popular_torrents()] == ["Good"]


@pytest.mark.asyncio
async def test_popular_source_cache_hit_avoids_refetch() -> None:
    calls: list[int | None] = []

    async def fetch(per: int | None) -> str:
        calls.append(per)
        return f"{CSV_HEADER}\nA;Anime;1 GB;9;0;0;2026-01-01;magnet:?xt=urn:btih:{'a' * 40}&dn=x"

    first = await scraper._popular_source("s.example", fetch, 5)
    second = await scraper._popular_source("s.example", fetch, 5)
    assert first == second
    assert calls == [5]


@pytest.mark.asyncio
async def test_popular_source_larger_request_bypasses_smaller_cache() -> None:
    calls: list[int | None] = []

    async def fetch(per: int | None) -> str:
        calls.append(per)
        return f"{CSV_HEADER}\nA;Anime;1 GB;9;0;0;2026-01-01;magnet:?xt=urn:btih:{'a' * 40}&dn=x"

    await scraper._popular_source("s.example", fetch, 5)
    await scraper._popular_source("s.example", fetch, None)
    assert calls == [5, None]


@pytest.mark.asyncio
async def test_popular_source_full_cache_serves_smaller_requests() -> None:
    calls: list[int | None] = []

    async def fetch(per: int | None) -> str:
        calls.append(per)
        return f"{CSV_HEADER}\nA;Anime;1 GB;9;0;0;2026-01-01;magnet:?xt=urn:btih:{'a' * 40}&dn=x"

    first = await scraper._popular_source("s.example", fetch, None)
    second = await scraper._popular_source("s.example", fetch, 3)
    assert first == second
    assert calls == [None]


@pytest.mark.asyncio
async def test_popular_source_refresh_bypasses_fresh_cache() -> None:
    calls: list[int | None] = []

    async def fetch(per: int | None) -> str:
        calls.append(per)
        return f"{CSV_HEADER}\nA;Anime;1 GB;9;0;0;2026-01-01;magnet:?xt=urn:btih:{'a' * 40}&dn=x"

    await scraper._popular_source("s.example", fetch, 5)
    refreshed = await scraper._popular_source("s.example", fetch, 5, refresh=True)
    assert refreshed is not None and "A;" in refreshed
    assert calls == [5, 5]  # the fresh window is ignored on an explicit refresh
    assert scraper._popular_cache["s.example"][1] == 5


@pytest.mark.asyncio
async def test_popular_source_refresh_failure_serves_stale_listing() -> None:
    async def fetch(per: int | None) -> str:
        return f"{CSV_HEADER}\nA;Anime;1 GB;9;0;0;2026-01-01;magnet:?xt=urn:btih:{'a' * 40}&dn=x"

    await scraper._popular_source("s.example", fetch, 5)

    async def broken(per: int | None) -> str:
        raise RuntimeError("boom")

    # A failed refresh keeps the source in the listing with its cached text.
    out = await scraper._popular_source("s.example", broken, 5, refresh=True)
    assert out is not None and "A;" in out
    assert "A;" in scraper._popular_cache["s.example"][2]


@pytest.mark.asyncio
async def test_popular_source_drops_overly_stale_listing() -> None:
    async def fetch(per: int | None) -> str:
        return f"{CSV_HEADER}\nA;Anime;1 GB;9;0;0;2026-01-01;magnet:?xt=urn:btih:{'a' * 40}&dn=x"

    await scraper._popular_source("s.example", fetch, 5)
    fetched_at, used, text = scraper._popular_cache["s.example"]
    scraper._popular_cache["s.example"] = (
        fetched_at - scraper.POPULAR_STALE_MAX - 1,
        used,
        text,
    )

    async def broken(per: int | None) -> str:
        raise RuntimeError("boom")

    assert await scraper._popular_source("s.example", broken, 5, refresh=True) is None


@pytest.mark.asyncio
async def test_popular_source_refresh_failure_without_cache_returns_none() -> None:
    async def broken(per: int | None) -> str:
        raise RuntimeError("boom")

    assert await scraper._popular_source("s.example", broken, 5, refresh=True) is None


@pytest.mark.asyncio
async def test_popular_source_refresh_failure_ignores_uncovering_cache() -> None:
    async def small_fetch(per: int | None) -> str:
        return f"{CSV_HEADER}\nA;Anime;1 GB;9;0;0;2026-01-01;magnet:?xt=urn:btih:{'a' * 40}&dn=x"

    await scraper._popular_source("s.example", small_fetch, 5)

    async def broken(per: int | None) -> str:
        raise RuntimeError("boom")

    # The cached 5-item listing cannot answer a 10-item refresh.
    assert await scraper._popular_source("s.example", broken, 10, refresh=True) is None


@pytest.mark.asyncio
async def test_popular_source_stale_refetches_before_answering() -> None:
    scraper._popular_cache["s.example"] = (
        scraper.time() - scraper.POPULAR_TTL - 60,
        5,
        "SOURCE -> s.example\nstale",
    )

    refreshed: list[int | None] = []

    async def fresh_fetch(per: int | None) -> str:
        refreshed.append(per)
        return "fresh listing"

    out = await scraper._popular_source("s.example", fresh_fetch, 5)
    assert out == "SOURCE -> s.example\nfresh listing"
    assert refreshed == [5]
    assert "fresh listing" in scraper._popular_cache["s.example"][2]


@pytest.mark.asyncio
async def test_popular_source_stale_refetch_failure_serves_stale() -> None:
    scraper._popular_cache["s.example"] = (
        scraper.time() - scraper.POPULAR_TTL - 60,
        5,
        "SOURCE -> s.example\nstale",
    )

    async def broken(per: int | None) -> str:
        raise RuntimeError("boom")

    out = await scraper._popular_source("s.example", broken, 5)
    assert out is not None and "stale" in out


@pytest.mark.asyncio
async def test_popular_source_stale_refetch_replaces_coverage() -> None:
    scraper._popular_cache["s.example"] = (0.0, None, "full listing")

    async def fetch(per: int | None) -> str:
        return "small listing"

    out = await scraper._popular_source("s.example", fetch, 5)
    assert out == "SOURCE -> s.example\nsmall listing"
    assert scraper._popular_cache["s.example"][1] == 5


@pytest.mark.asyncio
async def test_popular_torrents_reuses_fresh_sources(monkeypatch: Any) -> None:
    calls: list[int | None] = []

    async def listing(per: int | None) -> str:
        calls.append(per)
        return f"{CSV_HEADER}\nGood;Anime;1 GB;7;2;10;2026-01-01;magnet:?xt=urn:btih:{'a' * 40}&dn=x"

    monkeypatch.setattr(scraper, "ensure_trackers", _fake_parser(""))
    monkeypatch.setattr(scraper, "POPULAR_SOURCES", {"ok": listing})
    assert [t.filename for t in await scraper.popular_torrents(per_source=5)] == [
        "Good"
    ]
    assert [t.filename for t in await scraper.popular_torrents(per_source=5)] == [
        "Good"
    ]
    assert calls == [5]  # second call served from the per-source cache


@pytest.mark.asyncio
async def test_popular_torrents_refresh_forces_refetch(monkeypatch: Any) -> None:
    calls: list[int | None] = []

    async def listing(per: int | None) -> str:
        calls.append(per)
        return f"{CSV_HEADER}\nGood;Anime;1 GB;7;2;10;2026-01-01;magnet:?xt=urn:btih:{'a' * 40}&dn=x"

    monkeypatch.setattr(scraper, "ensure_trackers", _fake_parser(""))
    monkeypatch.setattr(scraper, "POPULAR_SOURCES", {"ok": listing})
    await scraper.popular_torrents(per_source=5)
    await scraper.popular_torrents(per_source=5, refresh=True)
    assert calls == [5, 5]  # refresh re-asks the source
    await scraper.popular_torrents(per_source=5)
    assert calls == [5, 5]  # and the refreshed listing is cached again


@pytest.mark.asyncio
async def test_scrape_torrents_filters_sources(monkeypatch: Any) -> None:
    monkeypatch.setattr(scraper, "ensure_trackers", _fake_parser(""))

    async def fake_parser(query: str) -> str:
        return f"{CSV_HEADER}\nresult;{query}"

    monkeypatch.setitem(scraper.WEBSITES, "nyaa.si", fake_parser)
    results, _ = await scraper.scrape_torrents_detailed("test", sources=["nyaa.si"])
    assert len(results) == 1
    assert results[0].startswith("SOURCE -> nyaa.si")


@pytest.mark.asyncio
async def test_search_torrents_success(monkeypatch: Any) -> None:
    text = f"SOURCE -> nyaa.si\n{CSV_HEADER}\nShow;Anime;1 GB;5;2;10;2026-01-01;magnet:?xt=urn:btih:abcdef&dn=x"

    async def fake_scrape(
        query: str, sources: list[str] | None = None
    ) -> tuple[list[str], tuple[Any, ...]]:
        return [text], ()

    monkeypatch.setattr(scraper, "scrape_torrents_detailed", fake_scrape)
    torrents = await scraper.search_torrents("show")
    assert len(torrents) == 1
    assert torrents[0].filename == "Show"
    assert torrents[0].source == "nyaa.si"


@pytest.mark.asyncio
async def test_search_torrents_extraction_failure_returns_empty(
    monkeypatch: Any, caplog: Any
) -> None:
    async def fake_scrape(
        query: str, sources: list[str] | None = None
    ) -> tuple[list[str], tuple[Any, ...]]:
        return ["SOURCE -> nyaa.si\njunk"], ()

    monkeypatch.setattr(scraper, "scrape_torrents_detailed", fake_scrape)
    monkeypatch.setattr(scraper, "extract_torrents", _raise_runtime_error)
    with caplog.at_level("WARNING", logger="Torrent Search"):
        assert await scraper.search_torrents("show") == []
    assert "Failed to extract results" in caplog.text


def _raise_runtime_error(_texts: list[str]) -> list[Any]:
    raise RuntimeError("parse failure")
