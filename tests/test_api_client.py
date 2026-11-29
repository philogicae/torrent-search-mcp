"""Unit tests for TorrentSearchApi: search, get, cache and CLI."""

import asyncio
from base64 import b32encode
from hashlib import sha256
from typing import Any
from urllib.parse import parse_qs, quote, urlsplit

import pytest

from torrent_search.wrapper import api_client as ac
from torrent_search.wrapper.models import Torrent
from torrent_search.wrapper.utils import Compress62


def _torrent(seeders: int, magnet: str, source: str = "nyaa.si") -> Torrent:
    return Torrent.format(
        filename="Show S01E01 1080p",
        size="1.2 GiB",
        seeders=seeders,
        leechers=0,
        date="2026-01-01",
        magnet_link=magnet,
        source=source,
    )


def _report(fn: Any) -> Any:
    async def detailed(
        query: str, sources: list[str] | None = None
    ) -> tuple[list[Torrent], tuple[Any, ...]]:
        return await fn(query, sources), ()

    return detailed


def test_available_sources() -> None:
    api = ac.TorrentSearchApi()
    assert api.available_sources() == ac.displayed_sources(ac.SOURCES)
    # Scraping keys are aliased to public domains, deduplicated in order.
    assert "yts.vg" in api.available_sources()
    assert "yts.mx" not in api.available_sources()
    assert "apibay.org" not in api.available_sources()
    assert "nyaa.si" in ac.SOURCES


def test_popular_key_builder_maps_argument_styles_alike() -> None:
    positional = ac.popular_key_builder("fn", object(), 10)
    by_kwargs = ac.popular_key_builder("fn", object(), per_source=10)
    assert positional == by_kwargs
    # The default per_source is part of the key too, and values never collide.
    default = ac.popular_key_builder("fn", object())
    assert default == ac.popular_key_builder("fn", object(), per_source=20)
    assert len({positional, default, ac.popular_key_builder("fn", object(), 7)}) == 3


def test_extract_info_tolerates_dashes_in_ref_id() -> None:
    torrent_id = f"{Compress62.compress('sample show')}-10-nyaa.si-abc-def"
    query, max_items, source, ref_id = Torrent.extract_info(torrent_id)
    assert (query, max_items, source, ref_id) == (
        "sample show",
        10,
        "nyaa.si",
        "abc-def",
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("query", "max_items", "per_source"),
    [("x" * 201, 20, None), ("show", 1000, None), ("show", 20, 0)],
)
async def test_search_rejects_out_of_range_arguments(
    query: str, max_items: int | None, per_source: int | None
) -> None:
    with pytest.raises(ValueError):
        await ac.TorrentSearchApi().search_torrents(query, max_items, per_source)


@pytest.mark.asyncio
async def test_search_sorts_truncates_and_stores_in_id_cache(
    monkeypatch: Any,
) -> None:
    calls: list[str] = []

    async def fake_search(
        query: str, sources: list[str] | None = None
    ) -> list[Torrent]:
        calls.append(query)
        return [
            _torrent(1, f"magnet:?xt=urn:btih:{'a' * 40}&dn=1"),
            _torrent(99, f"magnet:?xt=urn:btih:{'b' * 40}&dn=2"),
            _torrent(50, f"magnet:?xt=urn:btih:{'c' * 40}&dn=3"),
        ]

    monkeypatch.setattr(ac, "search_torrents_detailed", _report(fake_search))
    api = ac.TorrentSearchApi()
    results = await api.search_torrents("unique query 42", max_items=2)
    assert len(results) == 2
    assert [t.seeders for t in results] == [99, 50]  # sorted desc
    assert results[0].id.startswith(f"{Compress62.compress('unique query 42')}-2-")
    assert api.CACHE.get(results[0].id) is not None

    # Search results are never cached; a second call re-scrapes.
    await api.search_torrents("unique query 42", max_items=2)
    assert calls == ["unique query 42", "unique query 42"]


