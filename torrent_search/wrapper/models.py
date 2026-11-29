import re
from base64 import b32decode, urlsafe_b64encode
from time import time
from typing import Any, TypeGuard
from urllib.parse import parse_qs, parse_qsl, urlencode, urlsplit, urlunsplit

from pydantic import BaseModel, Field, field_validator

from .utils import Compress62

_URLSAFE_ID_PART = re.compile(r"[A-Za-z0-9._~-]+\Z")
_HEX_INFO_HASH = re.compile(r"[0-9a-fA-F]{40}\Z")
_BASE32_INFO_HASH = re.compile(r"[A-Za-z2-7]{32}\Z")
_REF_ID = re.compile(r"(?:[0-9a-f]{10,40}|none|\d+)\Z")
MAX_MAGNET_LENGTH = 4096


def normalize_info_hash(value: Any) -> str | None:
    """Normalize a non-zero v1 info hash to lowercase hexadecimal."""
    if not isinstance(value, str):
        return None
    if _HEX_INFO_HASH.fullmatch(value):
        normalized = value.lower()
    elif _BASE32_INFO_HASH.fullmatch(value):
        normalized = b32decode(value.upper()).hex()
    else:
        return None
    return None if normalized == "0" * 40 else normalized


def magnet_info_hash(value: Any) -> str | None:
    """Extract one canonical hexadecimal btih info hash from a magnet URI."""
    if not isinstance(value, str) or not value.lower().startswith("magnet:?"):
        return None
    try:
        params = parse_qs(urlsplit(value).query)
    except ValueError:  # pragma: no cover - magnet URIs have no netloc to fail
        return None
    hashes: set[str] = set()
    for key, values in params.items():
        if key.lower() != "xt":
            continue
        for candidate in values:
            prefix = "urn:btih:"
            if not candidate.lower().startswith(prefix):
                continue
            normalized = normalize_info_hash(candidate[len(prefix) :])
            if normalized is not None:
                hashes.add(normalized)
    return next(iter(hashes)) if len(hashes) == 1 else None


def is_magnet_link(value: Any) -> TypeGuard[str]:
    """True when ``value`` is a magnet URI carrying a valid v1 info hash."""
    return magnet_info_hash(value) is not None


def _id_part(value: Any) -> str:
    """Encode one torrent id component as a single URL path segment.

    Hex hashes and scraping keys pass through unchanged; values with spaces,
    slashes or non-ASCII characters are base64url-encoded, so an id can never
    break out of ``/torrent/{id}`` routing with a raw ``/``.
    """
    text = str(value)
    if _URLSAFE_ID_PART.fullmatch(text):
        return text
    return urlsafe_b64encode(text.encode()).decode().rstrip("=")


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


def _safe_page_url(value: Any) -> str | None:
    if not isinstance(value, str) or not value:
        return None
    if any(character.isspace() or ord(character) < 32 for character in value):
        return None
    try:
        parsed = urlsplit(value)
        _ = parsed.port
        hostname = parsed.hostname
    except ValueError:
        return None
    if (
        parsed.scheme not in {"http", "https"}
        or not parsed.netloc
        or not hostname
        or parsed.username
        or parsed.password
    ):
        return None
    return value


class Torrent(BaseModel):
    id: str = Field(max_length=1024)
    filename: str = Field(max_length=512)
    category: str | None = Field(default=None, max_length=128)
    size: str = Field(max_length=64)
    seeders: int
    leechers: int
    downloads: int | str | None = None
    date: str = Field(max_length=64)
    magnet_link: str | None = Field(default=None, max_length=4096)
    page_url: str | None = Field(default=None, max_length=2048)
    uploader: str | None = Field(default=None, max_length=256)
    source: str | None = Field(default=None, max_length=128)

    @field_validator("magnet_link", mode="before")
    @classmethod
    def validate_magnet_link(cls, value: Any) -> str | None:
        return value if is_magnet_link(value) else None

    @field_validator("page_url", mode="before")
    @classmethod
    def validate_page_url(cls, value: Any) -> str | None:
        return _safe_page_url(value)

    @property
    def info_hash(self) -> str | None:
        """Normalized btih hash, or None when the magnet is missing/invalid."""
        return magnet_info_hash(self.magnet_link)

    @classmethod
    def format(cls, **data: Any) -> "Torrent":
        magnet = data.get("magnet_link")
        valid_magnet = magnet if is_magnet_link(magnet) else None
        data["magnet_link"] = valid_magnet
        ref = data.get("id") or magnet_info_hash(valid_magnet) or "none"
        data["id"] = f"{_id_part(data['source'])}-{_id_part(ref)}"
        data["filename"] = " ".join(str(data["filename"]).split())
        data["seeders"] = _as_int(data.get("seeders"))
        data["leechers"] = _as_int(data.get("leechers"))
        data["downloads"] = (
            data["downloads"]
            if data.get("downloads") is not None and data.get("downloads") != ""
            else "N/A"
        )
        return cls(**data)

    def prepend_info(self, query: str, max_items: int) -> None:
        self.id = f"{Compress62.compress(query)}-{max_items}-{self.id}"

    @staticmethod
    def extract_info(torrent_id: str) -> tuple[str, int, str, str]:
        compressed_query, max_items, remainder = torrent_id.split("-", 2)
        source, separator, ref_id = remainder.rpartition("-")
        if not separator or not _REF_ID.fullmatch(ref_id):
            # Old/manual ids may carry dashes inside the ref; fall back to the
            # historical split, which keeps the query and max_items usable.
            source, _, ref_id = remainder.partition("-")
        return Compress62.decompress(compressed_query), int(max_items), source, ref_id

    def __str__(self) -> str:
        return str(self.model_dump(exclude_unset=True, exclude_none=True))


