"""Torrent parsing: source parsers and the CSV text pipeline.

Each parser fetches its source over HTTP and normalizes the results into the
same ';'-separated CSV text, so ``extract_torrents`` handles every source
identically. Parsers are referenced from the ``WEBSITES`` registry in
:mod:`scraper`.
"""

import asyncio
import html
import json
import logging
import re
from collections.abc import Awaitable, Callable, Iterable
from contextlib import suppress
from datetime import date, datetime, timezone
from email.utils import parsedate_to_datetime
from math import isfinite
from re import DOTALL, sub
from typing import Any
from urllib.parse import quote, urljoin, urlsplit

import httpx2

from .models import (
    Torrent,
    is_magnet_link,
    magnet_info_hash,
    normalize_info_hash,
    valid_tracker_url,
)

logger = logging.getLogger("Torrent Search")

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

SourceParser = Callable[[str], Awaitable[str]]

UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
)
TIMEOUT = httpx2.Timeout(connect=5.0, read=15.0, write=5.0, pool=5.0)
MAX_RESPONSE_BYTES = 8 * 1024 * 1024
MAX_REDIRECTS = 5
MAX_MAGNET_LENGTH = 4096
TRACKER_TIMEOUT = 5.0

# Public trackers appended to magnets built from a bare info hash.
TRACKERS = [
    "udp://tracker.opentrackr.org:1337/announce",
    "udp://open.demonii.com:1337/announce",
    "udp://tracker.openbittorrent.com:6969/announce",
    "udp://tracker.torrent.eu.org:451/announce",
    "udp://exodus.desync.com:6969/announce",
    "udp://open.stealth.si:80/announce",
    "udp://tracker.dler.org:6969/announce",
    "http://tracker.opentrackr.org:1337/announce",
    "http://tracker.openbittorrent.com:80/announce",
    "http://tracker.dler.org:6969/announce",
    "https://tracker.tamersunion.org:443/announce",
]

TRACKERS_BEST_URL = (
    "https://raw.githubusercontent.com/ngosang/trackerslist/master/trackers_best.txt"
)
MAX_TRACKERS = 100

CSV_HEADER = (
    "filename;category;size;seeders;leechers;downloads;date;magnet_link;page_url"
)

# ---------------------------------------------------------------------------
# Utilities
# ---------------------------------------------------------------------------

_trackers: list[str] = list(TRACKERS)
_trackers_loaded = False


def _merge_trackers(remote_text: str) -> list[str]:
    """Merge the remote tracker list into the base one, deduplicated."""
    remote = [
        line.strip()
        for line in remote_text.splitlines()
        if line.strip()
        and not line.strip().startswith("#")
        and valid_tracker_url(line.strip())
    ]
    return list(dict.fromkeys(TRACKERS + remote))[:MAX_TRACKERS]


def is_info_hash(value: Any) -> bool:
    """True for a 40-hex or 32-base32 BitTorrent v1 info hash."""
    return normalize_info_hash(value) is not None


async def ensure_trackers() -> None:
    """Enrich TRACKERS with the ngosang trackers list, once per process.

    Falls back to the static TRACKERS on failure. Refresh via restart.
    """
    global _trackers, _trackers_loaded
    if _trackers_loaded:
        return
    _trackers_loaded = True
    try:
        remote = await asyncio.wait_for(_get_text(TRACKERS_BEST_URL), TRACKER_TIMEOUT)
        _trackers = _merge_trackers(remote)
    except Exception as e:  # noqa: BLE001 - static trackers remain available
        logger.warning("Tracker list refresh failed: %s", type(e).__name__)


def build_magnet(info_hash: str, name: str) -> str:
    """Build a magnet URI from an info hash and display name.

    Returns an empty string for invalid hashes so source data can never inject
    extra magnet parameters through the ``xt`` value.
    """
    if not is_info_hash(info_hash):
        return ""
    magnet = f"magnet:?xt=urn:btih:{info_hash}&dn={quote(name, safe='')}"
    for tracker in _trackers:
        parameter = f"&tr={quote(tracker, safe='')}"
        if len(magnet) + len(parameter) > MAX_MAGNET_LENGTH:
            break
        magnet += parameter
    return magnet


def human_size(num_bytes: Any) -> str:
    """Format a byte count as a human-readable string."""
    if isinstance(num_bytes, bool):
        return "N/A"
    try:
        value = float(num_bytes or 0)
    except (OverflowError, TypeError, ValueError):
        return "N/A"
    if not isfinite(value) or value <= 0:
        return "N/A"
    for unit in ("B", "KiB", "MiB", "GiB", "TiB"):
        if value < 1024 or unit == "TiB":
            return f"{value:.1f} {unit}" if unit != "B" else f"{int(value)} B"
        value /= 1024
    return "N/A"  # pragma: no cover - the TiB branch always returns


def _utc_iso(value: datetime) -> str:
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc).isoformat()


def _fmt_timestamp(value: Any) -> str:
    try:
        timestamp = int(value)
    except (OverflowError, ValueError):
        return "N/A"
    if not timestamp:
        return "N/A"
    if abs(timestamp) > 100_000_000_000:
        timestamp //= 1000
    try:
        return datetime.fromtimestamp(timestamp, tz=timezone.utc).isoformat()
    except (OverflowError, OSError, ValueError):
        return "N/A"