@pytest.mark.asyncio
async def test_search_returns_source_outcomes(monkeypatch: Any) -> None:
    outcomes = (
        ac.SourceOutcome("nyaa.si", "ok", 1),
        ac.SourceOutcome("yts.mx", "timeout"),
    )

    async def fake_search(
        query: str, sources: list[str] | None = None
    ) -> tuple[list[Torrent], tuple[Any, ...]]:
        return [_torrent(5, f"magnet:?xt=urn:btih:{'a' * 40}&dn=1")], outcomes

    monkeypatch.setattr(ac, "search_torrents_detailed", fake_search)
    torrents, returned = await ac.TorrentSearchApi().search_torrents_with_outcomes(
        "outcome query"
    )
    assert len(torrents) == 1
    assert returned == outcomes


@pytest.mark.asyncio
async def test_search_coalesces_limits_without_sharing_mutable_results(
    monkeypatch: Any,
) -> None:
    started = asyncio.Event()
    release = asyncio.Event()
    calls = 0
    scraped = _torrent(5, f"magnet:?xt=urn:btih:{'a' * 40}&dn=1")
    original_id = scraped.id

    async def fake_search(
        query: str, sources: list[str] | None = None
    ) -> list[Torrent]:
        nonlocal calls
        calls += 1
        started.set()
        await release.wait()
        return [scraped]

    monkeypatch.setattr(ac, "search_torrents_detailed", _report(fake_search))
    api = ac.TorrentSearchApi()
    first = asyncio.create_task(api.search_torrents("shared query", max_items=1))
    await started.wait()
    second = asyncio.create_task(api.search_torrents("shared query", max_items=2))
    await asyncio.sleep(0)
    release.set()
    first_results, second_results = await asyncio.gather(first, second)

    assert calls == 1
    assert "-1-nyaa.si-" in first_results[0].id
    assert "-2-nyaa.si-" in second_results[0].id
    assert first_results[0] is not second_results[0]
    assert scraped.id == original_id


@pytest.mark.asyncio
async def test_single_flight_survives_creator_cancellation(
    monkeypatch: Any,
) -> None:
    started = asyncio.Event()
    release = asyncio.Event()
    calls = 0

    async def fake_search(
        query: str, sources: list[str] | None = None
    ) -> list[Torrent]:
        nonlocal calls
        calls += 1
        started.set()
        await release.wait()
        return [_torrent(5, f"magnet:?xt=urn:btih:{'a' * 40}&dn=1")]

    monkeypatch.setattr(ac, "search_torrents_detailed", _report(fake_search))
    api = ac.TorrentSearchApi()
    creator = asyncio.create_task(api.search_torrents("cancel query"))
    await started.wait()
    waiter = asyncio.create_task(api.search_torrents("cancel query"))
    await asyncio.sleep(0)
    creator.cancel()
    with pytest.raises(asyncio.CancelledError):
        await creator

    release.set()
    results = await waiter
    assert calls == 1
    assert len(results) == 1
    await asyncio.sleep(0)
    assert "search:cancel query" not in api._inflight


@pytest.mark.asyncio
async def test_single_flight_propagates_shared_failure_and_cleans_up(
    monkeypatch: Any,
) -> None:
    started = asyncio.Event()
    release = asyncio.Event()
    calls = 0

    async def fake_search(
        query: str, sources: list[str] | None = None
    ) -> list[Torrent]:
        nonlocal calls
        calls += 1
        started.set()
        await release.wait()
        raise RuntimeError("source failed")

    monkeypatch.setattr(ac, "search_torrents_detailed", _report(fake_search))
    api = ac.TorrentSearchApi()
    first = asyncio.create_task(api.search_torrents("failed query"))
    await started.wait()
    second = asyncio.create_task(api.search_torrents("failed query"))
    await asyncio.sleep(0)
    release.set()
    results = await asyncio.gather(first, second, return_exceptions=True)

    assert calls == 1
    assert all(isinstance(result, RuntimeError) for result in results)
    await asyncio.sleep(0)
    assert "search:failed query" not in api._inflight


