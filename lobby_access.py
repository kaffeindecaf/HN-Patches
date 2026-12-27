"""Access control, admission policy, password hashing, and browser filtering for lobbies.

Implements Open, Password Only (PBKDF2-SHA256 + constant-time comparison + per-peer
attempt rate limiting), and Friends Only (host-controlled Steam-ID/peer allowlist and
blocklist enforced server-side before gameplay join and on reconnect), plus protocol/build
compatibility checks and lobby search/region filtering.
"""

from __future__ import annotations

from dataclasses import dataclass, field
import hashlib
import secrets
from typing import Any

from campaign_data import (
    DEFAULT_REGION,
    MOD_VERSION,
    PROTOCOL_VERSION,
    SUPPORTED_PROTOCOLS,
    SUPPORTED_REGIONS,
    TARGET_STEAM_BUILD_ID,
)

VALID_VISIBILITIES = ("open", "password", "friends_only")
PASSWORD_MAX_ATTEMPTS = 5
PASSWORD_WINDOW_SECONDS = 30.0
MAX_ALLOWLIST_SIZE = 64


def normalize_visibility(value: Any) -> str | None:
    """Normalize visibility input, supporting 'friends' as an alias for 'friends_only'."""
    if not isinstance(value, str):
        return None
    cleaned = value.strip().lower()
    if cleaned == "friends":
        return "friends_only"
    if cleaned in VALID_VISIBILITIES:
        return cleaned
    return None


def validate_peer_id(value: Any, *, field_name: str = "steam_id") -> str:
    """Validate a Steam-ID / authenticated peer identifier string."""
    if not isinstance(value, str):
        raise ValueError(f"{field_name} must be text.")
    cleaned = value.strip()
    if not cleaned or len(cleaned) > 64 or not cleaned.isprintable() or any(ch.isspace() for ch in cleaned):
        raise ValueError(f"{field_name} must be 1-64 non-whitespace printable characters.")
    return cleaned


def normalize_region(value: Any) -> str | None:
    if value is None:
        return DEFAULT_REGION
    if not isinstance(value, str):
        return None
    cleaned = value.strip().lower()
    if cleaned in SUPPORTED_REGIONS:
        return cleaned
    return None


def password_digest(password: str, salt: bytes) -> bytes:
    return hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, 200_000)


def check_compatibility(
    *,
    host_protocol: str,
    host_build: str,
    client_protocol: str | None = None,
    client_build: str | None = None,
) -> tuple[bool, str | None, str | None, dict[str, Any]]:
    """Verify client/host protocol and Steam build compatibility.

    Returns (compatible, error_code, error_message, details).
    Omitting client_protocol or client_build preserves backward compatibility
    for legacy clients while rejecting any explicitly mismatched build/protocol.
    """
    details: dict[str, Any] = {
        "host_protocol": host_protocol,
        "host_build": host_build,
    }
    if client_protocol is not None:
        details["client_protocol"] = client_protocol
        if client_protocol != host_protocol:
            return (
                False,
                "protocol_mismatch",
                f"Protocol mismatch: host uses {host_protocol}, client sent {client_protocol}.",
                details,
            )

    if client_build is not None:
        details["client_build"] = client_build
        if client_build != host_build:
            return (
                False,
                "build_mismatch",
                f"Build mismatch: host runs build {host_build}, client runs build {client_build}.",
                details,
            )

    return True, None, None, details