def _fmt_date_text(value: str) -> str:
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
        try:
            date.fromisoformat(value)
        except ValueError:
            return "N/A"
        return value
    try:
        return _utc_iso(datetime.fromisoformat(value.replace("Z", "+00:00")))
    except ValueError:
        try:
            return _utc_iso(parsedate_to_datetime(value))
        except (TypeError, ValueError, IndexError):
            return "N/A"


def fmt_date(value: Any) -> str:
    """Format a unix timestamp, ISO-8601 or RFC-822 date."""
    if isinstance(value, bool):
        return "N/A"
    if isinstance(value, (int, float)) or (isinstance(value, str) and value.isdigit()):
        return _fmt_timestamp(value)
    if isinstance(value, str) and value:
        return _fmt_date_text(value)
    return "N/A"


def _row(
    filename: str,
    category: str,
    size: str,
    seeders: Any,
    leechers: Any,
    downloads: Any,
    date: Any,
    magnet_link: str,
    page_url: str | None = None,
) -> list[str]:
    return [
        _csv_text(filename),
        _csv_text(category),
        _csv_text(size) or "N/A",
        str(_as_int(seeders)),
        str(_as_int(leechers)),
        _csv_text(downloads) if downloads is not None and downloads != "" else "N/A",
        fmt_date(date),
        _csv_url(magnet_link),
        _csv_url(page_url),
    ]


def _csv_text(value: Any) -> str:
    """Flatten a scraped value so it cannot break the CSV line protocol."""
    return " ".join(str(value if value is not None else "").replace(";", ",").split())


def _csv_url(value: Any) -> str:
    """Flatten a URL-like value, percent-encoding semicolons (CSV separator)."""
    return "".join(str(value or "").splitlines()).replace(";", "%3B")


def _query_tokens(query: str) -> list[str]:
    """Normalize a query into searchable tokens (drops 1-char noise)."""
    return [
        token
        for token in re.findall(r"[^\W_]+", query.lower(), re.UNICODE)
        if len(token) > 1
    ]


def _matches_query(name: str, query: str) -> bool:
    """True when every meaningful query token appears in a result name."""
    tokens = _query_tokens(query)
    if not tokens:
        return True
    normalized = " ".join(re.findall(r"[^\W_]+", name.lower(), re.UNICODE))
    return all(token in normalized for token in tokens)


def _as_int(value: Any) -> int:
    """Best-effort integer for scraped counters ("1,234" included)."""
    if isinstance(value, bool):
        return int(value)
    try:
        if isinstance(value, (int, float)):
            return max(0, int(value))
        return max(0, int(str(value or "").replace(",", "").strip()))
    except (OverflowError, ValueError):
        return 0


def _format(rows: list[list[str]]) -> str:
    """Serialize rows to the CSV text extract_torrents expects."""
    if not rows:
        return "No results"
    return "\n".join([CSV_HEADER, *[";".join(row) for row in rows]])


_client: httpx2.AsyncClient | None = None
RETRY_ATTEMPTS = 2
RETRY_DELAY = 0.2


def _get_client() -> httpx2.AsyncClient:
    """Shared client reused across requests (connection pooling)."""
    global _client
    if _client is None:
        _client = httpx2.AsyncClient(
            timeout=TIMEOUT, headers={"User-Agent": UA}, follow_redirects=False
        )
    return _client


async def _read_response_text(response: httpx2.Response) -> str:
    """Read a response incrementally and enforce the byte limit."""
    chunks: list[bytes] = []
    size = 0
    async for chunk in response.aiter_bytes():
        size += len(chunk)
        if size > MAX_RESPONSE_BYTES:
            raise ValueError("response is too large")
        chunks.append(chunk)
    return b"".join(chunks).decode(response.encoding or "utf-8", errors="replace")


def _next_source_url(current_url: str, location: str) -> str:
    """Resolve a redirect only within the same HTTP(S) host and port."""
    if not location:
        raise httpx2.HTTPError("redirect without a location")
    next_url = urljoin(current_url, location)
    current = urlsplit(current_url)
    target = urlsplit(next_url)
    if (
        target.scheme not in {"http", "https"}
        or target.hostname != current.hostname
        or target.port != current.port
        or target.username is not None
        or target.password is not None
        or (current.scheme == "https" and target.scheme != "https")
    ):
        raise httpx2.HTTPError("unsafe source redirect")
    return next_url


RETRY_STATUS = frozenset({429, 502, 503, 504})
MAX_RETRY_DELAY = 10.0


def _retry_after_seconds(value: str | None, fallback: float) -> float:
    """Parse a Retry-After header (seconds or HTTP date), capped for source budgets."""
    if not value:
        return fallback
    try:
        seconds = float(value)
    except ValueError:
        try:
            when = parsedate_to_datetime(value)
        except (TypeError, ValueError):
            return fallback
        if when.tzinfo is None:
            when = when.replace(tzinfo=timezone.utc)
        seconds = (when - datetime.now(timezone.utc)).total_seconds()
    return min(max(seconds, 0.0), MAX_RETRY_DELAY)