@pytest.mark.asyncio
async def test_search_is_not_cached(monkeypatch: Any) -> None:
    """Search results must not be served from any persistent cache."""
    calls: list[str] = []

    async def fake_search(
        query: str, sources: list[str] | None = None
    ) -> list[Torrent]:
        calls.append(query)
        return [_torrent(5, f"magnet:?xt=urn:btih:{'a' * 40}&dn=1")]

    monkeypatch.setattr(ac, "search_torrents_detailed", _report(fake_search))
    api = ac.TorrentSearchApi()
    await api.search_torrents("uncached query")
    await api.search_torrents("uncached query")
    await api.search_torrents("uncached query")
    assert len(calls) == 3


@pytest.mark.asyncio
async def test_search_lowercases_query_before_scraping(monkeypatch: Any) -> None:
    """Mixed-case queries must reach sources lowercased (some sites need it)."""
    seen: list[str] = []

    async def fake_search(
        query: str, sources: list[str] | None = None
    ) -> list[Torrent]:
        seen.append(query)
        return [_torrent(5, f"magnet:?xt=urn:btih:{'a' * 40}&dn=1")]

    monkeypatch.setattr(ac, "search_torrents_detailed", _report(fake_search))
    api = ac.TorrentSearchApi()
    torrents = await api.search_torrents("  MiXeD \t CaSe  ")
    assert seen == ["mixed case"]
    # Ids embed the normalized query, so get_torrent re-searches stay lowercase.
    query, _, _, _ = Torrent.extract_info(torrents[0].id)
    assert query == "mixed case"


@pytest.mark.asyncio
async def test_unsafe_source_id_round_trips(monkeypatch: Any) -> None:
    async def fake_search(
        query: str, sources: list[str] | None = None
    ) -> list[Torrent]:
        return [
            _torrent(
                5,
                f"magnet:?xt=urn:btih:{'a' * 40}&dn=1",
                source="unsafe source/béta",
            )
        ]

    monkeypatch.setattr(ac, "search_torrents_detailed", _report(fake_search))
    api = ac.TorrentSearchApi()
    torrents = await api.search_torrents("roundtrip", max_items=5)
    torrent_id = torrents[0].id
    assert "/" not in torrent_id and " " not in torrent_id
    assert await api.get_torrent(torrent_id) == torrents[0].magnet_link


@pytest.mark.asyncio
async def test_search_per_source_spreads_across_sources(monkeypatch: Any) -> None:
    async def fake_search(
        query: str, sources: list[str] | None = None
    ) -> list[Torrent]:
        return [
            _torrent(90, f"magnet:?xt=urn:btih:{'a' * 40}&dn=1", source="nyaa.si"),
            _torrent(30, f"magnet:?xt=urn:btih:{'b' * 40}&dn=2", source="nyaa.si"),
            _torrent(20, f"magnet:?xt=urn:btih:{'c' * 40}&dn=3", source="yts.vg"),
        ]

    monkeypatch.setattr(ac, "search_torrents_detailed", _report(fake_search))
    api = ac.TorrentSearchApi()

    # per_source=1 keeps the healthiest result of each source, no global cap.
    spread = await api.search_torrents("spread query", max_items=None, per_source=1)
    assert [t.source for t in spread] == ["nyaa.si", "yts.vg"]
    assert [t.seeders for t in spread] == [90, 20]

    # per_source respects the global cap when max_items is also provided.
    picked = await api.search_torrents("spread query", per_source=2)
    assert [t.seeders for t in picked] == [90, 30, 20]


@pytest.mark.asyncio
async def test_get_torrent_from_cache(monkeypatch: Any) -> None:
    async def fake_search(
        query: str, sources: list[str] | None = None
    ) -> list[Torrent]:
        return [_torrent(5, f"magnet:?xt=urn:btih:{'a' * 40}&dn=1")]

    monkeypatch.setattr(ac, "search_torrents_detailed", _report(fake_search))
    api = ac.TorrentSearchApi()
    torrents = await api.search_torrents("cached query", max_items=10)
    torrent_id = torrents[0].id
    assert await api.get_torrent(torrent_id) == torrents[0].magnet_link


