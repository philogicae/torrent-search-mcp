"""Telegram access auth: pairing challenges and the authorized-session store.

Flow: the Web UI asks the API for a one-time pairing code (challenge). The
user pastes it into their MCP agent together with their Telegram chat id;
the agent calls the register endpoint (gated by
``TORRENT_SEARCH_API_KEY``) or the ``authorize_webapp`` tool.
Once approved, the browser claims the challenge and receives a long-lived
random session token in an HttpOnly cookie. The server persists only SHA-256
token hashes (``authorized_tokens.json``,
created on startup if missing). Each token maps to one chat id and multiple
sessions per chat id (one per browser) coexist; logout revokes a single
session.
"""

import hashlib
import json
import logging
import os
import secrets
import string
import tempfile
import time
from math import isfinite
from pathlib import Path
from typing import Any, TypeGuard

logger = logging.getLogger("Torrent Search")

SESSION_TTL_SECONDS = 30 * 24 * 3600  # sessions older than this are purged
DEFAULT_AUTH_FILE = "./authorized_tokens.json"
DEFAULT_CHALLENGE_TTL = 300.0  # 5 minutes to get the code approved
MAX_PENDING_CHALLENGES = 50
MAX_SESSIONS_PER_CHAT = 20
MAX_SESSIONS = 1000
_CODE_ALPHABET = string.ascii_letters + string.digits
_CODE_LENGTH = 16


def hash_token(token: str) -> str:
    """SHA-256 of a session token; only hashes ever touch disk."""
    return hashlib.sha256(token.encode()).hexdigest()


def _valid_token_hash(value: Any) -> TypeGuard[str]:
    return (
        isinstance(value, str)
        and len(value) == 64
        and all(character in string.hexdigits for character in value)
    )


def _valid_chat_id(value: Any) -> TypeGuard[str]:
    return (
        isinstance(value, str)
        and bool(value)
        and len(value) <= 128
        and all(ord(character) >= 32 for character in value)
    )


def _parse_session_entry(entry: Any) -> tuple[str, dict[str, float | str]] | None:
    if not isinstance(entry, dict):
        return None
    token_hash = entry.get("token_hash")
    chat_id = entry.get("chat_id")
    if not _valid_token_hash(token_hash) or not _valid_chat_id(chat_id):
        return None
    try:
        created = float(entry.get("created", 0))
    except (TypeError, ValueError, OverflowError):
        return None
    if not isfinite(created) or created < 0:
        return None
    return token_hash, {"chat_id": chat_id, "created": created}