async def _get_text(url: str, params: dict[str, str] | None = None) -> str:
    last_error: httpx2.TransportError | None = None
    for attempt in range(RETRY_ATTEMPTS):
        retry_delay: float | None = None
        try:
            current_url = url
            request_params = params
            for _ in range(MAX_REDIRECTS + 1):
                async with _get_client().stream(
                    "GET", current_url, params=request_params
                ) as response:
                    if 300 <= response.status_code < 400:
                        current_url = _next_source_url(
                            current_url, response.headers.get("location", "")
                        )
                        request_params = None
                        continue
                    if (
                        response.status_code in RETRY_STATUS
                        and attempt + 1 < RETRY_ATTEMPTS
                    ):
                        retry_delay = _retry_after_seconds(
                            response.headers.get("retry-after"),
                            RETRY_DELAY * (attempt + 1),
                        )
                        break
                    response.raise_for_status()
                    return await _read_response_text(response)
            else:
                raise httpx2.HTTPError("too many source redirects")
        except httpx2.TransportError as e:
            # Only connection failures are worth an immediate retry; retrying a
            # read timeout would consume the source's 30s budget twice.
            last_error = e
            if not isinstance(e, httpx2.ConnectError) or attempt + 1 >= RETRY_ATTEMPTS:
                break
            retry_delay = RETRY_DELAY * (attempt + 1)
        if retry_delay is not None:
            await asyncio.sleep(retry_delay)
    if last_error is not None:
        raise last_error
    raise RuntimeError("request retry loop exhausted")  # pragma: no cover


async def aclose_client() -> None:
    """Close the shared HTTP client (process shutdown / test isolation)."""
    global _client
    if _client is not None:
        client, _client = _client, None
        await client.aclose()


async def _get_json(url: str, params: dict[str, str] | None = None) -> Any:
    return json.loads(await _get_text(url, params))


_last_good_host: dict[tuple[str, ...], str] = {}


def _ordered_hosts(hosts: list[str]) -> list[str]:
    """Mirror order, preferring the host that answered last."""
    preferred = _last_good_host.get(tuple(hosts))
    if not preferred:
        return list(hosts)
    return list(dict.fromkeys(h for h in (preferred, *hosts) if h in hosts))


def _remember_host(hosts: list[str], host: str) -> None:
    _last_good_host[tuple(hosts)] = host


async def _first_host(
    hosts: list[str],
    path: str,
    params: dict[str, str] | None = None,
    *,
    validate: Callable[[str], bool] | None = None,
) -> tuple[str, str]:
    """Fetch a path through a mirror rotation; returns the working (host, text)."""
    last_error: Exception | None = None
    for host in _ordered_hosts(hosts):
        try:
            text = await _get_text(f"https://{host}{path}", params)
            if validate is not None and not validate(text):
                raise httpx2.HTTPError("invalid source response")
        except (httpx2.HTTPError, ValueError) as e:
            last_error = e
            continue
        _remember_host(hosts, host)
        return host, text
    if last_error:
        raise last_error
    raise RuntimeError(
        f"no hosts to try for {path}"
    )  # pragma: no cover - hosts are never empty


async def _first_json(
    hosts: list[str], path: str, params: dict[str, str] | None = None
) -> Any:
    """Fetch JSON through a mirror rotation, skipping invalid payloads."""
    last_error: Exception | None = None
    for host in _ordered_hosts(hosts):
        try:
            text = await _get_text(f"https://{host}{path}", params)
            data = json.loads(text)
        except (httpx2.HTTPError, ValueError) as e:
            last_error = e
            continue
        _remember_host(hosts, host)
        return data
    if last_error:
        raise last_error
    raise RuntimeError(
        f"no hosts to try for {path}"
    )  # pragma: no cover - hosts are never empty


async def _gather_pages(awaitables: Iterable[Awaitable[Any]]) -> list[Any]:
    """Await page fetches and raise only when every page failed."""
    results = await asyncio.gather(*awaitables, return_exceptions=True)
    errors = [result for result in results if isinstance(result, BaseException)]
    if errors and len(errors) == len(results):
        raise errors[0]
    return [result for result in results if not isinstance(result, BaseException)]


_MAGNET_HREF = re.compile(
    r"""href\s*=\s*(["'])(magnet:\?[^"']+)\1""",
    re.IGNORECASE,
)


def _magnet_from_html(value: str) -> str:
    """Extract a valid magnet href with either quote style."""
    match = _MAGNET_HREF.search(value)
    if not match:
        return ""
    magnet = html.unescape(match.group(2))
    return magnet if is_magnet_link(magnet) else ""


def _rss_field(item: str, name: str) -> str:
    """Extract a tag's text from a raw RSS item (handles CDATA and attributes)."""
    match = re.search(
        rf"<{re.escape(name)}(?:\s+[^>]*)?>(?:<!\[CDATA\[)?(.*?)(?:\]\]>)?</{re.escape(name)}>",
        item,
        re.DOTALL | re.IGNORECASE,
    )
    return match.group(1).strip() if match else ""


def _is_rss(text: str) -> bool:
    """True when the response starts like an RSS or Atom feed."""
    head = text[:2048].lower()
    return "<rss" in head or "<feed" in head


def extract_torrents(texts: list[str]) -> list[Torrent]:
    """
    Extract torrents from the parsed texts.

    Args:
        texts: The texts to extract torrents from.

    Returns:
        A list of torrent results.
    """
    torrents: list[Torrent] = []
    for text in texts:
        source, separator, content = text.partition("\n")
        if not separator or not content:
            continue
        source = source.removeprefix("SOURCE -> ")
        if content.startswith("No results"):
            # Standalone marker from _format(); filenames may contain the words.
            continue
        data = content.splitlines()
        headers = data[0].split(";")
        for line in data[1:]:
            with suppress(Exception):
                values = line.split(";")
                if len(values) > len(headers):
                    extra_count = len(values) - len(headers)
                    # Trim trailing empty values, or join mid-row overflow into the filename.
                    if all(not v.strip() for v in values[len(headers) :]):
                        values = values[: len(headers)]
                    elif len(values) > 1:
                        filename_parts = values[1 : 1 + extra_count]
                        values[1] = " - ".join(filename_parts)
                        del values[2 : 1 + extra_count]
                torrents.append(
                    Torrent.format(**dict(zip(headers, values)), source=source)
                )
    return torrents