@pytest.mark.asyncio
async def test_get_torrent_researches_when_missing(monkeypatch: Any) -> None:
    async def fake_search(
        query: str, sources: list[str] | None = None
    ) -> list[Torrent]:
        return [_torrent(5, f"magnet:?xt=urn:btih:{'a' * 40}&dn=1")]

    monkeypatch.setattr(ac, "search_torrents_detailed", _report(fake_search))
    api = ac.TorrentSearchApi()
    torrents = await api.search_torrents("researched query", max_items=10)
    torrent_id = torrents[0].id
    api.CACHE.cache.clear()
    assert await api.get_torrent(torrent_id) == torrents[0].magnet_link


@pytest.mark.asyncio
async def test_search_dedupes_same_info_hash_across_sources(
    monkeypatch: Any,
) -> None:
    async def fake_search(
        query: str, sources: list[str] | None = None
    ) -> list[Torrent]:
        return [
            _torrent(5, f"magnet:?xt=urn:btih:{'a' * 40}&dn=low", source="nyaa.si"),
            _torrent(50, f"magnet:?xt=urn:btih:{'a' * 40}&dn=high", source="yts.mx"),
        ]

    monkeypatch.setattr(ac, "search_torrents_detailed", _report(fake_search))
    api = ac.TorrentSearchApi()
    torrents = await api.search_torrents("dedupe query")
    assert len(torrents) == 1
    assert torrents[0].source == "yts.vg"
    assert torrents[0].seeders == 50


@pytest.mark.asyncio
async def test_search_dedupe_canonicalizes_hash_and_merges_trackers(
    monkeypatch: Any,
) -> None:
    info_hash = "ab" * 20
    base32 = b32encode(bytes.fromhex(info_hash)).decode()
    public_tracker = "udp://public.example:80/announce"
    private_tracker = "udp://private.example:80/announce?passkey=secret"
    primary = (
        f"magnet:?xt=urn:btih:{info_hash}&dn=Show&xl=1000&ws=2"
        f"&tr={quote(public_tracker, safe='')}"
    )
    secondary = (
        f"magnet:?xt=urn:btih:{base32}&dn=Show&xl=2000&ws=3"
        f"&tr={quote(public_tracker, safe='')}"
        f"&tr={quote(private_tracker, safe='')}"
        "&tr=javascript%3Aalert(1)"
    )

    async def fake_search(
        query: str, sources: list[str] | None = None
    ) -> list[Torrent]:
        return [
            _torrent(5, primary, source="nyaa.si"),
            _torrent(50, secondary, source="yts.mx"),
        ]

    monkeypatch.setattr(ac, "search_torrents_detailed", _report(fake_search))
    results = await ac.TorrentSearchApi().search_torrents("merge query")

    assert len(results) == 1
    assert results[0].source == "yts.vg"
    params = parse_qs(urlsplit(results[0].magnet_link or "").query)
    assert params["xt"] == [f"urn:btih:{base32}"]
    assert results[0].info_hash == info_hash
    assert params["xl"] == ["2000"]
    assert params["ws"] == ["3"]
    assert params["tr"] == [public_tracker, private_tracker]


@pytest.mark.asyncio
async def test_get_torrent_researches_uncapped_for_per_source_search(
    monkeypatch: Any,
) -> None:
    seen: list[int | None] = []
    api = ac.TorrentSearchApi()
    torrent = _torrent(5, f"magnet:?xt=urn:btih:{'a' * 40}&dn=1")
    torrent.prepend_info("spread query", 0)

    async def fake_search(
        query: str, max_items: int | None = 20, per_source: int | None = None
    ) -> list[Torrent]:
        seen.append(max_items)
        return [torrent]

    monkeypatch.setattr(api, "search_torrents", fake_search)
    assert await api.get_torrent(torrent.id) == torrent.magnet_link
    assert seen == [None]