class TelegramAuthStore:
    """Persistent session store: ``token hash -> chat id`` allow-list.

    The file is re-read whenever its mtime+size change, so a standalone MCP
    process and the REST API can share one ``authorized_tokens.json``.
    The file is created empty if missing; a corrupt file fails closed.
    """

    def __init__(self, path: str | os.PathLike[str] | None = None) -> None:
        self.path = Path(path or os.getenv("TELEGRAM_AUTH_FILE") or DEFAULT_AUTH_FILE)
        self._sessions: dict[str, dict[str, float | str]] = {}  # token_hash -> entry
        self._fingerprint: tuple[int, int] | None = None
        self._loaded = False
        if not self.path.exists():
            try:
                self.save()
            except OSError:
                logger.warning(
                    "Cannot create %s; sessions will not persist.", self.path
                )
        self._purge_expired()

    def _purge_expired(self) -> None:
        """Startup-only sweep: drop sessions older than ``SESSION_TTL_SECONDS``."""
        self._reload_if_changed()
        cutoff = time.time() - SESSION_TTL_SECONDS
        stale = [
            token_hash
            for token_hash, entry in self._sessions.items()
            if float(entry.get("created", 0)) < cutoff
        ]
        for token_hash in stale:
            del self._sessions[token_hash]
        before = len(self._sessions)
        self._enforce_session_limits()
        if stale or len(self._sessions) != before:
            self.save()

    def _reload_if_changed(self) -> None:
        try:
            stat = self.path.stat()
            fingerprint = (stat.st_mtime_ns, stat.st_size)
        except OSError:
            if self._loaded:
                return  # file vanished between checks; keep in-memory state
            self._sessions, self._fingerprint, self._loaded = {}, None, True
            return
        if self._loaded and fingerprint == self._fingerprint:
            return
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            sessions = data["sessions"] if isinstance(data, dict) else []
            loaded: dict[str, dict[str, float | str]] = {}
            if isinstance(sessions, list):
                for entry in sessions:
                    parsed = _parse_session_entry(entry)
                    if parsed is not None:
                        token_hash, session = parsed
                        loaded[token_hash] = session
            self._sessions = loaded
            self._fingerprint = fingerprint
        except FileNotFoundError:
            self._sessions, self._fingerprint = {}, fingerprint
        except Exception:  # noqa: BLE001 - corrupt store must fail closed
            logger.warning("Invalid telegram auth file %s; ignoring.", self.path)
            self._sessions, self._fingerprint = {}, fingerprint
        self._loaded = True

    def save(self) -> None:
        """Atomically persist the session hashes with tight permissions."""
        payload = {
            "version": 1,
            "sessions": [
                {
                    "chat_id": entry["chat_id"],
                    "token_hash": token_hash,
                    "created": entry["created"],
                }
                for token_hash, entry in sorted(
                    self._sessions.items(), key=lambda item: str(item[1]["chat_id"])
                )
            ],
        }
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp_name = tempfile.mkstemp(
            dir=self.path.parent, prefix=".authorized-tokens-", suffix=".tmp"
        )
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                json.dump(payload, handle, indent=2)
                handle.write("\n")
                handle.flush()
                os.fsync(handle.fileno())
            os.chmod(tmp_name, 0o600)
            os.replace(tmp_name, self.path)
        except BaseException:
            try:
                os.unlink(tmp_name)
            except OSError:
                pass
            raise
        self._fingerprint = (self.path.stat().st_mtime_ns, self.path.stat().st_size)
        self._loaded = True

    def add_session(self, chat_id: str, token: str) -> None:
        """Register one session token for ``chat_id``; several may coexist."""
        self._reload_if_changed()
        self._sessions[hash_token(token)] = {
            "chat_id": str(chat_id),
            "created": int(time.time()),
        }
        self._enforce_session_limits()
        self.save()

    def _enforce_session_limits(self) -> None:
        """Bound per-chat and global session counts (oldest are revoked)."""
        by_chat: dict[str, list[tuple[float, str]]] = {}
        for token_hash, entry in self._sessions.items():
            by_chat.setdefault(str(entry["chat_id"]), []).append(
                (float(entry.get("created", 0)), token_hash)
            )
        for entries in by_chat.values():
            entries.sort()
            for _, token_hash in entries[:-MAX_SESSIONS_PER_CHAT]:
                del self._sessions[token_hash]
        if len(self._sessions) > MAX_SESSIONS:
            oldest = sorted(
                self._sessions.items(),
                key=lambda item: float(item[1].get("created", 0)),
            )[: len(self._sessions) - MAX_SESSIONS]
            for token_hash, _ in oldest:
                del self._sessions[token_hash]

    def chat_id_for_token(self, token: str) -> str | None:
        self._reload_if_changed()
        token_hash = hash_token(token)
        entry = self._sessions.get(token_hash)
        if not entry:
            return None
        if float(entry["created"]) + SESSION_TTL_SECONDS <= time.time():
            del self._sessions[token_hash]
            self.save()
            return None
        return str(entry["chat_id"])

    def remove_token(self, token: str) -> bool:
        """Revoke the session matching ``token``; True when one was removed."""
        self._reload_if_changed()
        if self._sessions.pop(hash_token(token), None):
            self.save()
            return True
        return False

    def __len__(self) -> int:
        self._reload_if_changed()
        return len(self._sessions)


class ChallengeCapacityError(RuntimeError):
    """Raised when no pending pairing slot is available."""


