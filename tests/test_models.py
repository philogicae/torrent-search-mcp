from base64 import b32encode
from time import time

import pytest

from torrent_search.wrapper.models import (
    Cache,
    Torrent,
    _merge_magnet_trackers,
    magnet_info_hash,
)

MAGNET = f"magnet:?xt=urn:btih:{'a' * 40}&dn=x"


def _format(**overrides: object) -> Torrent:
    data = {
        "filename": "  Show S01E01 1080p  ",
        "size": "1.2 GiB",
        "seeders": "10",
        "leechers": "5",
        "date": "2026-01-01T12:00:00",
        "magnet_link": MAGNET,
        "source": "nyaa.si",
    }
    data.update(overrides)
    return Torrent.format(**data)


def test_format_defaults() -> None:
    t = _format()
    assert t.filename == "Show S01E01 1080p"
    assert t.seeders == 10
    assert t.leechers == 5
    assert t.downloads == "N/A"
    assert _format(downloads=0).downloads == 0
    assert t.date == "2026-01-01T12:00:00"
    assert t.id == "nyaa.si-" + "a" * 40
    assert t.category is None
    assert t.uploader is None


def test_format_missing_magnet_uses_none_id() -> None:
    t = _format(magnet_link=None)
    assert t.id == "nyaa.si-none"


def test_format_rejects_unsafe_magnet_links() -> None:
    for bad in (
        "javascript:alert(1)",
        "data:text/html,<script>alert(1)</script>",
        "magnet:?dn=no-hash",
        "magnet:?xt=urn:btih:not-a-hash",
        f"magnet:?xt=urn:sha1:{'a' * 40}",
        f"magnet:?xt=foo:{'a' * 40}",
        f"magnet:?xt={'a' * 40}",
        f"magnet:?xt=urn:btih:{'a' * 40}&xt=urn:btih:{'b' * 40}",
        "https://example.com/x.torrent",
    ):
        t = _format(magnet_link=bad)
        assert t.magnet_link is None
        assert t.id == "nyaa.si-none"


def test_format_accepts_valid_magnet_variants() -> None:
    assert _format(magnet_link=MAGNET).magnet_link == MAGNET
    magnet = f"magnet:?dn=x&xt=urn:btih:{'b' * 40}&tr=udp%3A%2F%2Ft"
    assert _format(magnet_link=magnet).magnet_link == magnet
    assert _format(magnet_link=magnet).info_hash == "b" * 40
    encoded = b32encode(bytes.fromhex("a" * 40)).decode()
    base32 = f"magnet:?xt=urn:btih:{encoded}&dn=x"
    assert _format(magnet_link=base32).magnet_link == base32


def test_id_is_stable_across_magnet_parameters_and_hash_encoding() -> None:
    info_hash = "ab" * 20
    base32 = b32encode(bytes.fromhex(info_hash)).decode()
    first = _format(
        magnet_link=f"magnet:?xt=urn:btih:{info_hash}&dn=one&tr=udp%3A%2F%2Fa"
    )
    second = _format(
        magnet_link=f"magnet:?dn=two&xt=urn:btih:{base32}&tr=udp%3A%2F%2Fb"
    )
    assert first.id == second.id


def test_merge_magnet_trackers_handles_missing_and_invalid_values() -> None:
    primary = f"magnet:?xt=urn:btih:{'a' * 40}"
    secondary = f"magnet:?xt=urn:btih:{'a' * 40}&tr=udp%3A%2F%2Ftracker"
    assert _merge_magnet_trackers(None, secondary) == secondary
    assert _merge_magnet_trackers(primary, None) == primary
    invalid = primary + "&tr=udp%3A%2F%2Ftracker%3Abad"
    merged = _merge_magnet_trackers(invalid, secondary)
    assert merged is not None
    assert "tracker%3Abad" not in merged
    assert "tracker" in merged
    oversized = primary + "&tr=udp%3A%2F%2F" + "x" * 5000
    assert len(_merge_magnet_trackers(primary, oversized) or "") <= 4096
    expanding = (
        f"magnet:?xt=urn:btih:{'a' * 40}&dn={'x/' * 1000}&tr=javascript%3Aalert(1)"
    )
    merged_expanding = _merge_magnet_trackers(expanding, secondary) or ""
    assert len(merged_expanding) <= 4096
    assert magnet_info_hash(merged_expanding) == "a" * 40
    assert "javascript" not in merged_expanding


def test_info_hash_property() -> None:
    assert _format().info_hash == "a" * 40
    assert _format(magnet_link=None).info_hash is None
    assert _format(magnet_link="javascript:alert(1)").info_hash is None
    assert _format(magnet_link="magnet:?dn=x").info_hash is None
    encoded = b32encode(bytes.fromhex("a" * 40)).decode()
    base32 = _format(magnet_link=f"magnet:?xt=urn:btih:{encoded}")
    assert base32.info_hash == "a" * 40


def test_info_hash_canonicalizes_matching_hex_and_base32() -> None:
    info_hash = "ab" * 20
    base32 = b32encode(bytes.fromhex(info_hash)).decode()
    magnet = f"magnet:?xt=urn:btih:{info_hash}&xt=urn:btih:{base32}&dn=x"
    assert _format(magnet_link=magnet).info_hash == info_hash