@pytest.mark.asyncio
async def test_get_torrent_finds_spread_result_after_cache_miss(
    monkeypatch: Any,
) -> None:
    magnet = f"magnet:?xt=urn:btih:{'a' * 40}&dn=1"
    requested = _torrent(5, magnet, source="yts.vg")
    requested.prepend_info("spread query", 2)
    seen: list[int | None] = []

    async def fake_search(
        query: str, max_items: int | None = 20, per_source: int | None = None
    ) -> list[Torrent]:
        seen.append(max_items)
        return [_torrent(5, magnet, source="yts.vg")]

    api = ac.TorrentSearchApi()
    monkeypatch.setattr(api, "search_torrents", fake_search)
    assert await api.get_torrent(requested.id) == magnet
    assert seen == [None]


@pytest.mark.asyncio
async def test_get_torrent_accepts_legacy_magnet_reference(monkeypatch: Any) -> None:
    magnet = f"magnet:?xt=urn:btih:{'a' * 40}&dn=legacy"
    legacy_ref = sha256(magnet.encode()).hexdigest()[:10]
    torrent_id = f"{Compress62.compress('legacy query')}-10-nyaa.si-{legacy_ref}"

    async def fake_search(
        query: str, max_items: int | None = 20, per_source: int | None = None
    ) -> list[Torrent]:
        return [_torrent(5, magnet)]

    api = ac.TorrentSearchApi()
    monkeypatch.setattr(api, "search_torrents", fake_search)
    assert await api.get_torrent(torrent_id) == magnet


def test_reference_match_rejects_other_sources() -> None:
    torrent = _torrent(5, f"magnet:?xt=urn:btih:{'a' * 40}&dn=1")
    assert not ac._matches_reference(torrent, "yts.vg", "a" * 40)


@pytest.mark.asyncio
async def test_get_torrent_rejects_overlong_query_id(monkeypatch: Any) -> None:
    async def fake_search(
        query: str, max_items: int | None = 20, per_source: int | None = None
    ) -> list[Torrent]:
        raise AssertionError("search must not run for an invalid id")

    api = ac.TorrentSearchApi()
    monkeypatch.setattr(api, "search_torrents", fake_search)
    torrent_id = f"{Compress62.compress('A' * 201)}-0-nyaa.si-{'a' * 40}"
    assert await api.get_torrent(torrent_id) is None


@pytest.mark.asyncio
async def test_get_torrent_invalid_id_returns_none() -> None:
    api = ac.TorrentSearchApi()
    assert await api.get_torrent("not-an-id") is None


@pytest.mark.asyncio
async def test_get_torrent_valid_id_but_not_found(monkeypatch: Any) -> None:
    async def fake_search(
        query: str, sources: list[str] | None = None
    ) -> list[Torrent]:
        return []

    monkeypatch.setattr(ac, "search_torrents_detailed", _report(fake_search))
    api = ac.TorrentSearchApi()
    torrent = _torrent(5, f"magnet:?xt=urn:btih:{'a' * 40}&dn=1")
    torrent.prepend_info("vanished", 10)
    assert await api.get_torrent(torrent.id) is None


def test_exclude_sources_env(monkeypatch: Any) -> None:
    import importlib

    monkeypatch.setenv("EXCLUDE_SOURCES", "nyaa.si, eztvx.to ")
    reloaded = importlib.reload(ac)
    assert "nyaa.si" not in reloaded.SOURCES
    assert "eztvx.to" not in reloaded.SOURCES
    assert set(reloaded.EXCLUDE_SOURCES) == {"nyaa.si", "eztvx.to"}
    monkeypatch.delenv("EXCLUDE_SOURCES")
    importlib.reload(ac)  # restore without env
    assert "nyaa.si" in ac.SOURCES