# ---------------------------------------------------------------------------
# Sources
# ---------------------------------------------------------------------------

# ---------------------------------------------------------------------------
# 1337x - HTML scrape with mirror rotation
# ---------------------------------------------------------------------------
X1337_HOSTS = ["1337x.la", "1337x.fi"]
X1337_STOP_WORDS = {"the", "a", "an", "of", "and", "or", "to"}
X1337_SUBCATEGORIES = {
    "movies": "Video - Movies",
    "tv": "Video - TV shows",
    "games": "Games",
    "apps": "Applications",
    "music": "Audio",
    "anime": "Anime",
    "documentaries": "Video - Documentaries",
    "other": "Other",
    "xxx": "XXX",
}
X1337_POPULAR = [("/trending", "")]
# Cap detail-page requests so a wide query cannot fan out into hundreds of fetches.
X1337_MAX_DETAILS = 40
X1337_SEARCH_PAGES = 1

X1337_MONTHS = {
    "jan": 1,
    "feb": 2,
    "mar": 3,
    "apr": 4,
    "may": 5,
    "jun": 6,
    "jul": 7,
    "aug": 8,
    "sep": 9,
    "oct": 10,
    "nov": 11,
    "dec": 12,
}


def x1337_rows(html_text: str) -> list[list[str]]:
    """Parse a 1337x listing table; returns [name, path, size, seeds, leechers, category]."""
    start = html_text.find("table-list")
    if start < 0:
        return []
    rows: list[list[str]] = []
    for tr in html_text[start:].split("<tr")[1:]:
        link_match = re.search(
            r'href="(/torrent/[^"]+)"[^>]*>([^<]+)</a>', tr, re.IGNORECASE
        )
        if not link_match:
            continue
        size_match = re.search(
            r'class="coll-4 size[^"]*">\s*([\d.]+\s*[KMGT]i?B)', tr, re.IGNORECASE
        )
        seeds_match = re.search(
            r'class="coll-2 seeds[^"]*">\s*([\d,]+)', tr, re.IGNORECASE
        )
        leech_match = re.search(
            r'class="coll-3 leeches[^"]*">\s*([\d,]+)', tr, re.IGNORECASE
        )
        sub_match = re.search(r'href=["\']/sub/([^/"\']+)', tr, re.IGNORECASE)
        category = (
            X1337_SUBCATEGORIES.get(sub_match.group(1).lower(), "Other")
            if sub_match
            else ""
        )
        rows.append(
            [
                html.unescape(link_match.group(2).strip()),
                link_match.group(1),
                size_match.group(1) if size_match else "N/A",
                seeds_match.group(1).replace(",", "") if seeds_match else "0",
                leech_match.group(1).replace(",", "") if leech_match else "0",
                category,
            ]
        )
    return rows


def x1337_upload_date(html_text: str) -> str:
    """Parse the 'Date uploaded' field of a 1337x detail page."""
    match = re.search(
        r"Date uploaded</strong>\s*<span>\s*([A-Za-z]{3})\.?\s+(\d{1,2})[a-z]{2}\s*'(\d{2})",
        html_text,
        re.IGNORECASE,
    )
    if not match:
        return "N/A"
    month = X1337_MONTHS.get(match.group(1).lower())
    if not month:
        return "N/A"
    return f"{2000 + int(match.group(3))}-{month:02d}-{int(match.group(2)):02d}"


X1337_DETAIL_CONCURRENCY = 2
_x1337_detail_slots = asyncio.Semaphore(X1337_DETAIL_CONCURRENCY)


async def _x1337_fetch(path: str) -> tuple[str, str]:
    """Fetch a 1337x path and return (base, html)."""
    host, html_text = await _first_host(
        X1337_HOSTS, path, validate=lambda text: "table-list" in text
    )
    return f"https://{host}", html_text


async def _x1337_detail(base: str, path: str) -> tuple[str, str] | None:
    """Fetch a torrent page and return (magnet, date); None on failure."""
    async with _x1337_detail_slots:
        try:
            detail_html = await _get_text(f"{base}{path}")
        except httpx2.HTTPError:
            return None
    magnet_match = re.search(
        r"magnet:\?xt=urn:btih:[^\"'<>\s]+", detail_html, re.IGNORECASE
    )
    if not magnet_match:
        return None
    magnet = html.unescape(magnet_match.group(0))
    if not is_magnet_link(magnet):
        return None
    return magnet, x1337_upload_date(detail_html)


_X1337Candidate = tuple[str, str, list[str]]


async def _x1337_candidates(
    paths: list[tuple[str, str]], tokens: list[str]
) -> list[_X1337Candidate]:
    """Fetch listing pages, filter matching rows and deduplicate by path."""
    candidates: dict[str, _X1337Candidate] = {}
    pages = await asyncio.gather(
        *(_x1337_fetch(path) for path, _ in paths), return_exceptions=True
    )
    errors = [page for page in pages if isinstance(page, BaseException)]
    if errors and len(errors) == len(pages):
        raise errors[0]
    for (_, path_category), page in zip(paths, pages):
        if isinstance(page, BaseException):
            continue
        base, list_html = page
        source_rows = x1337_rows(list_html)
        if tokens:
            source_rows = [
                row for row in source_rows if all(t in row[0].lower() for t in tokens)
            ]
        for row in source_rows:
            category = row[5] or path_category or "Other"
            candidates.setdefault(row[1], (base, category, row))
    return sorted(
        candidates.values(),
        key=lambda candidate: int(candidate[2][3]) + int(candidate[2][4]),
        reverse=True,
    )