def test_format_collapses_whitespace_in_filenames() -> None:
    assert _format(filename="  Show\n\tS01E01  ").filename == "Show S01E01"


def test_format_bool_counters() -> None:
    assert _format(seeders=True, leechers=False).seeders == 1
    assert _format(seeders=float("nan"), leechers=float("inf")).seeders == 0
    assert _format(seeders=float("nan"), leechers=float("inf")).leechers == 0


def test_format_normalizes_page_url() -> None:
    assert _format(page_url="").page_url is None
    assert _format(page_url="javascript:alert(1)").page_url is None
    assert _format(page_url="//example.com/torrent").page_url is None
    assert _format(page_url="http://[").page_url is None
    assert _format(page_url="https://example.com:bad/x").page_url is None
    assert _format(page_url="https://example.com/a b").page_url is None
    assert _format(page_url="https://user:pass@example.com/x").page_url is None
    assert _format(page_url="https://example.com/torrent").page_url == (
        "https://example.com/torrent"
    )


def test_format_clamps_negative_counters() -> None:
    assert _format(seeders=-1, leechers=-2).seeders == 0
    assert _format(seeders=-1, leechers=-2).leechers == 0


def test_format_rejects_overlong_fields() -> None:
    with pytest.raises(ValueError):
        _format(filename="x" * 513)
    with pytest.raises(ValueError):
        _format(magnet_link=MAGNET + "x" * 4096)


def test_format_non_numeric_seeders_default_to_zero() -> None:
    t = _format(seeders="", leechers=None)
    assert t.seeders == 0
    assert t.leechers == 0


def test_unsafe_source_still_builds_url_safe_ids() -> None:
    t = _format(source="weird source/ünïcode")
    assert "/" not in t.id
    assert " " not in t.id
    t.prepend_info("héllo wörld", 10)
    query, max_items, _, _ = Torrent.extract_info(t.id)
    assert query == "héllo wörld"
    assert max_items == 10
    assert "/" not in t.id and " " not in t.id


def test_safe_id_components_stay_readable() -> None:
    assert _format().id.startswith("nyaa.si-")


def test_prepend_and_extract_info() -> None:
    t = _format()
    t.prepend_info("sample show", 10)
    query, max_items, source, ref_id = Torrent.extract_info(t.id)
    assert (query, max_items, source, ref_id) == (
        "sample show",
        10,
        "nyaa.si",
        "a" * 40,
    )


def test_extract_info_keeps_hyphenated_source() -> None:
    t = _format(source="fitgirl-repacks.site")
    t.prepend_info("sample game", 0)
    query, max_items, source, _ = Torrent.extract_info(t.id)
    assert (query, max_items, source) == ("sample game", 0, "fitgirl-repacks.site")


def test_extract_info_roundtrip_with_compress62() -> None:
    t = _format()
    t.prepend_info("héllo", 25)
    assert Torrent.extract_info(t.id)[0] == "héllo"


def test_extract_info_invalid_id_raises() -> None:
    with pytest.raises(ValueError):
        Torrent.extract_info("bogus")


def test_cache_update_get_refresh_and_clean() -> None:
    cache = Cache(ttl=60)
    first = _format(magnet_link=f"magnet:?xt=urn:btih:{'b' * 40}&dn=x")
    second = _format(magnet_link=f"magnet:?xt=urn:btih:{'c' * 40}&dn=x")
    cache.update([first, second])

    assert cache.get(first.id) is first
    assert cache.get("missing") is None

    refreshed = int(time()) + 1
    cache.cache[first.id].timestamp = refreshed
    cache.clean()
    assert cache.get(first.id) is first

    expired = int(time()) - 100
    cache.cache[first.id].timestamp = expired
    cache.clean()
    assert cache.get(first.id) is None


def test_cache_get_rejects_and_drops_expired_entry() -> None:
    """A direct get must not resurrect an expired entry by refreshing it."""
    cache = Cache(ttl=60)
    first = _format()
    cache.update([first])
    cache.cache[first.id].timestamp = int(time()) - 100
    assert cache.get(first.id) is None
    assert first.id not in cache.cache


def test_cache_enforces_max_size() -> None:
    cache = Cache(ttl=60, max_size=2)
    first = _format(magnet_link=f"magnet:?xt=urn:btih:{'b' * 40}&dn=x")
    second = _format(magnet_link=f"magnet:?xt=urn:btih:{'c' * 40}&dn=x")
    third = _format(magnet_link=f"magnet:?xt=urn:btih:{'d' * 40}&dn=x")
    cache.update([first])
    cache.update([second])
    cache.update([third])
    assert first.id not in cache.cache
    assert second.id in cache.cache
    assert third.id in cache.cache


def test_cache_max_size_zero_is_unbounded() -> None:
    cache = Cache(ttl=60, max_size=0)
    for i in range(5):
        torrent = _format(magnet_link=f"magnet:?xt=urn:btih:{i:040x}&dn={i}")
        cache.update([torrent])
    assert len(cache.cache) == 5
