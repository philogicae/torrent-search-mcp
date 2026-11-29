import logging
from asyncio import Task, create_task, shield
from collections.abc import Callable, Coroutine
from contextlib import suppress
from hashlib import sha256
from os import getenv
from sys import argv
from typing import Any, ClassVar

from aiocache import cached

from .models import Cache, Torrent, dedupe_torrents
from .scraper import (
    POPULAR_TTL,
    WEBSITES,
    SourceOutcome,
    search_torrents_detailed,
)
from .scraper import popular_torrents as scrape_popular_torrents

logger = logging.getLogger("Torrent Search")


SOURCES: list[str] = list(WEBSITES.keys())
EXCLUDE_SOURCES: list[str] = []
_excluded_env = getenv("EXCLUDE_SOURCES")
if _excluded_env:
    EXCLUDE_SOURCES = [s.strip() for s in _excluded_env.split(",") if s.strip()]
    SOURCES = [s for s in SOURCES if s not in set(EXCLUDE_SOURCES)]

# Scraping keys -> domains shown to users. Data keeps flowing through the
# original mirrors/APIs; only the displayed names are normalized.
SOURCE_DISPLAY_NAMES: dict[str, str] = {
    "apibay.org": "thepiratebay.org",
    "yts.mx": "yts.vg",
}


def display_source(name: str) -> str:
    """Public domain for a scraping key (unchanged when not aliased)."""
    return SOURCE_DISPLAY_NAMES.get(name, name)


def displayed_sources(names: list[str]) -> list[str]:
    """Display names for scraping keys, deduplicated in order."""
    seen: list[str] = []
    for name in names:
        shown = display_source(name)
        if shown not in seen:
            seen.append(shown)
    return seen


def _prepare_search_results(
    torrents: list[Torrent],
    query: str,
    max_items: int | None,
    per_source: int | None,
) -> list[Torrent]:
    torrents = dedupe_torrents(torrents)
    if per_source is not None:
        grouped: dict[str, list[Torrent]] = {}
        for torrent in torrents:
            grouped.setdefault(torrent.source or "", []).append(torrent)
        spread: list[Torrent] = []
        for group in grouped.values():
            group.sort(
                key=lambda torrent: torrent.seeders + torrent.leechers, reverse=True
            )
            spread.extend(group[:per_source])
        torrents = spread
    torrents = sorted(
        torrents, key=lambda torrent: torrent.seeders + torrent.leechers, reverse=True
    )
    if max_items is not None:
        torrents = torrents[:max_items]
    prepared = [torrent.model_copy(deep=True) for torrent in torrents]
    for torrent in prepared:
        torrent.source = display_source(torrent.source or "")
        torrent.prepend_info(query, max_items if max_items is not None else 0)
    return prepared


def _prepare_popular_results(
    torrents: list[Torrent], per_source: int | None
) -> list[Torrent]:
    prepared = [torrent.model_copy(deep=True) for torrent in torrents]
    for torrent in prepared:
        torrent.source = display_source(torrent.source or "")
        torrent.prepend_info("", per_source or 0)
    return prepared


def _matches_reference(torrent: Torrent, source: str, ref_id: str) -> bool:
    if display_source(torrent.source or "") != display_source(source):
        return False
    if torrent.info_hash == ref_id:
        return True
    return (
        torrent.magnet_link is not None
        and sha256(torrent.magnet_link.encode()).hexdigest()[:10] == ref_id
    )


def popular_key_builder(fn: Any, *args: Any, **kwargs: Any) -> str:
    """Build the aiocache key for the popular listing (``per_source`` only).

    aiocache calls ``key_builder(fn, *call_args)``; for the decorated bound
    method ``args[0]`` is ``self``, so the limit comes from ``args[1]`` or
    the ``per_source`` keyword - both spellings share one cache entry.
    """
    per_source = args[1] if len(args) > 1 else kwargs.get("per_source", 20)
    return str({"fn": getattr(fn, "__qualname__", ""), "per_source": per_source})