async def _x1337_format_details(candidates: list[_X1337Candidate]) -> str:
    """Fetch bounded detail pages and format the successful candidates."""
    details = await asyncio.gather(
        *(_x1337_detail(base, row[1]) for base, _, row in candidates),
        return_exceptions=True,
    )
    results: list[list[str]] = []
    for (base, category, row), detail in zip(candidates, details):
        if isinstance(detail, BaseException) or detail is None:
            continue
        name, path, size, seeds, leeches, _ = row
        magnet, date = detail
        results.append(
            _row(
                name,
                category,
                size,
                seeds,
                leeches,
                None,
                date,
                magnet,
                page_url=f"{base}{path}",
            )
        )
    return _format(results)


async def x1337_parse(query: str, max_items: int | None = None) -> str:
    q = query.strip()
    if q:
        encoded = quote(q, safe="").replace("%20", "+")
        paths = [
            (f"/search/{encoded}/{page}/", "")
            for page in range(1, X1337_SEARCH_PAGES + 1)
        ]
    else:
        paths = X1337_POPULAR

    tokens = [t for t in q.lower().split() if t not in X1337_STOP_WORDS] if q else []
    ordered = await _x1337_candidates(paths, tokens)
    limit = (
        X1337_MAX_DETAILS if max_items is None else min(max_items, X1337_MAX_DETAILS)
    )
    return await _x1337_format_details(ordered[:limit])


# ---------------------------------------------------------------------------
# apibay.org - The Pirate Bay JSON API
# ---------------------------------------------------------------------------
APIBAY_CATEGORIES = {
    100: "Audio",
    101: "Audio - Music",
    102: "Audio - Audio books",
    103: "Audio - Sound clips",
    104: "Audio - FLAC",
    199: "Audio - Other",
    200: "Video",
    201: "Video - Movies",
    202: "Video - Movies DVDR",
    205: "Video - TV shows",
    206: "Video - Handheld",
    207: "Video - Movies HD",
    208: "Video - TV shows HD",  # TPB 208 is HD TV, not x265 movies
    209: "Video - Movies 3D",
    299: "Video - Other",
    300: "Applications",
    301: "Applications - Windows",
    302: "Applications - Mac",
    303: "Applications - UNIX",
    304: "Applications - Mobile",
    399: "Applications - Other",
    400: "Games",
    401: "Games - PC",
    402: "Games - Mac",
    403: "Games - PSx",
    404: "Games - XBOX360",
    405: "Games - Wii",
    406: "Games - Handheld",
    407: "Games - IOS",
    408: "Games - Android",
    499: "Games - Other",
    600: "Other",
    601: "Other - E-books",
    602: "Other - Comics",
    603: "Other - Pictures",
    604: "Other - Covers",
    605: "Other - Physibles",
    699: "Other",
}

# TPB's official top100 files, one per broad category (porn excluded).
APIBAY_POPULAR_CATEGORIES = (100, 200, 207, 208, 300, 400, 600)


def apibay_rows(items: list[dict[str, Any]]) -> list[list[str]]:
    rows: list[list[str]] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        info_hash = normalize_info_hash(item.get("info_hash"))
        # The search API sends ids/categories as strings, the precompiled
        # top100 files as ints; accept both.
        if info_hash is None or str(item.get("id")) == "0":
            continue
        name = str(item.get("name") or "Unknown")
        category_id = item.get("category")
        category = (
            APIBAY_CATEGORIES.get(int(category_id), "Other")
            if isinstance(category_id, (int, str)) and str(category_id).isdigit()
            else "Other"
        )
        rows.append(
            _row(
                name,
                category,
                human_size(item.get("size")),
                item.get("seeders"),
                item.get("leechers"),
                None,
                item.get("added"),
                build_magnet(info_hash, name),
                page_url=(
                    "https://thepiratebay.org/description.php?id="
                    f"{quote(str(item['id']), safe='')}"
                    if item.get("id")
                    else None
                ),
            )
        )
    return rows


async def apibay_parse(query: str) -> str:
    q = query.strip()
    if q:
        data = await _get_json("https://apibay.org/q.php", {"q": q})
        items = data if isinstance(data, list) else []
    else:
        pages = await _gather_pages(
            _get_json(f"https://apibay.org/precompiled/data_top100_{c}.json")
            for c in APIBAY_POPULAR_CATEGORIES
        )
        items = [
            item
            for page in pages
            if isinstance(page, list)
            for item in page
            if isinstance(item, dict)
        ]
    return _format(apibay_rows(items))


# ---------------------------------------------------------------------------
# eztvx.to - JSON API
# ---------------------------------------------------------------------------
def eztv_rows(data: dict[str, Any]) -> list[list[str]]:
    rows: list[list[str]] = []
    torrents = data.get("torrents")
    if not isinstance(torrents, list):
        return rows
    for torrent in torrents:
        if not isinstance(torrent, dict):
            continue
        info_hash = normalize_info_hash(torrent.get("hash"))
        if info_hash is None:
            continue
        name = str(torrent.get("filename") or torrent.get("title") or info_hash)
        provided = torrent.get("magnet_url")
        magnet = (
            provided
            if magnet_info_hash(provided) == info_hash
            and len(provided) <= MAX_MAGNET_LENGTH
            else build_magnet(info_hash, name)
        )
        rows.append(
            _row(
                name,
                "Video - TV shows",
                human_size(torrent.get("size_bytes")),
                torrent.get("seeds"),
                torrent.get("peers"),
                None,
                torrent.get("date_released_unix"),
                magnet,
            )
        )
    return rows