class ChallengeManager:
    """In-memory pairing codes: ``pending -> approved -> consumed``.

    Codes are single-use, TTL-bounded and capacity-capped. ``approve`` marks
    a pending code approved together with the registrant's chat id;
    ``consume`` exchanges an approved code for a session exactly once
    (browser side) and returns that chat id.
    """

    def __init__(
        self, ttl: float | None = None, max_pending: int = MAX_PENDING_CHALLENGES
    ) -> None:
        self.ttl = ttl if ttl is not None else DEFAULT_CHALLENGE_TTL
        self.max_pending = max_pending
        self._pending: dict[str, float] = {}  # code -> expires (monotonic)
        self._approved: dict[str, tuple[float, str]] = {}  # code -> (expires, chat_id)

    def _sweep(self) -> None:
        now = time.monotonic()
        for code, expires in [(c, e) for c, e in self._pending.items() if e <= now]:
            del self._pending[code]
            logger.info("Pairing challenge expired unused.")
        for code, (expires, _chat_id) in [
            (c, e) for c, e in self._approved.items() if e[0] <= now
        ]:
            del self._approved[code]
            logger.info("Approved pairing code expired unclaimed.")

    def consume(self, code: str) -> str | None:
        """Exchange an approved code exactly once; returns its chat id."""
        self._sweep()
        entry = self._approved.pop(code, None)
        if entry is None:
            return None
        expires, chat_id = entry
        if expires <= time.monotonic():
            return None
        return chat_id

    def create(self) -> tuple[str, float]:
        """Return a fresh ``(code, ttl_seconds)``.

        Codes are restricted to ASCII letters and digits so they survive
        manual typing, QR-code scanning, and Telegram deep-link text
        parameters without any URL-encoding ambiguity.
        """
        self._sweep()
        if self.max_pending > 0 and len(self._pending) >= self.max_pending:
            raise ChallengeCapacityError("pairing challenge capacity reached")
        code = "".join(secrets.choice(_CODE_ALPHABET) for _ in range(_CODE_LENGTH))
        self._pending[code] = time.monotonic() + self.ttl
        return code, self.ttl

    def poll(self, code: str) -> str:
        """``"pending"`` or ``"approved"``; anything else reads as expired."""
        self._sweep()
        if code in self._approved:
            return "approved"
        return "pending" if code in self._pending else "expired"

    def approve(self, code: str, chat_id: str) -> bool:
        """Mark a pending code approved, bound to the registrant's chat id."""
        self._sweep()
        expires = self._pending.pop(code, None)
        if expires is None or expires <= time.monotonic():
            return False
        self._approved[code] = (expires, chat_id)
        return True

    def cancel(self, code: str) -> bool:
        return self._pending.pop(code, None) is not None

    def __len__(self) -> int:
        self._sweep()
        return len(self._pending)


class RateLimiter:
    """Tiny sliding-window limiter (per key), in-memory, no dependencies."""

    def __init__(
        self, max_events: int, per_seconds: float, max_keys: int = 2_000
    ) -> None:
        self.max_events = max_events
        self.per_seconds = per_seconds
        self.max_keys = max_keys
        self._events: dict[str, list[float]] = {}

    def _evict_oldest_key(self) -> None:
        oldest = min(
            self._events,
            key=lambda key: self._events[key][-1] if self._events[key] else 0.0,
        )
        del self._events[oldest]

    def allow(self, key: str) -> bool:
        now = time.monotonic()
        window = self._events.get(key)
        if window is None:
            # Bound the key set: client IPs are attacker-controlled, so an
            # unbounded dict would be a slow memory leak.
            if self.max_keys > 0 and len(self._events) >= self.max_keys:
                self._evict_oldest_key()
            window = self._events[key] = []
        cutoff = now - self.per_seconds
        while window and window[0] <= cutoff:
            window.pop(0)
        if len(window) >= self.max_events:
            return False
        window.append(now)
        return True


def new_session_token() -> str:
    return secrets.token_urlsafe(32)


__all__: list[str] = [
    "SESSION_TTL_SECONDS",
    "ChallengeCapacityError",
    "ChallengeManager",
    "RateLimiter",
    "TelegramAuthStore",
    "hash_token",
    "new_session_token",
]