def valid_tracker_url(value: str) -> bool:
    """Accept only absolute tracker URLs with a supported scheme."""
    try:
        parsed = urlsplit(value)
        _ = parsed.port
    except ValueError:
        return False
    return parsed.scheme in {"udp", "http", "https", "ws", "wss"} and bool(
        parsed.hostname
    )


def _clean_magnet_query(
    query: str,
) -> tuple[list[tuple[str, str]], set[str], bool]:
    existing: set[str] = set()
    cleaned: list[tuple[str, str]] = []
    changed = False
    for key, value in parse_qsl(query, keep_blank_values=True):
        if key.lower() == "tr":
            if not valid_tracker_url(value) or value in existing:
                changed = True
                continue
            existing.add(value)
        cleaned.append((key, value))
    return cleaned, existing, changed


def _bounded_magnet_url(
    parts: Any, cleaned: list[tuple[str, str]], extras: list[tuple[str, str]]
) -> str:
    query = ""
    params = [*cleaned, *extras]
    params.sort(key=lambda item: item[0].lower() != "xt")
    for key, value in params:
        encoded = urlencode([(key, value)])
        candidate = f"{query}&{encoded}" if query else encoded
        magnet = urlunsplit(parts._replace(query=candidate))
        if len(magnet) > MAX_MAGNET_LENGTH:
            continue
        query = candidate
    return urlunsplit(parts._replace(query=query))


def _merge_magnet_trackers(primary: str | None, secondary: str | None) -> str | None:
    """Keep the primary magnet and merge unique valid trackers."""
    if not primary:
        return secondary
    if not secondary:
        return primary
    primary_parts = urlsplit(primary)
    cleaned, existing, changed = _clean_magnet_query(primary_parts.query)
    extras: list[tuple[str, str]] = []
    for key, value in parse_qsl(urlsplit(secondary).query, keep_blank_values=True):
        if key.lower() == "tr" and valid_tracker_url(value) and value not in existing:
            extras.append(("tr", value))
            existing.add(value)
    if not changed and not extras:
        return primary
    return _bounded_magnet_url(primary_parts, cleaned, extras)


def dedupe_torrents(torrents: list[Torrent]) -> list[Torrent]:
    """Keep the healthiest copy and merge trackers from duplicate sources."""
    best: dict[str, Torrent] = {}
    for torrent in torrents:
        key = torrent.info_hash or torrent.id
        current = best.get(key)
        if current is None:
            best[key] = torrent
            continue
        winner, loser = (
            (torrent, current)
            if torrent.seeders + torrent.leechers > current.seeders + current.leechers
            else (current, torrent)
        )
        magnet = _merge_magnet_trackers(winner.magnet_link, loser.magnet_link)
        best[key] = (
            winner.model_copy(update={"magnet_link": magnet})
            if magnet != winner.magnet_link
            else winner
        )
    return list(best.values())


class ScrappedTorrent(BaseModel):
    torrent: Torrent
    timestamp: int


class Cache:
    """Long-lived torrent cache used only by get_torrent magnet lookups.

    Search results are never served directly from this cache; they are only
    stored here so that a later get_torrent call can return a magnet link
    without re-running the same query. Entries expire by TTL and by max size.
    """

    def __init__(self, ttl: int = 60 * 60, max_size: int = 5000):
        self.cache: dict[str, ScrappedTorrent] = {}
        self.ttl: int = ttl
        self.max_size: int = max_size

    def clean(self) -> None:
        deadline: int = int(time()) - self.ttl
        self.cache = {
            key: item for key, item in self.cache.items() if item.timestamp > deadline
        }

    def _enforce_size(self) -> None:
        if self.max_size <= 0:
            return
        over = len(self.cache) - self.max_size
        if over > 0:
            oldest = sorted(self.cache.items(), key=lambda item: item[1].timestamp)[
                :over
            ]
            for key, _ in oldest:
                del self.cache[key]

    def update(self, torrents: list[Torrent]) -> None:
        timestamp: int = int(time())
        self.cache.update(
            {
                torrent.id: ScrappedTorrent(torrent=torrent, timestamp=timestamp)
                for torrent in torrents
            }
        )
        self._enforce_size()

    def get(self, torrent_id: str) -> Torrent | None:
        item = self.cache.get(torrent_id)
        if item is None:
            return None
        now = int(time())
        if item.timestamp <= now - self.ttl:
            # Never refresh an expired entry: doing so would keep it alive
            # forever for the torrents users look up most often.
            del self.cache[torrent_id]
            return None
        item.timestamp = now  # Refresh timestamp for a live entry
        return item.torrent