EZTV_HOSTS = ["eztvx.to", "eztv1.xyz", "eztv.wf", "eztv.tf", "eztv.yt"]
EZTV_PAGES = 2


async def eztv_parse(query: str) -> str:
    # API ignores query parameters; filter the latest releases client-side.
    pages = await _gather_pages(
        _first_json(
            EZTV_HOSTS,
            "/api/get-torrents",
            {"limit": "100", "page": str(page)},
        )
        for page in range(1, EZTV_PAGES + 1)
    )
    rows: list[list[str]] = []
    seen: set[str] = set()
    for page in pages:
        if not isinstance(page, dict):
            continue
        for row in eztv_rows(page):
            if row[7] in seen:
                continue
            seen.add(row[7])
            rows.append(row)
    if query.strip():
        rows = [r for r in rows if _matches_query(r[0], query)]
    return _format(rows)


# ---------------------------------------------------------------------------
# fitgirl-repacks.site - WordPress RSS feed
# ---------------------------------------------------------------------------
def fitgirl_rows(xml: str) -> list[list[str]]:
    rows: list[list[str]] = []
    for item in re.split(r"<item(?:\s[^>]*)?>", xml, flags=re.IGNORECASE)[1:]:
        magnet = _magnet_from_html(item)
        if not magnet:
            continue
        name = html.unescape(_rss_field(item, "title")) or "Unknown"
        page_url = html.unescape(_rss_field(item, "link")) or None
        rows.append(
            _row(
                name,
                "Games",
                "N/A",
                0,
                0,
                None,
                _rss_field(item, "pubDate"),
                magnet,
                page_url=page_url,
            )
        )
    return rows


async def _fitgirl_fetch(url: str) -> str:
    xml = await _get_text(url)
    if not _is_rss(xml):
        raise httpx2.HTTPError("invalid RSS response")
    return xml


async def fitgirl_parse(query: str) -> str:
    base = "https://fitgirl-repacks.site"
    q = query.strip()
    if q:
        try:
            xml = await _fitgirl_fetch(f"{base}/?s={quote(q, safe='')}&feed=rss2")
        except httpx2.HTTPError:
            xml = await _fitgirl_fetch(f"{base}/feed/")
    else:
        xml = await _fitgirl_fetch(f"{base}/feed/")
    rows = fitgirl_rows(xml)
    # WordPress search matches bodies too; keep title matches only.
    if q:
        rows = [row for row in rows if _matches_query(row[0], q)]
    return _format(rows)


# ---------------------------------------------------------------------------
# nyaa.si - RSS feed
# ---------------------------------------------------------------------------
def nyaa_rss_rows(xml: str) -> list[list[str]]:
    rows: list[list[str]] = []
    for item in re.split(r"<item(?:\s[^>]*)?>", xml, flags=re.IGNORECASE)[1:]:
        info_hash = _rss_field(item, "nyaa:infoHash").lower()
        name = html.unescape(_rss_field(item, "title"))
        if not is_info_hash(info_hash) or not name:
            continue
        rows.append(
            _row(
                name,
                html.unescape(_rss_field(item, "nyaa:category")) or "Anime",
                html.unescape(_rss_field(item, "nyaa:size")) or "N/A",
                _rss_field(item, "nyaa:seeders"),
                _rss_field(item, "nyaa:leechers"),
                _rss_field(item, "nyaa:downloads"),
                _rss_field(item, "pubDate"),
                build_magnet(info_hash, name),
                page_url=html.unescape(_rss_field(item, "guid")) or None,
            )
        )
    return rows


NYAA_HOSTS = ["nyaa.si", "nyaa.net"]


async def nyaa_parse(query: str) -> str:
    rss_params = {"page": "rss", "q": query, "c": "0_0", "f": "0"}
    try:
        _, xml = await _first_host(NYAA_HOSTS, "/", rss_params, validate=_is_rss)
    except httpx2.HTTPError:
        html_text = await _get_text(
            "https://nyaa.si/", {"q": query, "s": "seeders", "o": "desc"}
        )
        if "<table" not in html_text.lower():
            raise httpx2.HTTPError("invalid HTML response")
        return _format(nyaa_html_rows(html_text))
    return _format(nyaa_rss_rows(xml))


NYAA_POPULAR_URL = "https://nyaa.si/"
NYAA_POPULAR_PARAMS = {"q": "", "s": "seeders", "o": "desc"}


