"""N-player host-authoritative lobby and campaign synchronization HTTP server."""

from __future__ import annotations

import argparse
from dataclasses import dataclass, field
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import math
import random
import secrets
from threading import Lock
from time import monotonic, sleep as time_sleep
import traceback
from typing import Any, Callable
from urllib.parse import parse_qs, urlsplit

from campaign_data import (
    DEFAULT_REGION,
    MOD_VERSION,
    PROTOCOL_VERSION,
    TARGET_STEAM_BUILD_ID,
    VALID_ACTS,
    catalog_summary,
)
from lobby_access import (
    LobbyAccessPolicy,
    check_compatibility,
    matches_browser_filters,
    normalize_region,
    normalize_visibility,
    password_digest,
    validate_peer_id,
)
from sync_engine import (
    SyncEngine,
    SyncError,
    configure_sync_logging,
    install_exception_hooks,
    log_event,
)

DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 8765
MAX_REQUEST_BYTES = 4096
MAX_DISCARD_BYTES = 65536
MAX_LOBBIES = 128
LOBBY_CAPACITY = 4
MIN_LOBBY_CAPACITY = 2
MAX_LOBBY_CAPACITY = 16
RECONNECT_GRACE_SECONDS = 120


class ApiError(Exception):
    def __init__(
        self,
        status: int | HTTPStatus,
        message: str,
        *,
        code: str = "bad_request",
        details: dict[str, Any] | None = None,
        snapshot: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.status = int(status)
        self.code = code
        self.details = details or {}
        self.snapshot = snapshot
        severity = "ERROR" if self.status >= 500 else ("MISMATCH" if self.code in (
            "build_mismatch",
            "protocol_mismatch",
            "stale_item_revision",
            "conflict_item_taken",
            "conflict_item_unavailable",
            "stale_transition_id",
            "invalid_epoch",
            "wrong_world_act",
            "state_hash_mismatch",
        ) else "WARN")
        log_event(
            severity,
            "server.api",
            f"ApiError {self.code} ({self.status}): {message}",
            status=self.status,
            code=self.code,
            details=self.details if self.details else None,
        )


def required_text(body: dict[str, Any], key: str, max_length: int) -> str:
    value = body.get(key)
    if not isinstance(value, str):
        raise ApiError(HTTPStatus.BAD_REQUEST, f"{key} must be text.", code="bad_request")
    value = value.strip()
    if not value or len(value) > max_length or not value.isprintable():
        raise ApiError(
            HTTPStatus.BAD_REQUEST,
            f"{key} must have 1–{max_length} printable characters.",
            code="bad_request",
        )
    return value


def optional_text(body: dict[str, Any], key: str, max_length: int) -> str | None:
    value = body.get(key)
    if value is None:
        return None
    if not isinstance(value, str):
        raise ApiError(HTTPStatus.BAD_REQUEST, f"{key} must be text.", code="bad_request")
    value = value.strip()
    if not value:
        return None
    if len(value) > max_length or not value.isprintable():
        raise ApiError(
            HTTPStatus.BAD_REQUEST,
            f"{key} must have 1–{max_length} printable characters.",
            code="bad_request",
        )
    return value


def _safe_finite_float(value: Any) -> float | None:
    if type(value) not in (int, float):
        return None
    try:
        num = float(value)
    except OverflowError:
        return None
    return num if math.isfinite(num) else None


def password_from(body: dict[str, Any]) -> str:
    value = body.get("password")
    if not isinstance(value, str) or not 1 <= len(value) <= 64 or not value.isprintable():
        raise ApiError(
            HTTPStatus.BAD_REQUEST,
            "Password must have 1–64 printable characters.",
            code="password_required",
        )
    return value


class FaultInjector:
    """Optional test-only simulated network latency/jitter/drop hook (OFF by default)."""

    def __init__(
        self,
        *,
        rtt_ms: float = 0.0,
        jitter_ms: float = 0.0,
        drop_every_n: int = 0,
        drop_routes: tuple[str, ...] = (),
        drop_sequence: list[bool] | None = None,
        drop_mode: str = "http_503",  # "http_503" | "reset"
        seed: int = 42,
        sleep_fn: Callable[[float], None] = time_sleep,
    ) -> None:
        self.rtt_ms = max(0.0, float(rtt_ms))
        self.jitter_ms = max(0.0, float(jitter_ms))
        self.drop_every_n = max(0, int(drop_every_n))
        self.drop_routes = tuple(drop_routes)
        self.drop_sequence = list(drop_sequence) if drop_sequence is not None else None
        self.drop_mode = drop_mode
        self._rng = random.Random(seed)
        self._sleep = sleep_fn
        self._lock = Lock()
        self.total_requests = 0
        self.dropped_requests = 0
        self.delayed_requests = 0

    def before_dispatch(self, method: str, path: str) -> None:
        with self._lock:
            self.total_requests += 1
            count = self.total_requests
            route_matches = not self.drop_routes or any(r in path for r in self.drop_routes)
            should_drop = False
            if route_matches:
                if self.drop_sequence is not None and count - 1 < len(self.drop_sequence):
                    should_drop = bool(self.drop_sequence[count - 1])
                elif self.drop_every_n > 0 and count % self.drop_every_n == 0:
                    should_drop = True
            delay_s = 0.0
            if self.rtt_ms > 0.0 or self.jitter_ms > 0.0:
                jitter = self._rng.uniform(-self.jitter_ms, self.jitter_ms) if self.jitter_ms else 0.0
                delay_s = max(0.0, (self.rtt_ms + jitter) / 1000.0)
                if delay_s > 0.0:
                    self.delayed_requests += 1
            if should_drop:
                self.dropped_requests += 1

        if delay_s > 0.0:
            self._sleep(delay_s)
        if should_drop:
            log_event(
                "WARN",
                "server.fault_injector",
                f"Simulated network drop ({self.drop_mode}) for {method} {path}",
                request_number=count,
                method=method,
                path=path,
                drop_mode=self.drop_mode,
            )
            if self.drop_mode == "reset":
                raise ConnectionResetError("Simulated network drop.")
            raise ApiError(
                HTTPStatus.SERVICE_UNAVAILABLE,
                "Simulated network packet drop.",
                code="simulated_drop",
                details={"request_number": count, "method": method, "path": path},
            )


@dataclass
class Member:
    player_id: str
    member_gen: int
    name: str
    last_seen: float
    steam_id: str | None = None
    ready: bool = False


@dataclass
class Lobby:
    id: str
    session_id: str
    name: str
    act: int
    host_token: str
    capacity: int
    policy: LobbyAccessPolicy
    engine: SyncEngine
    members: dict[str, Member] = field(default_factory=dict)
    revoked_tokens: set[str] = field(default_factory=set)
    _player_seq: int = 0
    _player_gens: dict[str, int] = field(default_factory=dict)

    @property
    def visibility(self) -> str:
        return self.policy.visibility

    @property
    def started(self) -> bool:
        return self.engine.started

    @property
    def checkpoint(self) -> str | None:
        return self.engine.checkpoint

    def next_player_identity(self, name: str) -> tuple[str, int]:
        self._player_seq += 1
        player_id = f"p-{self._player_seq}"
        key = name.casefold()
        next_gen = self._player_gens.get(key, 0) + 1
        self._player_gens[key] = next_gen
        return player_id, next_gen

    def host_name(self) -> str:
        host = self.members.get(self.host_token)
        return host.name if host is not None else ""

    def snapshot(self, *, detail: bool = True, compatible: bool = True) -> dict[str, Any]:
        self.engine.check_timeouts()
        result: dict[str, Any] = {
            "id": self.id,
            "session_id": self.session_id,
            "name": self.name,
            "host": self.host_name(),
            "act": self.engine.act,
            "visibility": self.policy.visibility,
            "players": len(self.members),
            "capacity": self.capacity,
            "started": self.engine.started,
            "checkpoint": self.engine.checkpoint,
            "current_boundary": self.engine.current_boundary,
            "phase": self.engine.phase,
            "region": self.policy.region,
            "protocol_version": self.policy.protocol_version,
            "mod_version": self.policy.mod_version,
            "steam_build_id": self.policy.steam_build_id,
            "state_rev": self.engine.state_rev,
            "modifiers": dict(self.engine.modifiers),
            "joinable": len(self.members) < self.capacity,
            "compatible": compatible,
            "allowlist_count": len(self.policy.allowed_friends),
        }
        if detail:
            members_list: list[dict[str, Any]] = []
            for token, member in self.members.items():
                pstate = self.engine.players.get(member.player_id)
                if pstate is not None:
                    entry = pstate.to_dict()
                    entry["host"] = token == self.host_token
                    entry["is_host"] = token == self.host_token
                    entry["ready"] = pstate.ready
                else:
                    entry = {
                        "player_id": member.player_id,
                        "member_gen": member.member_gen,
                        "name": member.name,
                        "host": token == self.host_token,
                        "is_host": token == self.host_token,
                        "ready": member.ready,
                        "status": "connected",
                        "connected": True,
                    }
                members_list.append(entry)
            result["members"] = members_list
        return result


class LobbyStore:
    def __init__(
        self,
        *,
        clock: Callable[[], float] = monotonic,
        idle_timeout: float = RECONNECT_GRACE_SECONDS,
    ) -> None:
        self._lobbies: dict[str, Lobby] = {}
        self._lock = Lock()
        self._clock = clock
        self._idle_timeout = idle_timeout

    def expire_idle(self) -> None:
        with self._lock:
            now = self._clock()
            cutoff = now - self._idle_timeout
            for lobby_id, lobby in list(self._lobbies.items()):
                lobby.engine.check_timeouts()
                host_member = lobby.members.get(lobby.host_token)
                if host_member is None or host_member.last_seen <= cutoff:
                    log_event(
                        "WARN",
                        "server.lease",
                        f"Host lease expired; closing lobby {lobby_id}",
                        lobby_id=lobby_id,
                        session_id=lobby.session_id,
                        idle_timeout_s=self._idle_timeout,
                    )
                    del self._lobbies[lobby_id]
                    continue
                expired_tokens = [
                    token
                    for token, member in lobby.members.items()
                    if token != lobby.host_token and member.last_seen <= cutoff
                ]
                for token in expired_tokens:
                    member = lobby.members.pop(token, None)
                    if member is not None:
                        log_event(
                            "WARN",
                            "server.lease",
                            f"Member lease expired for player '{member.player_id}' in lobby {lobby_id}",
                            lobby_id=lobby_id,
                            session_id=lobby.session_id,
                            player_id=member.player_id,
                            member_gen=member.member_gen,
                            idle_timeout_s=self._idle_timeout,
                        )
                        lobby.engine.remove_player(member.player_id, reason="lease_expired")

    def browse(self, query: dict[str, list[str]] | None = None) -> dict[str, Any]:
        params = query or {}
        region = params.get("region", [None])[0]
        search = params.get("q", params.get("search", [None]))[0]
        access = params.get("access", params.get("visibility", [None]))[0]
        act_raw = params.get("act", [None])[0]
        compatible_only = params.get("compatible_only", ["0"])[0] in ("1", "true", "True", "yes")
        client_protocol = params.get("protocol", params.get("protocol_version", [None]))[0]
        client_build = params.get("build", params.get("steam_build_id", [None]))[0]
        requester_steam_id = params.get("steam_id", [None])[0]

        act_filter: int | None = None
        if act_raw is not None and act_raw != "":
            try:
                act_filter = int(act_raw)
            except ValueError:
                raise ApiError(HTTPStatus.BAD_REQUEST, "act filter must be 1, 2, or 3.", code="bad_request") from None

        with self._lock:
            results: list[dict[str, Any]] = []
            for lobby in self._lobbies.values():
                summary = lobby.snapshot(detail=False)
                matched, compatible = matches_browser_filters(
                    summary,
                    lobby.policy,
                    region=region,
                    search=search,
                    access=access,
                    act=act_filter,
                    compatible_only=compatible_only,
                    client_protocol=client_protocol,
                    client_build=client_build,
                    requester_steam_id=requester_steam_id,
                )
                if matched:
                    summary["compatible"] = compatible
                    results.append(summary)
            return {"lobbies": results}

    def create(self, body: dict[str, Any]) -> dict[str, Any]:
        name = required_text(body, "name", 64)
        player = required_text(body, "player", 32)
        act = body.get("act")
        if type(act) is not int or act not in VALID_ACTS:
            raise ApiError(HTTPStatus.BAD_REQUEST, "Choose Act 1, 2, or 3.", code="bad_request")

        visibility = normalize_visibility(body.get("visibility"))
        if visibility is None:
            raise ApiError(
                HTTPStatus.BAD_REQUEST,
                "Choose open, password, or friends_only visibility.",
                code="bad_request",
            )

        capacity = body.get("capacity", LOBBY_CAPACITY)
        if type(capacity) is not int or not (MIN_LOBBY_CAPACITY <= capacity <= MAX_LOBBY_CAPACITY):
            raise ApiError(
                HTTPStatus.BAD_REQUEST,
                f"capacity must be an integer between {MIN_LOBBY_CAPACITY} and {MAX_LOBBY_CAPACITY}.",
                code="bad_request",
            )

        region = normalize_region(body.get("region"))
        if region is None:
            raise ApiError(HTTPStatus.BAD_REQUEST, "Unsupported lobby region.", code="bad_request")

        protocol_version = optional_text(body, "protocol_version", 32) or PROTOCOL_VERSION
        steam_build_id = optional_text(body, "steam_build_id", 32) or TARGET_STEAM_BUILD_ID
        mod_version = optional_text(body, "mod_version", 32) or MOD_VERSION

        host_steam_id: str | None = None
        if body.get("steam_id") is not None:
            try:
                host_steam_id = validate_peer_id(body.get("steam_id"), field_name="steam_id")
            except ValueError as exc:
                raise ApiError(HTTPStatus.BAD_REQUEST, str(exc), code="bad_request") from None

        allowed_friends_raw = body.get("allowed_friends")
        if allowed_friends_raw is not None and not isinstance(allowed_friends_raw, list):
            raise ApiError(
                HTTPStatus.BAD_REQUEST,
                "allowed_friends must be a list of peer/Steam IDs.",
                code="bad_request",
            )

        transition_timeout_s = body.get("transition_timeout_s")
        if transition_timeout_s is not None:
            parsed_timeout = _safe_finite_float(transition_timeout_s)
            if parsed_timeout is None or not (0.1 <= parsed_timeout <= 300.0):
                raise ApiError(
                    HTTPStatus.BAD_REQUEST,
                    "transition_timeout_s must be between 0.1 and 300.0 seconds.",
                    code="bad_request",
                )
            transition_timeout_s = parsed_timeout

        initial_modifiers = body.get("modifiers")
        start_boundary = optional_text(body, "start_boundary", 32)
        password: str | None = None
        if visibility == "password":
            password = password_from(body)

        # Password PBKDF2 hashing runs outside the store lock to keep other lobbies responsive.
        try:
            policy = LobbyAccessPolicy.create(
                visibility=visibility,
                password=password,
                host_steam_id=host_steam_id,
                allowed_friends=allowed_friends_raw,
                protocol_version=protocol_version,
                steam_build_id=steam_build_id,
                mod_version=mod_version,
                region=region,
            )
        except ValueError as exc:
            raise ApiError(HTTPStatus.BAD_REQUEST, str(exc), code="bad_request") from None

        token = secrets.token_urlsafe(32)
        with self._lock:
            if len(self._lobbies) >= MAX_LOBBIES:
                raise ApiError(
                    HTTPStatus.SERVICE_UNAVAILABLE,
                    "This server has reached its lobby limit.",
                    code="server_full",
                )
            lobby_id = secrets.token_hex(6)
            while lobby_id in self._lobbies:
                lobby_id = secrets.token_hex(6)
            session_id = f"sess-{secrets.token_hex(6)}"
            if policy.visibility == "friends_only" and policy.host_steam_id is None:
                policy.host_steam_id = f"host-{lobby_id}"

            try:
                engine = SyncEngine(
                    session_id=session_id,
                    lobby_id=lobby_id,
                    act=act,
                    clock=self._clock,
                    protocol_version=protocol_version,
                    mod_version=mod_version,
                    steam_build_id=steam_build_id,
                    initial_modifiers=initial_modifiers,
                    transition_timeout_s=transition_timeout_s,
                    start_boundary=start_boundary,
                )
            except SyncError as exc:
                raise ApiError(exc.status, exc.message, code=exc.code, details=exc.details) from None

            lobby = Lobby(
                id=lobby_id,
                session_id=session_id,
                name=name,
                act=act,
                host_token=token,
                capacity=capacity,
                policy=policy,
                engine=engine,
            )
            player_id, member_gen = lobby.next_player_identity(player)
            lobby.members[token] = Member(
                player_id=player_id,
                member_gen=member_gen,
                name=player,
                last_seen=self._clock(),
                steam_id=policy.host_steam_id,
            )
            engine.add_player(player_id, player, is_host=True, member_gen=member_gen)
            self._lobbies[lobby.id] = lobby
            return {
                "lobby": lobby.snapshot(),
                "token": token,
                "player_id": player_id,
                "member_gen": member_gen,
                "is_host": True,
                "session_id": session_id,
                "snapshot": engine.snapshot(),
            }

    def _find(self, lobby_id: str) -> Lobby:
        lobby = self._lobbies.get(lobby_id)
        if lobby is None:
            raise ApiError(HTTPStatus.NOT_FOUND, "Lobby not found.", code="lobby_not_found")
        return lobby

    def _authenticate(self, lobby: Lobby, token: Any) -> tuple[str, Member, bool]:
        if isinstance(token, str) and token in lobby.revoked_tokens:
            raise ApiError(
                HTTPStatus.FORBIDDEN,
                "Friendship with the host is no longer active.",
                code="friends_only_denied",
            )
        if not isinstance(token, str) or token not in lobby.members:
            raise ApiError(
                HTTPStatus.FORBIDDEN,
                "A valid lobby membership is required.",
                code="invalid_membership",
            )
        member = lobby.members[token]
        is_host = token == lobby.host_token
        if lobby.policy.visibility == "friends_only" and not is_host:
            if not lobby.policy.is_friend_allowed(member.steam_id):
                del lobby.members[token]
                lobby.revoked_tokens.add(token)
                log_event(
                    "WARN",
                    "server.friends_only",
                    f"Friends-only membership revoked for player '{member.player_id}' in lobby {lobby.id}",
                    lobby_id=lobby.id,
                    session_id=lobby.session_id,
                    player_id=member.player_id,
                )
                lobby.engine.remove_player(member.player_id, reason="friendship_revoked")
                raise ApiError(
                    HTTPStatus.FORBIDDEN,
                    "Friendship with the host is no longer active.",
                    code="friends_only_denied",
                )
        member.last_seen = self._clock()
        return token, member, is_host

    def get(self, lobby_id: str, query: dict[str, list[str]] | None = None) -> dict[str, Any]:
        params = query or {}
        token = params.get("token", [None])[0]
        with self._lock:
            lobby = self._find(lobby_id)
            result: dict[str, Any] = {"lobby": lobby.snapshot()}
            if isinstance(token, str) and token in lobby.members:
                lobby.members[token].last_seen = self._clock()
                result["snapshot"] = lobby.engine.snapshot()
            return result

    def join(self, lobby_id: str, body: dict[str, Any], *, peer_addr: str = "local") -> dict[str, Any]:
        player = required_text(body, "player", 32)
        client_protocol = optional_text(body, "protocol_version", 32)
        client_build = optional_text(body, "steam_build_id", 32)
        peer_steam_id: str | None = None
        if body.get("steam_id") is not None:
            try:
                peer_steam_id = validate_peer_id(body.get("steam_id"), field_name="steam_id")
            except ValueError as exc:
                raise ApiError(HTTPStatus.BAD_REQUEST, str(exc), code="bad_request") from None

        rate_keys: tuple[str, ...] = (
            (f"addr:{peer_addr}", f"steam:{peer_steam_id}")
            if peer_steam_id
            else (f"addr:{peer_addr}",)
        )
        candidate_password: str | None = None
        attempt_count = 0

        with self._lock:
            lobby = self._find(lobby_id)
            policy = lobby.policy
            # Check build/protocol compatibility before admission.
            compatible, err_code, err_msg, details = check_compatibility(
                host_protocol=policy.protocol_version,
                host_build=policy.steam_build_id,
                client_protocol=client_protocol,
                client_build=client_build,
            )
            if not compatible:
                raise ApiError(
                    HTTPStatus.CONFLICT,
                    err_msg or "Host and guest need matching versions.",
                    code=err_code or "build_mismatch",
                    details=details,
                )

            if policy.visibility == "friends_only":
                if not policy.is_friend_allowed(peer_steam_id):
                    raise ApiError(
                        HTTPStatus.FORBIDDEN,
                        "This host accepts Steam friends only.",
                        code="friends_only_denied",
                        details={"visibility": "friends_only"},
                    )

            if policy.visibility == "password":
                # Validate password presence/shape before reserving a rate-limit slot.
                candidate_password = password_from(body)
                allowed, attempt_count = policy.reserve_password_attempt(rate_keys, self._clock())
                if not allowed:
                    raise ApiError(
                        HTTPStatus.TOO_MANY_REQUESTS,
                        "Too many failed password attempts. Please wait and try again.",
                        code="rate_limited",
                    )

        # Password PBKDF2 verification runs outside the lock for responsiveness;
        # attempt slot was already reserved atomically above to prevent burst TOCTOU.
        if policy.visibility == "password":
            assert candidate_password is not None
            if not policy.verify_password(candidate_password):
                raise ApiError(
                    HTTPStatus.FORBIDDEN,
                    "Incorrect lobby password.",
                    code="wrong_password",
                    details={"failed_attempts": attempt_count},
                )

        with self._lock:
            if self._lobbies.get(lobby_id) is not lobby:
                raise ApiError(HTTPStatus.NOT_FOUND, "Lobby not found.", code="lobby_not_found")
            if policy.visibility == "friends_only" and not policy.is_friend_allowed(peer_steam_id):
                raise ApiError(
                    HTTPStatus.FORBIDDEN,
                    "This host accepts Steam friends only.",
                    code="friends_only_denied",
                )
            if policy.visibility == "password":
                policy.clear_failed_attempts_for(rate_keys)
            if len(lobby.members) >= lobby.capacity:
                raise ApiError(
                    HTTPStatus.CONFLICT,
                    "The lobby is full.",
                    code="lobby_full",
                    details={"players": len(lobby.members), "capacity": lobby.capacity},
                )
            if any(member.name.casefold() == player.casefold() for member in lobby.members.values()):
                raise ApiError(
                    HTTPStatus.CONFLICT,
                    "That player name is already in the lobby.",
                    code="duplicate_player_name",
                )

            token = secrets.token_urlsafe(32)
            player_id, member_gen = lobby.next_player_identity(player)
            lobby.members[token] = Member(
                player_id=player_id,
                member_gen=member_gen,
                name=player,
                last_seen=self._clock(),
                steam_id=peer_steam_id,
            )
            _, queued = lobby.engine.add_player(
                player_id, player, is_host=False, member_gen=member_gen
            )
            return {
                "lobby": lobby.snapshot(),
                "token": token,
                "player_id": player_id,
                "member_gen": member_gen,
                "is_host": False,
                "session_id": lobby.session_id,
                "queued": queued,
                "snapshot": lobby.engine.snapshot(),
            }

    def update(self, lobby_id: str, action: str, body: dict[str, Any]) -> dict[str, Any]:
        valid_actions = {
            "ready",
            "start",
            "checkpoint",
            "leave",
            "reconnect",
            "friends",
            "snapshot",
            "sync",
            "items",
            "world",
            "cutscene",
            "gather",
            "water",
            "cart",
            "abilities",
            "modifiers",
            "neighbor",
            "recovery",
            "finale",
            "diagnostics",
        }
        if action not in valid_actions:
            raise ApiError(HTTPStatus.NOT_FOUND, "Route not found.", code="route_not_found")

        with self._lock:
            lobby = self._find(lobby_id)
            token, member, is_host = self._authenticate(lobby, body.get("token"))
            engine = lobby.engine

            try:
                if action == "reconnect":
                    # Validate optional steam_id strictly; never allow spoofing another peer's ID!
                    if "steam_id" in body and body["steam_id"] is not None:
                        try:
                            supplied_steam_id = validate_peer_id(body["steam_id"], field_name="steam_id")
                        except ValueError as exc:
                            raise ApiError(HTTPStatus.BAD_REQUEST, str(exc), code="bad_request") from None
                        if member.steam_id is not None and supplied_steam_id != member.steam_id:
                            raise ApiError(
                                HTTPStatus.FORBIDDEN,
                                "Authenticated peer identity mismatch.",
                                code="friends_only_denied",
                            )
                    # Friends-only check was already enforced against member.steam_id in _authenticate.
                    engine.mark_reconnected(member.player_id)
                    since_rev = body.get("since_rev")
                    client_hash = body.get("state_hash")
                    sync_payload = (
                        engine.sync_since(
                            since_rev,
                            client_state_hash=client_hash if isinstance(client_hash, str) else None,
                            actor_id=member.player_id,
                        )
                        if type(since_rev) is int
                        else None
                    )
                    return {
                        "lobby": lobby.snapshot(),
                        "token": token,
                        "player_id": member.player_id,
                        "member_gen": member.member_gen,
                        "is_host": is_host,
                        "session_id": lobby.session_id,
                        "snapshot": engine.snapshot(),
                        "sync": sync_payload,
                    }

                if action == "leave":
                    if is_host:
                        del self._lobbies[lobby_id]
                        return {"lobby": None}
                    del lobby.members[token]
                    engine.remove_player(member.player_id, reason="leave")
                    return {"lobby": lobby.snapshot(), "snapshot": engine.snapshot()}

                if action == "ready":
                    ready = body.get("ready")
                    if type(ready) is not bool:
                        raise ApiError(
                            HTTPStatus.BAD_REQUEST,
                            "ready must be true or false.",
                            code="bad_request",
                        )
                    member.ready = ready
                    engine.set_ready(member.player_id, ready)
                    return {"lobby": lobby.snapshot(), "snapshot": engine.snapshot()}

                if action == "start":
                    engine.start_session(member.player_id)
                    return {"lobby": lobby.snapshot(), "snapshot": engine.snapshot()}

                if action == "checkpoint":
                    checkpoint = required_text(body, "checkpoint", 96)
                    boundary_id = optional_text(body, "boundary_id", 32)
                    engine.set_checkpoint(member.player_id, checkpoint, boundary_id=boundary_id)
                    return {"lobby": lobby.snapshot(), "snapshot": engine.snapshot()}

                if action == "friends":
                    if not is_host:
                        raise ApiError(
                            HTTPStatus.FORBIDDEN,
                            "Only the host can manage the friends allowlist.",
                            code="host_only",
                        )
                    op = required_text(body, "op", 16)
                    try:
                        updated = lobby.policy.update_friends(
                            op,
                            steam_id=body.get("steam_id"),
                            steam_ids=body.get("steam_ids"),
                        )
                    except ValueError as exc:
                        raise ApiError(HTTPStatus.BAD_REQUEST, str(exc), code="bad_request") from None
                    evicted_players: list[str] = []
                    if lobby.policy.visibility == "friends_only":
                        revoked_tokens = [
                            tok
                            for tok, mem in lobby.members.items()
                            if tok != lobby.host_token and not lobby.policy.is_friend_allowed(mem.steam_id)
                        ]
                        for tok in revoked_tokens:
                            evicted = lobby.members.pop(tok, None)
                            if evicted is not None:
                                lobby.revoked_tokens.add(tok)
                                log_event(
                                    "WARN",
                                    "server.friends_only",
                                    f"Host allowlist update evicted player '{evicted.player_id}' from lobby {lobby_id}",
                                    lobby_id=lobby_id,
                                    session_id=lobby.session_id,
                                    player_id=evicted.player_id,
                                    op=op,
                                )
                                engine.remove_player(evicted.player_id, reason="friendship_revoked")
                                evicted_players.append(evicted.player_id)
                    return {"lobby": lobby.snapshot(), "evicted_players": evicted_players, **updated}

                if action == "snapshot":
                    return {"snapshot": engine.snapshot(), "lobby": lobby.snapshot()}

                if action == "sync":
                    since_rev = body.get("since_rev", 0)
                    if type(since_rev) is not int:
                        raise ApiError(
                            HTTPStatus.BAD_REQUEST,
                            "since_rev must be an integer.",
                            code="bad_request",
                        )
                    client_hash = body.get("state_hash")
                    if client_hash is not None and not isinstance(client_hash, str):
                        raise ApiError(
                            HTTPStatus.BAD_REQUEST,
                            "state_hash must be text.",
                            code="bad_request",
                        )
                    res = engine.sync_since(
                        since_rev,
                        client_state_hash=client_hash,
                        actor_id=member.player_id,
                    )
                    res["lobby"] = lobby.snapshot()
                    return res

                if action == "items":
                    op = required_text(body, "op", 16)
                    item_id = required_text(body, "item_id", 64)
                    expected_rev = body.get("expected_rev")
                    if expected_rev is not None and type(expected_rev) is not int:
                        raise ApiError(
                            HTTPStatus.BAD_REQUEST,
                            "expected_rev must be an integer.",
                            code="bad_request",
                        )
                    res = engine.item_op(
                        member.player_id,
                        op,
                        item_id,
                        target_id=optional_text(body, "target_id", 64),
                        location=optional_text(body, "location", 64),
                        expected_rev=expected_rev,
                        request_id=optional_text(body, "request_id", 64),
                    )
                    res["snapshot"] = engine.snapshot()
                    return res

                if action == "world":
                    object_id = required_text(body, "object_id", 64)
                    op = required_text(body, "op", 32)
                    val = body.get("value")
                    parsed_val: float | None = None
                    if val is not None:
                        if type(val) is bool:
                            parsed_val = 1.0 if val else 0.0
                        else:
                            parsed_val = _safe_finite_float(val)
                            if parsed_val is None:
                                raise ApiError(HTTPStatus.BAD_REQUEST, "value must be a finite number or bool.", code="bad_request")
                    res = engine.world_op(
                        member.player_id,
                        object_id,
                        op,
                        position=optional_text(body, "position", 64),
                        value=parsed_val,
                        item_id=optional_text(body, "item_id", 64),
                        request_id=optional_text(body, "request_id", 64),
                    )
                    res["snapshot"] = engine.snapshot()
                    return res

                if action == "cutscene":
                    op = required_text(body, "op", 32)
                    epoch = body.get("epoch")
                    if epoch is not None and type(epoch) is not int:
                        raise ApiError(HTTPStatus.BAD_REQUEST, "epoch must be an integer.", code="bad_request")
                    act = body.get("act")
                    if act is not None and type(act) is not int:
                        raise ApiError(HTTPStatus.BAD_REQUEST, "act must be an integer.", code="bad_request")
                    timeout_s = body.get("timeout_s")
                    parsed_timeout_s: float | None = None
                    if timeout_s is not None:
                        parsed_timeout_s = _safe_finite_float(timeout_s)
                        if parsed_timeout_s is None or parsed_timeout_s <= 0:
                            raise ApiError(HTTPStatus.BAD_REQUEST, "timeout_s must be positive.", code="bad_request")
                    enforce_abilities = body.get("enforce_abilities", False)
                    if type(enforce_abilities) is not bool:
                        raise ApiError(HTTPStatus.BAD_REQUEST, "enforce_abilities must be true or false.", code="bad_request")
                    res = engine.cutscene_op(
                        member.player_id,
                        op,
                        boundary_id=optional_text(body, "boundary_id", 32),
                        transition_id=optional_text(body, "transition_id", 64),
                        epoch=epoch,
                        act=act,
                        timeout_s=parsed_timeout_s,
                        enforce_abilities=enforce_abilities,
                        request_id=optional_text(body, "request_id", 64),
                    )
                    res["snapshot"] = engine.snapshot()
                    return res

                if action == "gather":
                    op = required_text(body, "op", 16)
                    res = engine.gather_op(
                        member.player_id,
                        op,
                        zone_id=optional_text(body, "zone_id", 64),
                        label=optional_text(body, "label", 64),
                        map_name=optional_text(body, "map_name", 64),
                        boundary_id=optional_text(body, "boundary_id", 32),
                        request_id=optional_text(body, "request_id", 64),
                    )
                    res["snapshot"] = engine.snapshot()
                    return res

                if action == "water":
                    op = required_text(body, "op", 16)
                    res = engine.water_op(
                        member.player_id,
                        op,
                        water_zone=optional_text(body, "water_zone", 64),
                        request_id=optional_text(body, "request_id", 64),
                    )
                    res["snapshot"] = engine.snapshot()
                    return res

                if action == "cart":
                    op = required_text(body, "op", 16)
                    res = engine.cart_op(
                        member.player_id,
                        op,
                        item_id=optional_text(body, "item_id", 64),
                        reason=optional_text(body, "reason", 64),
                        request_id=optional_text(body, "request_id", 64),
                    )
                    res["snapshot"] = engine.snapshot()
                    return res

                if action == "abilities":
                    op = required_text(body, "op", 16)
                    if op != "grant":
                        raise ApiError(HTTPStatus.BAD_REQUEST, f"Unsupported abilities op: {op}.", code="invalid_action")
                    ability_id = required_text(body, "ability_id", 32)
                    res = engine.grant_ability(
                        member.player_id,
                        ability_id,
                        target_player_id=optional_text(body, "target_player_id", 32),
                    )
                    res["snapshot"] = engine.snapshot()
                    return res

                if action == "modifiers":
                    updates = {k: v for k, v in body.items() if k != "token"}
                    res = engine.update_modifiers(member.player_id, updates)
                    res["snapshot"] = engine.snapshot()
                    return res

                if action == "neighbor":
                    op = required_text(body, "op", 32)
                    res = engine.neighbor_op(
                        member.player_id,
                        op,
                        target_player_id=optional_text(body, "target_player_id", 32),
                        neighbor_id=optional_text(body, "neighbor_id", 32) or "story_neighbor",
                        ai_state=optional_text(body, "ai_state", 32),
                        zone=optional_text(body, "zone", 64),
                    )
                    res["snapshot"] = engine.snapshot()
                    return res

                if action == "recovery":
                    op = required_text(body, "op", 16)
                    req_id = body.get("request_id")
                    ticket_serial = body.get("ticket_serial")
                    res = engine.recovery_op(
                        member.player_id,
                        op,
                        request_id=req_id,
                        ticket_serial=ticket_serial,
                        reason=optional_text(body, "reason", 96),
                    )
                    res["snapshot"] = engine.snapshot()
                    return res

                if action == "finale":
                    op = required_text(body, "op", 32)
                    phase = body.get("phase")
                    if phase is not None and type(phase) is not int:
                        raise ApiError(HTTPStatus.BAD_REQUEST, "phase must be an integer.", code="bad_request")
                    res = engine.finale_op(
                        member.player_id,
                        op,
                        device_id=optional_text(body, "device_id", 64),
                        phase=phase,
                        request_id=optional_text(body, "request_id", 64),
                    )
                    res["snapshot"] = engine.snapshot()
                    return res

                if action == "diagnostics":
                    since_seq = body.get("since_seq", 0)
                    limit = body.get("limit", 100)
                    if type(since_seq) is not int or since_seq < 0:
                        raise ApiError(HTTPStatus.BAD_REQUEST, "since_seq must be a non-negative integer.", code="bad_request")
                    if type(limit) is not int or limit < 1:
                        raise ApiError(HTTPStatus.BAD_REQUEST, "limit must be a positive integer.", code="bad_request")
                    return engine.get_diagnostics(since_seq=since_seq, limit=limit)

            except SyncError as exc:
                snap = engine.snapshot() if exc.include_snapshot else None
                raise ApiError(
                    exc.status,
                    exc.message,
                    code=exc.code,
                    details=exc.details,
                    snapshot=snap,
                ) from None

            raise ApiError(HTTPStatus.NOT_FOUND, "Route not found.", code="route_not_found")


class LobbyHttpServer(ThreadingHTTPServer):
    def __init__(
        self,
        address: tuple[str, int],
        *,
        clock: Callable[[], float] = monotonic,
        idle_timeout: float = RECONNECT_GRACE_SECONDS,
        fault_injector: FaultInjector | None = None,
    ) -> None:
        self.store = LobbyStore(clock=clock, idle_timeout=idle_timeout)
        self.fault_injector = fault_injector
        super().__init__(address, LobbyHttpHandler)

    def service_actions(self) -> None:
        self.store.expire_idle()


class LobbyHttpHandler(BaseHTTPRequestHandler):
    def setup(self) -> None:
        self.request.settimeout(5)
        super().setup()

    def log_message(self, format: str, *args: Any) -> None:
        # The desktop app owns status reporting; never log secrets to stderr.
        pass

    def _read_json(self) -> dict[str, Any]:
        if self.headers.get_content_type() != "application/json":
            raise ApiError(
                HTTPStatus.UNSUPPORTED_MEDIA_TYPE,
                "Send an application/json body.",
                code="unsupported_media_type",
            )
        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            raise ApiError(HTTPStatus.BAD_REQUEST, "Invalid Content-Length.", code="bad_request") from None
        if not 1 <= length <= MAX_REQUEST_BYTES:
            if MAX_REQUEST_BYTES < length <= MAX_DISCARD_BYTES:
                # Read a bounded rejected body before closing so Windows can
                # deliver the response without resetting the connection.
                self.rfile.read(length)
            raise ApiError(
                HTTPStatus.BAD_REQUEST,
                "Invalid request size.",
                code="invalid_request_size",
            )
        try:
            def _reject_non_finite(_val: str) -> Any:
                raise ValueError("Non-finite JSON constant rejected.")

            body = json.loads(
                self.rfile.read(length).decode("utf-8"),
                parse_constant=_reject_non_finite,
            )
        except (UnicodeError, ValueError, RecursionError):
            raise ApiError(HTTPStatus.BAD_REQUEST, "Invalid JSON.", code="invalid_json") from None
        if not isinstance(body, dict):
            raise ApiError(HTTPStatus.BAD_REQUEST, "Send a JSON object.", code="invalid_json")
        return body

    def _write_json(self, status: int, result: dict[str, Any]) -> None:
        payload = json.dumps(result, ensure_ascii=True, allow_nan=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(payload)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(payload)

    def _dispatch(self, method: str) -> tuple[int, dict[str, Any]]:
        parsed = urlsplit(self.path)
        path = parsed.path
        query = parse_qs(parsed.query, keep_blank_values=False)

        injector: FaultInjector | None = getattr(self.server, "fault_injector", None)
        if injector is not None:
            injector.before_dispatch(method, path)

        if method == "GET" and path in ("/health", "/api/health"):
            return HTTPStatus.OK, {"ok": True}
        if method == "GET" and path == "/api/catalog":
            return HTTPStatus.OK, catalog_summary()

        parts = path.split("/")
        if parts[:3] != ["", "api", "lobbies"]:
            raise ApiError(HTTPStatus.NOT_FOUND, "Route not found.", code="route_not_found")
        store: LobbyStore = self.server.store
        store.expire_idle()

        if len(parts) == 3:
            if method == "GET":
                return HTTPStatus.OK, store.browse(query)
            return HTTPStatus.CREATED, store.create(self._read_json())

        if len(parts) == 4 and method == "GET":
            return HTTPStatus.OK, store.get(parts[3], query)

        if len(parts) == 5:
            lobby_id, action = parts[3:]
            if method == "GET":
                token = query.get("token", [None])[0]
                if action == "snapshot":
                    return HTTPStatus.OK, store.update(lobby_id, "snapshot", {"token": token})
                if action == "sync":
                    since_raw = query.get("since_rev", ["0"])[0]
                    try:
                        since_rev = int(since_raw)
                    except ValueError:
                        raise ApiError(HTTPStatus.BAD_REQUEST, "since_rev must be an integer.", code="bad_request") from None
                    sync_body: dict[str, Any] = {"token": token, "since_rev": since_rev}
                    if "state_hash" in query:
                        sync_body["state_hash"] = query["state_hash"][0]
                    return HTTPStatus.OK, store.update(lobby_id, "sync", sync_body)
                if action == "diagnostics":
                    since_raw = query.get("since_seq", ["0"])[0]
                    limit_raw = query.get("limit", ["100"])[0]
                    try:
                        since_seq = int(since_raw)
                        limit = int(limit_raw)
                    except ValueError:
                        raise ApiError(HTTPStatus.BAD_REQUEST, "since_seq and limit must be integers.", code="bad_request") from None
                    return HTTPStatus.OK, store.update(
                        lobby_id,
                        "diagnostics",
                        {"token": token, "since_seq": since_seq, "limit": limit},
                    )
                raise ApiError(HTTPStatus.NOT_FOUND, "Route not found.", code="route_not_found")

            if method == "POST":
                body = self._read_json()
                if action == "join":
                    peer_addr = self.client_address[0] if self.client_address else "local"
                    return HTTPStatus.OK, store.join(lobby_id, body, peer_addr=peer_addr)
                return HTTPStatus.OK, store.update(lobby_id, action, body)

        raise ApiError(HTTPStatus.NOT_FOUND, "Route not found.", code="route_not_found")

    def _handle(self, method: str) -> None:
        try:
            status, result = self._dispatch(method)
            self._write_json(status, result)
        except ApiError as error:
            payload: dict[str, Any] = {
                "error": str(error),
                "code": error.code,
                "details": error.details,
            }
            if error.snapshot is not None:
                payload["snapshot"] = error.snapshot
            try:
                self._write_json(error.status, payload)
            except (ConnectionError, TimeoutError):
                return
        except (ConnectionError, TimeoutError):
            return
        except Exception as exc:
            log_event(
                "CRASH",
                "server.http",
                f"Unhandled exception in HTTP {method} {self.path}: {type(exc).__name__}: {exc}",
                method=method,
                path=urlsplit(self.path).path,
                traceback=traceback.format_exc(),
            )
            try:
                self._write_json(
                    HTTPStatus.INTERNAL_SERVER_ERROR,
                    {
                        "error": "Internal server error.",
                        "code": "internal_server_error",
                        "details": {},
                    },
                )
            except (ConnectionError, TimeoutError):
                return

    def do_GET(self) -> None:
        self._handle("GET")

    def do_POST(self) -> None:
        self._handle("POST")


def create_server(
    host: str = DEFAULT_HOST,
    port: int = DEFAULT_PORT,
    *,
    clock: Callable[[], float] = monotonic,
    idle_timeout: float = RECONNECT_GRACE_SECONDS,
    fault_injector: FaultInjector | None = None,
) -> LobbyHttpServer:
    return LobbyHttpServer(
        (host, port),
        clock=clock,
        idle_timeout=idle_timeout,
        fault_injector=fault_injector,
    )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host", default=DEFAULT_HOST)
    parser.add_argument("--port", type=int, default=DEFAULT_PORT)
    args = parser.parse_args()
    log_path = configure_sync_logging(standalone=True)
    install_exception_hooks(component="server")
    if log_path is not None:
        print(f"Logging to {log_path}", flush=True)
    log_event("INFO", "server", f"Starting lobby server on http://{args.host}:{args.port}", host=args.host, port=args.port)
    with create_server(args.host, args.port) as server:
        host, port = server.server_address
        print(f"Lobby server listening at http://{host}:{port}", flush=True)
        log_event("INFO", "server", f"Lobby server listening at http://{host}:{port}", host=host, port=port)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            log_event("INFO", "server", "Lobby server stopped by KeyboardInterrupt")
        except Exception as exc:
            log_event(
                "CRASH",
                "server",
                f"Lobby server crashed: {type(exc).__name__}: {exc}",
                traceback=traceback.format_exc(),
            )
            raise


if __name__ == "__main__":
    main()