@pytest.mark.asyncio
async def test_cli_with_query(monkeypatch: Any, capsys: Any) -> None:
    async def fake_search(
        query: str, sources: list[str] | None = None
    ) -> list[Torrent]:
        return [_torrent(5, f"magnet:?xt=urn:btih:{'a' * 40}&dn=1")]

    async def fake_get(torrent_id: str) -> str | None:
        return "magnet:?xt=urn:btih:aaaa"

    monkeypatch.setattr(ac, "search_torrents_detailed", _report(fake_search))
    api = ac.TorrentSearchApi()
    monkeypatch.setattr(api, "get_torrent", fake_get)
    await api.cli("sample show")
    out = capsys.readouterr().out
    assert "Found Sources" in out
    assert "Result:" in out


@pytest.mark.asyncio
async def test_cli_no_results(monkeypatch: Any, capsys: Any) -> None:
    async def fake_search(
        query: str, sources: list[str] | None = None
    ) -> list[Torrent]:
        return []

    monkeypatch.setattr(ac, "search_torrents_detailed", _report(fake_search))
    await ac.TorrentSearchApi().cli("nothing here")
    assert "No torrents found" in capsys.readouterr().out


@pytest.mark.asyncio
async def test_cli_without_query(monkeypatch: Any, capsys: Any) -> None:
    monkeypatch.setattr(ac, "argv", ["prog"])
    await ac.TorrentSearchApi().cli()
    assert "Please provide a search query." in capsys.readouterr().out


@pytest.mark.asyncio
async def test_popular_torrents_sorts_truncates_and_caches(monkeypatch: Any) -> None:
    async def fake_popular(
        per_source: int | None = 20,
        refresh: bool = False,
        sources: list[str] | None = None,
    ) -> list[Torrent]:
        calls.append(per_source)
        # Order mirrors the scraper layer, which ranks globally before returning
        return [
            _torrent(50, f"magnet:?xt=urn:btih:{'a' * 40}&dn=a", source="nyaa.si"),
            _torrent(20, f"magnet:?xt=urn:btih:{'a' * 40}&dn=b", source="nyaa.si"),
            _torrent(90, f"magnet:?xt=urn:btih:{'a' * 40}&dn=c", source="yts.mx"),
        ]

    calls: list[int | None] = []
    monkeypatch.setattr(ac, "scrape_popular_torrents", fake_popular)
    api = ac.TorrentSearchApi()
    results = await api.popular_torrents(per_source=2)

    assert calls == [2]
    assert len(results) == 3
    assert all(t.id.startswith(f"{Compress62.compress('')}-2-") for t in results)
    assert api.CACHE.get(results[0].id) is not None


@pytest.mark.asyncio
async def test_popular_concurrent_calls_do_not_share_mutable_results(
    monkeypatch: Any,
) -> None:
    started = asyncio.Event()
    release = asyncio.Event()
    scraped = _torrent(5, f"magnet:?xt=urn:btih:{'a' * 40}&dn=1")
    original_id = scraped.id

    async def fake_popular(
        per_source: int | None = 20,
        refresh: bool = False,
        sources: list[str] | None = None,
    ) -> list[Torrent]:
        started.set()
        await release.wait()
        return [scraped]

    monkeypatch.setattr(ac, "scrape_popular_torrents", fake_popular)
    api = ac.TorrentSearchApi()
    first = asyncio.create_task(api.popular_torrents(per_source=2, refresh=True))
    await started.wait()
    second = asyncio.create_task(api.popular_torrents(per_source=2, refresh=True))
    await asyncio.sleep(0)
    release.set()
    first_results, second_results = await asyncio.gather(first, second)

    assert first_results[0].id == second_results[0].id
    assert first_results[0].id.count(f"{Compress62.compress('')}-2-") == 1
    assert first_results[0] is not second_results[0]
    assert scraped.id == original_id


@pytest.mark.asyncio
async def test_popular_uses_filtered_sources(monkeypatch: Any) -> None:
    seen: list[list[str] | None] = []

    async def fake_popular(
        per_source: int | None = 20,
        refresh: bool = False,
        sources: list[str] | None = None,
    ) -> list[Torrent]:
        seen.append(sources)
        return []

    monkeypatch.setattr(ac, "SOURCES", ["yts.mx"])
    monkeypatch.setattr(ac, "scrape_popular_torrents", fake_popular)
    await ac.TorrentSearchApi().popular_torrents(per_source=2, refresh=True)
    assert seen == [["yts.mx"]]