def nyaa_html_rows(html_text: str) -> list[list[str]]:
    """Parse the HTML browse table (the RSS feed ignores sort params)."""
    rows: list[list[str]] = []
    for tr in re.findall(r"<tr[^>]*>(.*?)</tr>", html_text, DOTALL):
        name_match = re.search(
            r"""<a\b[^>]*href=["'](/view/\d+)["'][^>]*title=["']([^"']+)["'][^>]*>""",
            tr,
            re.IGNORECASE,
        )
        magnet = _magnet_from_html(tr)
        if not name_match or not magnet:
            continue
        cells = re.findall(
            r"""<td\s+class=["']text-center["'][^>]*>(.*?)</td>""",
            tr,
            DOTALL | re.IGNORECASE,
        )
        ts_match = re.search(r"""data-timestamp=["'](\d+)["']""", tr)
        category_title = re.search(
            r"""<a\s+href=["']/\?c=[^"']+["'][^>]*title=["']([^"']+)["']""",
            tr,
            re.IGNORECASE,
        )
        category_text = re.search(
            r"""<a\s+href=["']/\?c=[^"']+["'][^>]*>(.*?)</a>""",
            tr,
            DOTALL | re.IGNORECASE,
        )
        # Cells: [links, size, date, seeders, leechers, downloads]
        if len(cells) < 6:
            continue
        seeds = re.search(r"([\d,]+)", cells[3])
        leechers = re.search(r"([\d,]+)", cells[4])
        downloads = re.search(r"([\d,]+)", cells[5])
        if category_title:
            category = html.unescape(category_title.group(1))
        elif category_text:
            category = html.unescape(
                sub(r"<[^>]+>", " ", category_text.group(1))
            ).strip()
        else:
            category = "Anime"
        rows.append(
            _row(
                html.unescape(name_match.group(2)),
                category or "Anime",
                (cells[1].strip() or "N/A"),
                (seeds.group(1).replace(",", "") if seeds else 0),
                (leechers.group(1).replace(",", "") if leechers else 0),
                (downloads.group(1).replace(",", "") if downloads else None),
                (int(ts_match.group(1)) if ts_match else None),
                magnet,
                page_url=f"https://nyaa.si{name_match.group(1)}",
            )
        )
    return rows


async def nyaa_popular() -> str:
    """Most seeded listings; the HTML page honors sorting, the RSS feed does not."""
    html_text = await _get_text(NYAA_POPULAR_URL, NYAA_POPULAR_PARAMS)
    if "<table" not in html_text.lower():
        raise httpx2.HTTPError("invalid HTML response")
    return _format(nyaa_html_rows(html_text))


# ---------------------------------------------------------------------------
# subsplease.org - JSON API
# ---------------------------------------------------------------------------
RES_PREFERENCE = ["1080", "720", "480"]


def _pick_download(downloads: list[dict[str, Any]]) -> dict[str, Any] | None:
    for resolution in RES_PREFERENCE:
        for download in downloads:
            if download.get("res") == resolution and is_magnet_link(
                download.get("magnet")
            ):
                return download
    return next((d for d in downloads if is_magnet_link(d.get("magnet"))), None)


def subsplease_rows(data: dict[str, Any]) -> list[list[str]]:
    rows: list[list[str]] = []
    for entry in data.values():
        if not isinstance(entry, dict):
            continue
        downloads = entry.get("downloads")
        if not isinstance(downloads, list):
            continue
        download = _pick_download([d for d in downloads if isinstance(d, dict)])
        if not download:
            continue
        magnet = download["magnet"]
        show = entry.get("show") or "Unknown"
        episode = f" - {entry['episode']}" if entry.get("episode") else ""
        name = f"{show}{episode} [{download.get('res') or '?'}p]"
        size_match = re.search(r"[?&]xl=(\d+)", magnet)
        size = human_size(int(size_match.group(1))) if size_match else "N/A"
        page = entry.get("page")
        page_url = (
            f"https://subsplease.org/shows/{quote(str(page), safe='')}/"
            if page
            else None
        )
        rows.append(
            _row(
                name,
                "Anime",
                size,
                0,
                0,
                None,
                entry.get("release_date"),
                magnet,
                page_url=page_url,
            )
        )
    return rows


def subsplease_rss_rows(xml: str) -> list[list[str]]:
    rows: list[list[str]] = []
    for item in re.split(r"<item(?:\s[^>]*)?>", xml, flags=re.IGNORECASE)[1:]:
        name = html.unescape(_rss_field(item, "title"))
        magnet = html.unescape(_rss_field(item, "link"))
        if not name or not is_magnet_link(magnet):
            continue
        rows.append(
            _row(
                name,
                "Anime",
                html.unescape(_rss_field(item, "subsplease:size")) or "N/A",
                0,
                0,
                None,
                _rss_field(item, "pubDate"),
                magnet,
            )
        )
    return rows


SUBS_HOSTS = ["subsplease.org", "www.subsplease.org"]


async def subsplease_parse(query: str) -> str:
    q = query.strip()
    params: dict[str, str] = {"tz": "UTC"}
    if q:
        params["f"] = "search"
        params["s"] = q
    else:
        params["f"] = "latest"
    try:
        data = await _first_json(SUBS_HOSTS, "/api/", params)
    except (httpx2.HTTPError, ValueError):
        _, xml = await _first_host(SUBS_HOSTS, "/rss/", validate=_is_rss)
        rows = subsplease_rss_rows(xml)
        if q:
            rows = [row for row in rows if _matches_query(row[0], q)]
        return _format(rows)
    return _format(subsplease_rows(data if isinstance(data, dict) else {}))


# ---------------------------------------------------------------------------
# uindex.org - browse top list (search endpoint is Cloudflare-challenged)
# ---------------------------------------------------------------------------
UINDEX_HOSTS = ["uindex.org", "uindex.net"]
UINDEX_PATH = "/top.php"
UINDEX_QUERY_RANGES = ("", "?t=24h", "?t=30d", "?t=3m", "?t=6m", "?t=1y", "?t=all")