@dataclass
class LobbyAccessPolicy:
    """Encapsulates lobby access mode, password verifier, friends allowlist, and rate limits."""

    visibility: str = "open"
    host_steam_id: str | None = None
    password_salt: bytes = b""
    password_hash: bytes = b""
    allowed_friends: set[str] = field(default_factory=set)
    blocked_friends: set[str] = field(default_factory=set)
    protocol_version: str = PROTOCOL_VERSION
    steam_build_id: str = TARGET_STEAM_BUILD_ID
    mod_version: str = MOD_VERSION
    region: str = DEFAULT_REGION
    _failed_attempts: dict[str, list[float]] = field(default_factory=dict)

    @classmethod
    def create(
        cls,
        *,
        visibility: str,
        password: str | None = None,
        host_steam_id: str | None = None,
        allowed_friends: list[str] | tuple[str, ...] | set[str] | None = None,
        protocol_version: str = PROTOCOL_VERSION,
        steam_build_id: str = TARGET_STEAM_BUILD_ID,
        mod_version: str = MOD_VERSION,
        region: str = DEFAULT_REGION,
    ) -> "LobbyAccessPolicy":
        salt = b""
        digest = b""
        if visibility == "password":
            if password is None:
                raise ValueError("Password is required for password visibility.")
            salt = secrets.token_bytes(16)
            digest = password_digest(password, salt)
        friends_set: set[str] = set()
        if allowed_friends:
            for item in allowed_friends:
                friends_set.add(validate_peer_id(item, field_name="allowed_friends entry"))
        return cls(
            visibility=visibility,
            host_steam_id=host_steam_id,
            password_salt=salt,
            password_hash=digest,
            allowed_friends=friends_set,
            protocol_version=protocol_version,
            steam_build_id=steam_build_id,
            mod_version=mod_version,
            region=region,
        )

    def is_rate_limited(self, peer_key: str, now: float) -> bool:
        timestamps = self._failed_attempts.get(peer_key)
        if not timestamps:
            return False
        cutoff = now - PASSWORD_WINDOW_SECONDS
        recent = [ts for ts in timestamps if ts > cutoff]
        if recent:
            self._failed_attempts[peer_key] = recent
        else:
            self._failed_attempts.pop(peer_key, None)
        return len(recent) >= PASSWORD_MAX_ATTEMPTS

    def record_failed_attempt(self, peer_key: str, now: float) -> int:
        cutoff = now - PASSWORD_WINDOW_SECONDS
        recent = [ts for ts in self._failed_attempts.get(peer_key, ()) if ts > cutoff]
        recent.append(now)
        self._failed_attempts[peer_key] = recent
        return len(recent)

    def reserve_password_attempt(self, peer_keys: tuple[str, ...], now: float) -> tuple[bool, int]:
        """Atomically check and reserve a password attempt across all peer keys under lock.

        Prevents both player-name rotation bypasses and concurrent burst TOCTOU races
        while PBKDF2 executes outside the store lock.
        """
        cutoff = now - PASSWORD_WINDOW_SECONDS
        max_existing = 0
        cleaned_lists: dict[str, list[float]] = {}
        for key in peer_keys:
            recent = [ts for ts in self._failed_attempts.get(key, ()) if ts > cutoff]
            cleaned_lists[key] = recent
            if len(recent) > max_existing:
                max_existing = len(recent)
        if max_existing >= PASSWORD_MAX_ATTEMPTS:
            for key, recent in cleaned_lists.items():
                if recent:
                    self._failed_attempts[key] = recent
                else:
                    self._failed_attempts.pop(key, None)
            return False, max_existing
        max_after = 0
        for key, recent in cleaned_lists.items():
            recent.append(now)
            self._failed_attempts[key] = recent
            if len(recent) > max_after:
                max_after = len(recent)
        return True, max_after

    def clear_failed_attempts_for(self, peer_keys: tuple[str, ...]) -> None:
        for key in peer_keys:
            self._failed_attempts.pop(key, None)

    def clear_failed_attempts(self, peer_key: str) -> None:
        self._failed_attempts.pop(peer_key, None)

    def verify_password(self, candidate_password: str) -> bool:
        """Verify candidate password in constant time. Safe to call outside locks."""
        candidate = password_digest(candidate_password, self.password_salt)
        return secrets.compare_digest(candidate, self.password_hash)

    def is_friend_allowed(self, peer_steam_id: str | None) -> bool:
        """Verify an authenticated peer is the host or an active non-blocked immediate friend."""
        if not peer_steam_id:
            return False
        if self.host_steam_id and peer_steam_id == self.host_steam_id:
            return True
        if peer_steam_id in self.blocked_friends:
            return False
        return peer_steam_id in self.allowed_friends

    def is_visible_in_browser(self, requester_steam_id: str | None = None) -> bool:
        """Open and Password lobbies are discoverable publicly; Friends Only requires relationship."""
        if self.visibility in ("open", "password"):
            return True
        if self.visibility == "friends_only":
            return self.is_friend_allowed(requester_steam_id)
        return False

    def update_friends(
        self,
        op: str,
        *,
        steam_id: str | None = None,
        steam_ids: list[str] | None = None,
    ) -> dict[str, list[str]]:
        """Host-only allowlist/blocklist mutation."""
        targets: list[str] = []
        if steam_id is not None:
            targets.append(validate_peer_id(steam_id, field_name="steam_id"))
        if steam_ids is not None:
            if not isinstance(steam_ids, list):
                raise ValueError("steam_ids must be a list of strings.")
            for entry in steam_ids:
                targets.append(validate_peer_id(entry, field_name="steam_ids entry"))

        if op == "set":
            if len(targets) > MAX_ALLOWLIST_SIZE:
                raise ValueError(f"Allowlist cannot exceed {MAX_ALLOWLIST_SIZE} entries.")
            self.allowed_friends = set(targets) - self.blocked_friends
        elif op == "add":
            if not targets:
                raise ValueError("Provide steam_id or steam_ids to add.")
            if len(self.allowed_friends | set(targets)) > MAX_ALLOWLIST_SIZE:
                raise ValueError(f"Allowlist cannot exceed {MAX_ALLOWLIST_SIZE} entries.")
            for entry in targets:
                self.blocked_friends.discard(entry)
                self.allowed_friends.add(entry)
        elif op == "remove":
            if not targets:
                raise ValueError("Provide steam_id or steam_ids to remove.")
            for entry in targets:
                self.allowed_friends.discard(entry)
        elif op == "block":
            if not targets:
                raise ValueError("Provide steam_id or steam_ids to block.")
            for entry in targets:
                self.allowed_friends.discard(entry)
                self.blocked_friends.add(entry)
        elif op == "unblock":
            if not targets:
                raise ValueError("Provide steam_id or steam_ids to unblock.")
            for entry in targets:
                self.blocked_friends.discard(entry)
        else:
            raise ValueError("Unsupported friends operation.")

        return {
            "allowed_friends": sorted(self.allowed_friends),
            "blocked_friends": sorted(self.blocked_friends),
        }