@pytest.mark.asyncio
async def test_popular_torrents_refresh_bypasses_cached_listing(
    monkeypatch: Any,
) -> None:
    refreshes: list[bool] = []

    async def fake_popular(
        per_source: int | None = 20,
        refresh: bool = False,
        sources: list[str] | None = None,
    ) -> list[Torrent]:
        refreshes.append(refresh)
        return [_torrent(5, f"magnet:?xt=urn:btih:{'a' * 40}&dn=a")]

    # The aiocache backend is shared process-wide; start from a clean slate.
    await ac.TorrentSearchApi._popular_cached.cache.clear()
    monkeypatch.setattr(ac, "scrape_popular_torrents", fake_popular)
    api = ac.TorrentSearchApi()
    await api.popular_torrents(per_source=2)
    await api.popular_torrents(per_source=2)  # served by the 5-minute cache
    assert refreshes == [False]

    await api.popular_torrents(per_source=2, refresh=True)  # forces a scrape
    assert refreshes == [False, True]

    # The refresh dropped the aggregate entry, so the next regular call
    # rebuilds it from the refreshed per-source listings.
    await api.popular_torrents(per_source=2)
    assert refreshes == [False, True, False]


@pytest.mark.asyncio
async def test_popular_torrents_default_per_source_is_20(monkeypatch: Any) -> None:
    async def fake_popular(
        per_source: int | None = 20,
        refresh: bool = False,
        sources: list[str] | None = None,
    ) -> list[Torrent]:
        calls.append(per_source)
        return []

    calls: list[int | None] = []
    monkeypatch.setattr(ac, "scrape_popular_torrents", fake_popular)
    await ac.TorrentSearchApi().popular_torrents()
    assert calls == [20]


@pytest.mark.asyncio
async def test_popular_torrents_per_source_cache_key(monkeypatch: Any) -> None:
    """Different per_source values must not collide in the cache."""

    async def fake_popular(
        per_source: int | None = 20,
        refresh: bool = False,
        sources: list[str] | None = None,
    ) -> list[Torrent]:
        calls.append(per_source)
        return []

    calls: list[int | None] = []
    # The aiocache backend is shared process-wide; start from a clean slate.
    await ac.TorrentSearchApi._popular_cached.cache.clear()
    monkeypatch.setattr(ac, "scrape_popular_torrents", fake_popular)
    api = ac.TorrentSearchApi()
    await api.popular_torrents(per_source=2)
    await api.popular_torrents(per_source=7)
    assert calls == [2, 7]


def test_popular_key_builder_scopes_by_function() -> None:
    async def one():
        return None

    async def two():
        return None

    assert ac.popular_key_builder(one) != ac.popular_key_builder(two)
    assert ac.popular_key_builder(one) == ac.popular_key_builder(one)


@pytest.mark.asyncio
async def test_concurrent_cold_misses_coalesce(monkeypatch: Any) -> None:
    """Identical concurrent searches share one scrape (single-flight)."""
    import asyncio

    calls: list[str] = []

    async def fake_search(
        query: str, sources: list[str] | None = None
    ) -> list[Torrent]:
        calls.append(query)
        await asyncio.sleep(0.05)
        return [_torrent(9, f"magnet:?xt=urn:btih:{'d' * 40}&dn=x")]

    monkeypatch.setattr(ac, "search_torrents_detailed", _report(fake_search))
    api = ac.TorrentSearchApi()
    results = await asyncio.gather(
        api.search_torrents("flight query"),
        api.search_torrents("Flight QUERY"),  # single-flight key lowercases
    )
    assert len(calls) == 1  # one underlying scrape for both concurrent callers
    assert results[0] == results[1]

    # Sequential identical searches are not cached and scrape again.
    await api.search_torrents("flight query")
    assert len(calls) == 2