def uindex_rows(html_text: str) -> list[list[str]]:
    """Parse the top-list table; magnets and UTC dates are inline."""
    rows: list[list[str]] = []
    for tr in re.findall(r"<tr[^>]*>.*?</tr>", html_text, DOTALL):
        if 'class="c-rank"' not in tr:
            continue
        magnet = _magnet_from_html(tr)
        name_match = re.search(
            r'<a class="uk-link" href="(/details\.php\?id=\d+)"[^>]*>(.*?)</a>',
            tr,
            DOTALL,
        )
        if not magnet or not name_match:
            continue
        cat_match = re.search(
            r'class="uk-cat[^"]*"[^>]*>(?:<svg.*?</svg>)?\s*([^<]+)</a>',
            tr,
            DOTALL,
        )
        size_match = re.search(r'<td class="c-size">([^<]+)</td>', tr)
        date_match = re.search(r'<td class="c-age"><time datetime="([^"]+)"', tr)
        seeds_match = re.search(r'<span class="uk-s(?:\s[^"]*)?">([\d,]+)</span>', tr)
        leech_match = re.search(r'<span class="uk-l(?:\s[^"]*)?">([\d,]+)</span>', tr)
        rows.append(
            _row(
                html.unescape(sub(r"<[^>]+>", " ", name_match.group(2))).strip(),
                html.unescape(cat_match.group(1)).strip() if cat_match else "N/A",
                size_match.group(1) if size_match else "N/A",
                seeds_match.group(1).replace(",", "") if seeds_match else "0",
                leech_match.group(1).replace(",", "") if leech_match else "0",
                None,
                date_match.group(1) if date_match else None,
                magnet,
                page_url=f"https://uindex.org{name_match.group(1)}",
            )
        )
    return rows


async def uindex_parse(query: str) -> str:
    # /search.php is Cloudflare-challenged; filter the open top lists client-side
    # (popular uses the default 7-day list only).
    q = query.strip()
    suffixes = UINDEX_QUERY_RANGES if q else ("",)
    pages = await _gather_pages(
        _first_host(
            UINDEX_HOSTS,
            f"{UINDEX_PATH}{suffix}",
            validate=lambda text: 'class="c-rank"' in text,
        )
        for suffix in suffixes
    )
    rows: list[list[str]] = []
    seen: set[str] = set()
    for _, page in pages:
        for row in uindex_rows(page):
            key = magnet_info_hash(row[7]) or row[7]
            if key in seen:
                continue
            seen.add(key)
            rows.append(row)
    if q:
        rows = [row for row in rows if _matches_query(row[0], q)]
    return _format(rows)


# ---------------------------------------------------------------------------
# yts.mx - JSON API
# ---------------------------------------------------------------------------
YTS_HOSTS = ["movies-api.accel.li", "yts.pw"]
YTS_PAGES = 2


def yts_rows(data: dict[str, Any]) -> list[list[str]]:
    rows: list[list[str]] = []
    movies = data.get("data")
    if not isinstance(movies, dict):
        return rows
    movie_items = movies.get("movies")
    if not isinstance(movie_items, list):
        return rows
    for movie in movie_items:
        if not isinstance(movie, dict):
            continue
        title = str(movie.get("title_long") or movie.get("title") or "Unknown")
        torrents = movie.get("torrents")
        if not isinstance(torrents, list):
            continue
        for torrent in torrents:
            if not isinstance(torrent, dict):
                continue
            info_hash = normalize_info_hash(torrent.get("hash"))
            if info_hash is None:
                continue
            tag = " ".join(
                x for x in (torrent.get("quality"), torrent.get("type")) if x
            )
            filename = f"{title} [{tag}]" if tag else title
            date = (
                movie.get("date_uploaded_unix")
                or movie.get("date_uploaded")
                or torrent.get("date_uploaded_unix")
                or torrent.get("date_uploaded")
            )
            rows.append(
                _row(
                    filename,
                    "Video - Movies",
                    human_size(torrent.get("size_bytes")),
                    torrent.get("seeds"),
                    torrent.get("peers"),
                    None,
                    date,
                    build_magnet(info_hash, filename),
                    page_url=movie.get("url"),
                )
            )
    return rows


async def yts_parse(query: str, *, sort_by: str = "") -> str:
    q = query.strip()
    base_params: dict[str, str] = {"limit": "50"}
    if q:
        base_params["query_term"] = q
    else:
        base_params["sort_by"] = sort_by or "date_added"

    async def fetch_page(page: int) -> Any:
        params = {**base_params, "page": str(page)}
        return await _first_json(YTS_HOSTS, "/api/v2/list_movies.json", params)

    page_count = YTS_PAGES if not q else 1
    pages = await _gather_pages(fetch_page(page) for page in range(1, page_count + 1))
    movies: list[Any] = []
    for data in pages:
        if isinstance(data, dict):
            payload = data.get("data")
            if isinstance(payload, dict):
                movies.extend(payload.get("movies") or [])
    return _format(yts_rows({"data": {"movies": movies}}))


# ---------------------------------------------------------------------------
# Popular listings
# ---------------------------------------------------------------------------
# Top/popular listings in the shared CSV text format. Only 1337x consumes the
# requested limit; the scraper caps every source afterwards.
POPULAR_SOURCES: dict[str, Callable[[int | None], Awaitable[str]]] = {
    "apibay.org": lambda _: apibay_parse(""),
    "uindex.org": lambda _: uindex_parse(""),
    "1337x.to": lambda limit: x1337_parse("", max_items=limit),
    "yts.mx": lambda _: yts_parse("", sort_by="download_count"),
    "nyaa.si": lambda _: nyaa_popular(),
    "eztvx.to": lambda _: eztv_parse(""),
    "subsplease.org": lambda _: subsplease_parse(""),
}