def matches_browser_filters(
    summary: dict[str, Any],
    policy: LobbyAccessPolicy,
    *,
    region: str | None = None,
    search: str | None = None,
    access: str | None = None,
    act: int | None = None,
    compatible_only: bool = False,
    client_protocol: str | None = None,
    client_build: str | None = None,
    requester_steam_id: str | None = None,
) -> tuple[bool, bool]:
    """Check whether a lobby matches browser filters and compute its compatibility flag.

    Returns (matches_filter, is_compatible).
    """
    if not policy.is_visible_in_browser(requester_steam_id):
        return False, False

    compatible, _, _, _ = check_compatibility(
        host_protocol=policy.protocol_version,
        host_build=policy.steam_build_id,
        client_protocol=client_protocol,
        client_build=client_build,
    )
    if compatible_only and not compatible:
        return False, compatible

    if region and region != "all" and region != "global":
        if summary["region"] != region and summary["region"] != "global":
            return False, compatible

    if access:
        normalized = normalize_visibility(access)
        if normalized and summary["visibility"] != normalized:
            return False, compatible

    if act is not None and summary["act"] != act:
        return False, compatible

    if search:
        needle = search.strip().casefold()
        if needle:
            haystack = f"{summary['name']} {summary['host']} {summary['region']}".casefold()
            if needle not in haystack:
                return False, compatible

    return True, compatible