class TorrentSearchApi:
    """A client for searching torrents."""

    CACHE: Cache = Cache()
    _inflight: ClassVar[dict[str, Task[Any]]] = {}

    async def _single_flight(
        self, key: str, factory: Callable[[], Coroutine[Any, Any, Any]]
    ) -> Any:
        """Coalesce concurrent identical cold misses into one task."""
        existing = self._inflight.get(key)
        if existing is not None:
            return await shield(existing)
        task = create_task(factory())
        self._inflight[key] = task

        def discard(finished: Task[Any]) -> None:
            if self._inflight.get(key) is task:
                self._inflight.pop(key, None)
            if not finished.cancelled():
                finished.exception()

        task.add_done_callback(discard)
        return await shield(task)

    def available_sources(self) -> list[str]:
        """Get the list of available torrent sources (display domains)."""
        return displayed_sources(SOURCES)

    async def search_torrents_with_outcomes(
        self,
        query: str,
        max_items: int | None = 20,
        per_source: int | None = None,
    ) -> tuple[list[Torrent], tuple[SourceOutcome, ...]]:
        """
        Search for torrents on available sources.

        Searches are not cached: new torrents can appear at any time. The
        results are still stored in the 1-hour torrent cache so that
        ``get_torrent`` can resolve magnet links without re-scraping.

        Args:
            query: Search query.
            max_items: Maximum number of items to return (None = no global cap).
            per_source: Optional maximum number of results kept per source,
                ranked by swarm health. Spreads results across providers
                instead of applying a global cap only. None disables the spread.

        Returns:
            A list of torrent results.
        """
        if len(query) > 200:
            raise ValueError("query must contain at most 200 characters")
        if max_items is not None and not 1 <= max_items <= 200:
            raise ValueError("max_items must be between 1 and 200")
        if per_source is not None and not 1 <= per_source <= 200:
            raise ValueError("per_source must be between 1 and 200")
        query = " ".join(query.split()).lower()
        found_torrents, outcomes = await self._single_flight(
            f"search:{query}",
            lambda: search_torrents_detailed(query, SOURCES),
        )
        found_torrents = _prepare_search_results(
            found_torrents, query, max_items, per_source
        )
        self.CACHE.clean()  # Clean cache routine
        self.CACHE.update(found_torrents)
        return found_torrents, outcomes

    async def search_torrents(
        self,
        query: str,
        max_items: int | None = 20,
        per_source: int | None = None,
    ) -> list[Torrent]:
        """Search torrents and return only the result list."""
        torrents, _ = await self.search_torrents_with_outcomes(
            query, max_items, per_source
        )
        return torrents

    @cached(ttl=POPULAR_TTL, key_builder=popular_key_builder)  # 5min
    async def _popular_cached(self, per_source: int | None = 20) -> list[Torrent]:
        """Five-minute cache front-end for :meth:`popular_torrents`."""
        return await self._popular_listing(per_source)

    async def _popular_listing(
        self, per_source: int | None, refresh: bool = False
    ) -> list[Torrent]:
        found_torrents = await self._single_flight(
            # Refreshes never coalesce with a cached scrape already running.
            f"popular:{per_source}:{refresh}",
            lambda: scrape_popular_torrents(
                sources=SOURCES, per_source=per_source, refresh=refresh
            ),
        )
        found_torrents = _prepare_popular_results(found_torrents, per_source)
        self.CACHE.clean()  # Clean cache routine
        self.CACHE.update(found_torrents)
        return found_torrents

    async def popular_torrents(
        self,
        per_source: int | None = 20,
        refresh: bool = False,
    ) -> list[Torrent]:
        """
        Get the most popular torrents per source with a top listing.

        Args:
            per_source: Optional maximum number of results kept per source
                (best first). None keeps everything the source returned.
            refresh: When true, the 5-minute listing cache is dropped and every
                source is asked for a new listing (used by the Web UI POPULAR
                button); the aggregate cache is rebuilt on the next regular
                call from the refreshed per-source listings.

        Returns:
            A list of torrent results ranked by seeders + leechers.
        """
        if refresh:
            await type(self)._popular_cached.cache.clear()
            return await self._popular_listing(per_source, refresh=True)
        return await self._popular_cached(per_source)

    async def get_torrent(self, torrent_id: str) -> str | None:
        """
        Get the magnet link for a previously found torrent.

        Args:
            torrent_id: The ID of the torrent.

        Returns:
            The magnet link as a string, else None.
        """
        found_torrent: Torrent | None = self.CACHE.get(torrent_id)

        query, source, ref_id = "", "", ""
        with suppress(Exception):
            query, encoded_max, source, ref_id = Torrent.extract_info(torrent_id)
            if len(query) > 200 or encoded_max < 0 or encoded_max > 200:
                return None
        if not query and not found_torrent:
            # Garbage ids, or popular-listing ids whose cache entry expired
            # (they carry no query marker and cannot be re-searched).
            logger.warning("Invalid torrent ID (%d chars).", len(torrent_id))
            return None

        if not found_torrent:  # Missing or uncached
            torrents: list[Torrent] = await self.search_torrents(query, None)
            found_torrent = next(
                (
                    torrent
                    for torrent in torrents
                    if torrent.id == torrent_id
                    or _matches_reference(torrent, source, ref_id)
                ),
                None,
            )

        self.CACHE.clean()  # Clean cache routine

        if found_torrent and found_torrent.magnet_link:
            return found_torrent.magnet_link
        return None

    async def cli(self, query: str | None = None) -> None:
        """
        Command line interface for the API.
        """
        query = query or (argv[1] if len(argv) > 1 else None)
        if query:
            found_torrents: list[Torrent] = await self.search_torrents(
                query, max_items=100
            )
            if found_torrents:
                found_sources = set()
                for t in found_torrents:
                    found_sources.add(t.source)
                    print(
                        f"{t.id} ({t.seeders}|{t.leechers}|{t.downloads}) - {t.filename}"
                    )
                print(f"Fetching: {found_torrents[0].id}")
                print(f"Result: {await self.get_torrent(found_torrents[0].id)}")
                print(
                    f"Found Sources (Excluded: {EXCLUDE_SOURCES}): {found_sources} | Found Torrents: {len(found_torrents)}"
                )
            else:
                print("No torrents found")
        else:
            print("Please provide a search query.")
