"""Kaffeins Patches standalone N-player lobby and host-authoritative sync client.

Separates pure-Python headless client logic (ClientController, HTTP transport,
revision/state_hash guards, request coalescing, backoff/retry, and scrubbed
client traces) from the thin Tkinter desktop interface (LobbyClient).
"""

from __future__ import annotations

import argparse
from collections import deque
from dataclasses import dataclass, field
import http.client
import json
import queue
import threading
import time
import tkinter as tk
from tkinter import ttk
from typing import Any, Callable
from urllib.parse import urlencode, urlsplit

from campaign_data import (
    ABILITY_SPECS,
    BOUNDARIES,
    BOUNDARY_LIST,
    DEFAULT_NEIGHBOR_MODIFIERS,
    DEFAULT_REGION,
    FINALE_1_REQUIRED_HITS,
    FINALE_2_REQUIRED_DEFENSE_PHASES,
    ITEM_SPECS,
    MOD_VERSION,
    NEIGHBOR_MODIFIER_BOUNDS,
    NEIGHBOR_SPEED_PRESETS,
    PROTOCOL_VERSION,
    SUPERMARKET_ITEM_IDS,
    SUPERMARKET_REQUIRED_ITEMS,
    SUPPORTED_REGIONS,
    TARGET_STEAM_BUILD_ID,
    VALID_ACTS,
    WORLD_OBJECT_LIST,
    catalog_summary,
)

FINALE_DEVICE_IDS: tuple[str, ...] = tuple(
    spec.object_id for spec in WORLD_OBJECT_LIST if spec.kind == "finale_device"
)


DEFAULT_ADDRESS = "127.0.0.1:8765"
DEFAULT_TIMEOUT = 4.0
MAX_RESPONSE_BYTES = 1024 * 1024
MAX_TRACE_EVENTS = 400
POLL_INTERVAL_SECONDS = 1.5
BACKOFF_BASE_SECONDS = 1.5
BACKOFF_MAX_SECONDS = 15.0

_ACCESS_LABELS = {
    "open": "Open",
    "password": "Password",
    "friends_only": "Friends only",
    "friends": "Friends only",
}
_ACCESS_TO_WIRE = {
    "Open": "open",
    "Password only": "password",
    "Friends only": "friends_only",
    "Steam friends only": "friends_only",
    "open": "open",
    "password": "password",
    "friends_only": "friends_only",
    "friends": "friends_only",
}
_SENSITIVE_TRACE_SUBSTRINGS = (
    "password",
    "passwd",
    "token",
    "secret",
    "cookie",
    "credential",
    "auth_header",
    "authorization",
    "bearer",
    "salt",
    "password_hash",
)


class LobbyRequestError(ValueError):
    """Structured HTTP/API error returned by the lobby service."""

    def __init__(
        self,
        status: int,
        message: str,
        *,
        code: str | None = None,
        details: dict[str, Any] | None = None,
        snapshot: dict[str, Any] | None = None,
    ):
        super().__init__(message)
        self.status = status
        self.code = code or f"http_{status}"
        self.details = details if isinstance(details, dict) else {}
        self.snapshot = snapshot if isinstance(snapshot, dict) else None


class RequestCancelledError(Exception):
    """Raised when an in-flight request is cancelled by the client."""


def format_access_label(visibility: str | None) -> str:
    if not isinstance(visibility, str):
        return "Open"
    return _ACCESS_LABELS.get(visibility.strip().lower(), visibility.title())


def parse_address(address: str) -> tuple[str, int]:
    """Validate and parse a server host:port address string."""
    if not isinstance(address, str):
        raise ValueError("Enter a server address such as 127.0.0.1:8765.")
    raw = address.strip()
    if not raw or any(ch.isspace() for ch in raw):
        raise ValueError("Enter a server address such as 127.0.0.1:8765.")
    if "://" in raw:
        parsed = urlsplit(raw)
        if parsed.scheme != "http":
            raise ValueError("Only http:// lobby addresses are supported.")
    else:
        parsed = urlsplit("http://" + raw)
    if (
        not parsed.hostname
        or parsed.path not in ("", "/")
        or parsed.username
        or parsed.password
        or parsed.query
        or parsed.fragment
    ):
        raise ValueError("Enter a server address such as 127.0.0.1:8765.")
    try:
        port = parsed.port if parsed.port is not None else 8765
    except ValueError:
        raise ValueError("Server port must be a number between 1 and 65535.") from None
    if not 1 <= port <= 65535:
        raise ValueError("Server port must be a number between 1 and 65535.")
    return parsed.hostname, port


def request(
    address: str,
    route: str,
    payload: dict[str, Any] | None = None,
    *,
    timeout: float = DEFAULT_TIMEOUT,
    query: dict[str, Any] | None = None,
    cancel_event: threading.Event | None = None,
) -> dict[str, Any]:
    """Issue a bounded JSON HTTP request against the lobby service."""
    if cancel_event is not None and cancel_event.is_set():
        raise RequestCancelledError("Request cancelled.")
    host, port = parse_address(address)
    path = "/api/" + route.lstrip("/")
    if query:
        filtered = {k: v for k, v in query.items() if v is not None and v != ""}
        if filtered:
            path = f"{path}?{urlencode(filtered)}"

    connection = http.client.HTTPConnection(host, port, timeout=timeout)
    try:
        method = "POST" if payload is not None else "GET"
        headers = {"Connection": "close", "Accept": "application/json"}
        body = None
        if payload is not None:
            body = json.dumps(payload, ensure_ascii=True).encode("utf-8")
            headers["Content-Type"] = "application/json"
        if cancel_event is not None and cancel_event.is_set():
            raise RequestCancelledError("Request cancelled.")
        connection.request(method, path, body, headers)
        response = connection.getresponse()
        raw_body = response.read(MAX_RESPONSE_BYTES + 1)
        if len(raw_body) > MAX_RESPONSE_BYTES:
            raise ValueError("The lobby response is too large.")
        if cancel_event is not None and cancel_event.is_set():
            raise RequestCancelledError("Request cancelled.")
        try:
            data = json.loads(raw_body)
        except (UnicodeError, ValueError, RecursionError):
            raise ValueError("This address did not return a lobby service response.") from None
        if not isinstance(data, dict):
            raise ValueError("This address did not return a lobby service response.")
        if response.status >= 400:
            raise LobbyRequestError(
                response.status,
                str(data.get("error", "The server rejected the request.")),
                code=str(data.get("code")) if data.get("code") is not None else None,
                details=data.get("details") if isinstance(data.get("details"), dict) else None,
                snapshot=data.get("snapshot") if isinstance(data.get("snapshot"), dict) else None,
            )
        return data
    finally:
        connection.close()


def _is_strict_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def scrub_trace_value(value: Any, *, _depth: int = 0) -> Any:
    """Recursively remove sensitive credential fields and non-finite floats from traces."""
    if _depth > 6:
        return "[truncated]"
    if isinstance(value, float):
        import math

        return value if math.isfinite(value) else None
    if isinstance(value, dict):
        cleaned: dict[str, Any] = {}
        for key, item in value.items():
            key_text = str(key)
            lowered = key_text.lower()
            if any(part in lowered for part in _SENSITIVE_TRACE_SUBSTRINGS) and lowered not in (
                "state_hash",
                "expected_hash",
                "actual_hash",
                "hashes",
                "state_hash_after",
            ):
                continue
            cleaned[key_text] = scrub_trace_value(item, _depth=_depth + 1)
        return cleaned
    if isinstance(value, (list, tuple)):
        return [scrub_trace_value(item, _depth=_depth + 1) for item in value[:64]]
    if isinstance(value, (str, int, bool)) or value is None:
        if isinstance(value, str):
            text = value[:240]
            try:
                from diagnostics_export import scrub_text

                scrubbed = scrub_text(text)
                return scrubbed[0] if isinstance(scrubbed, tuple) else str(scrubbed)
            except ImportError:
                return text
        return value
    return str(value)[:240]


def describe_error(error: Exception) -> tuple[str, str, bool]:
    """Map API/network errors to (code, user_message, retryable)."""
    if isinstance(error, RequestCancelledError):
        return "cancelled", "Request cancelled.", False
    if isinstance(error, LobbyRequestError):
        code = error.code
        details = error.details
        msg = str(error)
        if code == "wrong_password":
            return code, "Incorrect lobby password. Check the password and try again.", True
        if code == "password_required":
            return code, "This lobby requires a password to join.", True
        if code == "rate_limited":
            return code, "Too many failed password attempts. Wait a moment and retry.", True
        if code == "friends_only_denied":
            return code, "This lobby is Friends Only. Ask the host to add your Steam ID.", False
        if code == "lobby_full":
            return code, "The lobby is full. Refresh the browser or try another room.", True
        if code == "duplicate_player_name":
            return code, "That player name is already used in this lobby. Choose another name.", False
        if code == "protocol_mismatch":
            hp = details.get("host_protocol", "?")
            cp = details.get("client_protocol", PROTOCOL_VERSION)
            return code, f"Protocol mismatch (host {hp}, client {cp}). Update to matching versions.", False
        if code == "build_mismatch":
            hb = details.get("host_build", "?")
            cb = details.get("client_build", TARGET_STEAM_BUILD_ID)
            return code, f"Game build mismatch (host {hb}, client {cb}). Match builds to join.", False
        if code in ("invalid_membership", "membership_expired"):
            return code, "The session ended or your place in it expired. Find a lobby to rejoin.", False
        if code == "host_closed":
            return code, "The host closed the session.", False
        if code == "host_only":
            return code, "Only the host can perform that action.", False
        if code == "conflict_item_taken":
            return code, f"Item conflict: {msg} View synced to authoritative server state.", False
        if code in ("conflict_item_unavailable", "stale_item_revision"):
            return code, f"Item state changed: {msg} View refreshed from server.", False
        if code == "force_death_unavailable":
            return code, f"Force Death deferred/unavailable: {msg}", False
        if code == "force_death_already_caught":
            return code, "Already caught or respawning. Wait for recovery to finish.", False
        if code == "force_death_duplicate":
            return code, "Duplicate Force Death request ignored safely.", False
        if code in ("stale_transition_id", "invalid_epoch", "transition_already_completed"):
            return code, f"Ignored stale cutscene update ({code}): {msg}", False
        if code == "wrong_world_act":
            return code, f"Action rejected for wrong act/world: {msg}", False
        if code == "invalid_modifier_bounds":
            return code, f"Neighbor modifier out of safe bounds: {msg}", False
        return code, msg, error.status >= 500
    if isinstance(error, TimeoutError):
        return (
            "timeout",
            "Connection timed out. The server may be unreachable, slow, or blocked by a firewall. Retry or cancel.",
            True,
        )
    if isinstance(error, ConnectionRefusedError):
        return (
            "connection_refused",
            "Connection refused. Verify the lobby server is running and not blocked by a firewall.",
            True,
        )
    if isinstance(error, ConnectionResetError):
        return (
            "connection_reset",
            "Connection was reset by the server or network.",
            True,
        )
    if isinstance(error, (OSError, http.client.HTTPException)):
        return (
            "network_error",
            f"Could not reach the lobby service ({error}). Check address and firewall settings.",
            True,
        )
    return "invalid_input", str(error), False


def format_ability_summary(abilities: Any) -> str:
    if not abilities:
        return "-"
    if isinstance(abilities, dict):
        names = [k for k, v in abilities.items() if v]
    else:
        names = [str(item) for item in abilities]
    if not names:
        return "-"
    short = {
        "crouch_concealment": "Crouch",
        "shove": "Shove",
        "double_jump": "2xJump",
    }
    return ", ".join(short.get(n, n) for n in sorted(names))


def format_lock_summary(member: dict[str, Any]) -> str:
    flags = []
    if member.get("input_locked"):
        flags.append("InputLock")
    cam = member.get("camera_mode")
    if cam and cam not in ("gameplay", "normal", "default"):
        flags.append(f"Cam:{cam}")
    aud = member.get("audio_state")
    if aud and aud not in ("normal", "gameplay", "default"):
        flags.append(f"Audio:{aud}")
    return ", ".join(flags) if flags else "Normal"


def default_catalog() -> dict[str, Any]:
    """Fallback catalog derived directly from campaign_data (matches /api/catalog)."""
    return catalog_summary()


def _short_hash(payload: Any, length: int = 16) -> str:
    import hashlib

    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()[:length]


def _try_default_hash_verifier(snapshot: dict[str, Any]) -> tuple[bool, str | None]:
    """Independently verify sync_engine v2 SHA-256 subsystem & composite state_hash."""
    expected = snapshot.get("state_hash")
    if not expected:
        return True, None
    required_keys = (
        "items", "world_objects", "routes", "cart", "cutscene", "players",
        "modifiers", "neighbors", "finale", "team_abilities", "act",
        "current_boundary", "completed_boundaries", "checkpoint", "objective",
        "phase", "started", "epoch",
    )
    if not all(key in snapshot for key in required_keys):
        return True, None
    try:
        items_hash = _short_hash({k: snapshot["items"][k] for k in sorted(snapshot["items"])})
        world_hash = _short_hash({
            "world_objects": {k: snapshot["world_objects"][k] for k in sorted(snapshot["world_objects"])},
            "completed_routes": sorted(snapshot["routes"].get("completed_routes") or ()),
            "a2_exit_committed": bool(snapshot["routes"].get("a2_exit_committed", False)),
        })
        cart_hash = _short_hash(snapshot["cart"])
        cutscene = snapshot["cutscene"]
        active = cutscene.get("active")
        active_view = None
        if isinstance(active, dict):
            active_view = {
                "transition_id": active.get("transition_id"),
                "epoch": active.get("epoch"),
                "boundary_id": active.get("boundary_id"),
                "triggered_by": active.get("triggered_by"),
                "status": active.get("status"),
                "participants": dict(sorted((active.get("participants") or {}).items())),
                "skip_votes": sorted(active.get("skip_votes") or ()),
                "late_join_queued": list(active.get("late_join_queued") or ()),
                "fallback_reason": active.get("fallback_reason"),
                "story_neighbor_only": active.get("story_neighbor_only"),
            }
        last = cutscene.get("last_completed")
        last_view = None
        if isinstance(last, dict):
            last_view = {
                "transition_id": last.get("transition_id"),
                "boundary_id": last.get("boundary_id"),
                "status": last.get("status"),
                "fallback_reason": last.get("fallback_reason"),
            }
        cutscene_hash = _short_hash({"active": active_view, "last_completed": last_view})
        players_hash = _short_hash({k: snapshot["players"][k] for k in sorted(snapshot["players"])})
        neighbors = snapshot["neighbors"]
        composite = _short_hash({
            "act": snapshot["act"],
            "current_boundary": snapshot["current_boundary"],
            "completed_boundaries": snapshot["completed_boundaries"],
            "checkpoint": snapshot["checkpoint"],
            "objective": snapshot["objective"],
            "phase": snapshot["phase"],
            "started": snapshot["started"],
            "epoch": snapshot["epoch"],
            "items_hash": items_hash,
            "world_hash": world_hash,
            "cart_hash": cart_hash,
            "cutscene_hash": cutscene_hash,
            "gather": snapshot.get("gather"),
            "players_hash": players_hash,
            "modifiers": snapshot["modifiers"],
            "neighbors": {
                "story_neighbor_only": neighbors.get("story_neighbor_only"),
                "second_neighbor_suspended": neighbors.get("second_neighbor_suspended"),
                "actors": neighbors.get("actors"),
            },
            "finale": snapshot["finale"],
            "team_abilities": sorted(snapshot["team_abilities"] or ()),
        })
        if composite != expected:
            return False, f"state_hash mismatch (local={composite[:10]}, server={str(expected)[:10]})"
        hashes = snapshot.get("hashes")
        if isinstance(hashes, dict):
            for key, local_val in (
                ("items", items_hash), ("world", world_hash), ("cart", cart_hash),
                ("cutscene", cutscene_hash), ("players", players_hash),
            ):
                if hashes.get(key) and hashes.get(key) != local_val:
                    return False, f"{key} hash mismatch (local={local_val[:10]}, server={str(hashes[key])[:10]})"
        return True, None
    except Exception as exc:
        return False, f"snapshot verification error: {type(exc).__name__}"


@dataclass
class InflightRequest:
    slot: str
    generation: int
    route: str
    action_key: str
    cancel_event: threading.Event
    started_at: float
    automatic: bool = False
    submitted_address: str = ""
    session_gen: int = 0
    retry_meta: dict[str, Any] = field(default_factory=dict)


@dataclass
class CompletedEvent:
    req: InflightRequest
    data: dict[str, Any] | None
    error: Exception | None


class ClientController:
    """Headless state & protocol controller for Kaffeins Patches desktop client.

    Thread safety: worker threads only call transport() and enqueue CompletedEvent
    into queue.SimpleQueue. All state mutations happen in drain_events() and public
    controller methods called on the main thread (Tk thread or test thread).
    """

    def __init__(
        self,
        address: str = DEFAULT_ADDRESS,
        player_name: str = "Player",
        *,
        steam_id: str = "",
        transport: Callable[..., dict[str, Any]] | None = None,
        clock: Callable[[], float] = time.monotonic,
        hash_verifier: Callable[[dict[str, Any]], tuple[bool, str | None]] | None = None,
        async_mode: bool = True,
        on_change: Callable[[], None] | None = None,
    ):
        self.address = address
        self.player_name = player_name
        self.steam_id = steam_id
        self.protocol_version = PROTOCOL_VERSION
        self.steam_build_id = TARGET_STEAM_BUILD_ID
        self.mod_version = MOD_VERSION
        self._transport = transport
        self._clock = clock
        self._hash_verifier = hash_verifier if hash_verifier is not None else _try_default_hash_verifier
        self._async_mode = async_mode
        self._on_change = on_change

        self.enabled = True
        self.catalog: dict[str, Any] = default_catalog()
        self.available: dict[str, dict[str, Any]] = {}
        self.browse_filters: dict[str, Any] = {
            "region": "all",
            "q": "",
            "access": "all",
            "act": "all",
            "compatible_only": False,
        }

        # Generation counters reject late responses from previous addresses/sessions.
        self.browse_generation = 0
        self.session_generation = 0
        self._seq_counter = 0

        # Active session identity.
        self.token: str | None = None
        self.session_id: str | None = None
        self.current_id: str | None = None
        self.current_address: str | None = None
        self.current_player: str | None = None
        self.player_id: str | None = None
        self.member_gen: int | None = None
        self.is_host = False
        self.queued_for_transition = False
        self.current_lobby: dict[str, Any] | None = None
        self.snapshot: dict[str, Any] | None = None
        self.local_items: dict[str, dict[str, Any]] = {}

        # Authoritative sync state.
        self.state_rev = -1
        self.state_hash: str | None = None
        self.epoch = 0
        self.sync_status = "idle"  # idle | synced | resyncing | mismatch | offline
        self.pending_full_resync = False
        self.stale_dropped_count = 0
        self.mismatch_count = 0
        self.resync_count = 0
        self.last_mismatch_reason: str | None = None
        self.last_conflict_message: str | None = None
        self.delta_events: deque[dict[str, Any]] = deque(maxlen=120)
        self.server_trace_events: list[dict[str, Any]] = []
        self.client_trace_events: deque[dict[str, Any]] = deque(maxlen=MAX_TRACE_EVENTS)

        # Idempotency & coalescing.
        self._next_force_death_id = 1
        self._pending_force_death_id: int | None = None
        self.last_force_death_outcome: dict[str, Any] | None = None
        self._action_request_ids: dict[str, str] = {}
        self._action_seq = 0
        self._last_action_retry: tuple[str, dict[str, Any], str] | None = None

        # Multi-slot inflight tracker (replaces single global busy lock).
        self.inflight: dict[str, InflightRequest] = {}
        self._completions: queue.SimpleQueue[CompletedEvent] = queue.SimpleQueue()

        # Reconnect / retry / error state.
        self.status_message = "Connecting to lobby service..."
        self.last_error: dict[str, Any] | None = None
        self.reconnect_attempts = 0
        self.reconnect_paused = False
        self.next_poll_at = 0.0
        self.last_checkout_message = ""
        self.closing = False

    @property
    def busy(self) -> bool:
        return bool(self.inflight)

    @property
    def joined(self) -> bool:
        return self.token is not None and self.current_id is not None

    def is_slot_busy(self, slot: str) -> bool:
        return slot in self.inflight

    def is_action_pending(self, action_key: str) -> bool:
        return any(req.action_key == action_key for req in self.inflight.values())

    def _emit_change(self) -> None:
        if self._on_change is not None:
            self._on_change()

    def _record_trace(self, kind: str, **fields: Any) -> None:
        self._seq_counter += 1
        entry = {
            "event_id": f"client-{self._seq_counter}",
            "seq": self._seq_counter,
            "source": "client",
            "kind": kind,
            "session_id": self.session_id,
            "lobby_id": self.current_id,
            "player_id": self.player_id,
            "state_rev": self.state_rev if self.state_rev >= 0 else None,
            "state_hash": self.state_hash,
            "epoch": self.epoch,
            "timestamp": round(self._clock(), 3),
        }
        entry.update(fields)
        self.client_trace_events.append(scrub_trace_value(entry))

    def get_exportable_traces(self) -> list[dict[str, Any]]:
        """Return scrubbed client + cached server trace events for diagnostics_export."""
        combined: list[dict[str, Any]] = []
        for event in self.client_trace_events:
            combined.append(scrub_trace_value(event))
        for event in self.server_trace_events:
            combined.append(scrub_trace_value(event))
        return combined

    def set_address(self, new_address: str) -> None:
        """Update server address, invalidating prior browse results and in-flight browse requests."""
        if new_address == self.address:
            return
        self.address = new_address
        self.browse_generation += 1
        self.cancel_slot("browse")
        self.cancel_slot("catalog")
        self.available.clear()
        self.last_error = None
        self.status_message = "Refresh to find lobbies at this address."
        self._record_trace("address_changed")
        self._emit_change()

    def set_filters(
        self,
        *,
        region: str | None = None,
        q: str | None = None,
        access: str | None = None,
        act: str | None = None,
        compatible_only: bool | None = None,
    ) -> None:
        if region is not None:
            self.browse_filters["region"] = region
        if q is not None:
            self.browse_filters["q"] = q
        if access is not None:
            self.browse_filters["access"] = access
        if act is not None:
            self.browse_filters["act"] = act
        if compatible_only is not None:
            self.browse_filters["compatible_only"] = bool(compatible_only)

    def _call_transport(
        self,
        address: str,
        route: str,
        payload: dict[str, Any] | None,
        *,
        query: dict[str, Any] | None = None,
        cancel_event: threading.Event | None = None,
    ) -> dict[str, Any]:
        fn = self._transport if self._transport is not None else request
        if fn is request:
            return fn(address, route, payload, query=query, cancel_event=cancel_event)
        if query is not None:
            try:
                return fn(address, route, payload, query=query, cancel_event=cancel_event)
            except TypeError:
                filtered = {k: v for k, v in query.items() if v is not None and v != ""}
                if filtered:
                    route = f"{route}?{urlencode(filtered)}"
                return fn(address, route, payload)
        return fn(address, route, payload)

    def _submit(
        self,
        *,
        slot: str,
        action_key: str,
        route: str,
        payload: dict[str, Any] | None = None,
        query: dict[str, Any] | None = None,
        automatic: bool = False,
        coalesce: bool = True,
        address_override: str | None = None,
        retry_meta: dict[str, Any] | None = None,
        on_success: Callable[[dict[str, Any], InflightRequest], None] | None = None,
        on_error: Callable[[Exception, InflightRequest], None] | None = None,
    ) -> bool:
        if not self.enabled and not route.endswith("/leave"):
            return False
        if coalesce and (slot in self.inflight or self.is_action_pending(action_key)):
            return False

        cancel_event = threading.Event()
        if slot == "browse":
            gen = self.browse_generation
        else:
            gen = self.session_generation
        submitted_addr = (address_override if address_override is not None else (self.current_address or self.address)).strip()
        req = InflightRequest(
            slot=slot,
            generation=gen,
            route=route,
            action_key=action_key,
            cancel_event=cancel_event,
            started_at=self._clock(),
            automatic=automatic,
            submitted_address=submitted_addr,
            session_gen=self.session_generation,
            retry_meta=retry_meta or {},
        )
        # Store callbacks outside CompletedEvent so CompletedEvent stays pure data.
        self.inflight[slot] = req
        if on_success is not None or on_error is not None:
            req.retry_meta["_on_success"] = on_success
            req.retry_meta["_on_error"] = on_error

        def run():
            try:
                result = self._call_transport(
                    submitted_addr,
                    route,
                    payload,
                    query=query,
                    cancel_event=cancel_event,
                )
                self._completions.put(CompletedEvent(req, result, None))
            except Exception as error:  # noqa: BLE001 - capture transport errors cleanly for main thread
                if not isinstance(
                    error,
                    (OSError, ValueError, http.client.HTTPException, RequestCancelledError),
                ):
                    self._completions.put(CompletedEvent(req, None, ValueError(str(error))))
                else:
                    self._completions.put(CompletedEvent(req, None, error))

        if self._async_mode:
            threading.Thread(target=run, daemon=True).start()
        else:
            run()
            self.drain_events()
        self._emit_change()
        return True

    def cancel_slot(self, slot: str) -> bool:
        req = self.inflight.pop(slot, None)
        if req is None:
            return False
        req.cancel_event.set()
        self._record_trace("cancel_action", action_key=req.action_key, slot=slot)
        return True

    def cancel_all(self, *, pause_reconnect: bool = True) -> None:
        slots = list(self.inflight.keys())
        for slot in slots:
            self.cancel_slot(slot)
        if pause_reconnect and self.joined:
            self.reconnect_paused = True
        self.last_error = None
        self.status_message = "Pending request cancelled."
        self._emit_change()

    def clear_session(self, status_message: str = "Choose a lobby or create one.") -> None:
        """Reset all session-scoped state and bump session_generation to drop stale replies."""
        self.session_generation += 1
        for slot in list(self.inflight.keys()):
            if slot not in ("browse", "catalog"):
                self.cancel_slot(slot)
        self.token = None
        self.session_id = None
        self.current_id = None
        self.current_address = None
        self.current_player = None
        self.player_id = None
        self.member_gen = None
        self.is_host = False
        self.queued_for_transition = False
        self.current_lobby = None
        self.snapshot = None
        self.local_items = {}
        self.state_rev = -1
        self.state_hash = None
        self.epoch = 0
        self.sync_status = "idle"
        self.pending_full_resync = False
        self.last_mismatch_reason = None
        self.last_conflict_message = None
        self.delta_events.clear()
        self.server_trace_events = []
        self._next_force_death_id = 1
        self._pending_force_death_id = None
        self.last_force_death_outcome = None
        self._action_request_ids.clear()
        self.reconnect_attempts = 0
        self.reconnect_paused = False
        self.next_poll_at = 0.0
        self.last_checkout_message = ""
        self.status_message = status_message
        self._emit_change()

    def self_member(self) -> dict[str, Any] | None:
        """Find local player record safely by stable player_id (never crashes on name change)."""
        if self.snapshot and isinstance(self.snapshot.get("players"), dict) and self.player_id:
            entry = self.snapshot["players"].get(self.player_id)
            if isinstance(entry, dict):
                return entry
        lobby = self.current_lobby
        if not isinstance(lobby, dict):
            return None
        members = lobby.get("members")
        if not isinstance(members, list):
            return None
        if self.player_id:
            for member in members:
                if isinstance(member, dict) and member.get("player_id") == self.player_id:
                    return member
        if self.current_player:
            target = self.current_player.casefold()
            for member in members:
                if isinstance(member, dict) and str(member.get("name", "")).casefold() == target:
                    return member
        return None

    def get_roster(self) -> list[dict[str, Any]]:
        """Return ordered N-player roster preferring snapshot.players over lobby.members."""
        if self.snapshot and isinstance(self.snapshot.get("players"), dict):
            players = list(self.snapshot["players"].values())
            players.sort(key=lambda p: (not bool(p.get("is_host", p.get("host"))), str(p.get("name", "")).casefold()))
            return players
        if self.current_lobby and isinstance(self.current_lobby.get("members"), list):
            members = list(self.current_lobby["members"])
            members.sort(key=lambda p: (not bool(p.get("is_host", p.get("host"))), str(p.get("name", "")).casefold()))
            return members
        return []

    def can_start(self) -> bool:
        if not self.joined or not self.current_lobby:
            return False
        me = self.self_member()
        is_host = bool(me.get("is_host", me.get("host"))) if me else self.is_host
        if not is_host or self.current_lobby.get("started"):
            return False
        members = self.get_roster()
        if len(members) < 2:
            return False
        return all(bool(m.get("ready")) for m in members if not bool(m.get("is_host", m.get("host"))))

    def apply_snapshot(
        self,
        incoming: Any,
        *,
        lobby: dict[str, Any] | None = None,
        source: str = "snapshot",
    ) -> bool:
        """Apply an authoritative snapshot if and only if state_rev is monotonic."""
        if not isinstance(incoming, dict):
            if lobby is not None:
                self.current_lobby = lobby
            return False
        incoming_session = incoming.get("session_id")
        if self.session_id and incoming_session and incoming_session != self.session_id:
            self.stale_dropped_count += 1
            self._record_trace(
                "stale_snapshot_dropped",
                outcome="wrong_session",
                source_layer=source,
            )
            return False

        raw_rev = incoming.get("state_rev")
        incoming_rev = int(raw_rev) if isinstance(raw_rev, int) and not isinstance(raw_rev, bool) else -1
        if self.state_rev >= 0 and incoming_rev >= 0 and incoming_rev < self.state_rev:
            self.stale_dropped_count += 1
            self._record_trace(
                "stale_snapshot_dropped",
                outcome="rev_regression",
                client_rev=self.state_rev,
                server_rev=incoming_rev,
                source_layer=source,
            )
            return False

        # Verify state_hash integrity if verifier is active.
        hash_ok, hash_reason = self._hash_verifier(incoming)
        if not hash_ok:
            self.mismatch_count += 1
            self.last_mismatch_reason = hash_reason or "state_hash mismatch"
            self.sync_status = "mismatch"
            self.pending_full_resync = True
            self._record_trace(
                "hash_mismatch_resync",
                outcome="mismatch",
                reason=self.last_mismatch_reason,
                server_rev=incoming_rev,
                actual_hash=incoming.get("state_hash"),
                source_layer=source,
            )
            return False

        # Check server snapshot hashes dict consistency (structural sanity).
        self.snapshot = incoming
        self.state_rev = incoming_rev
        self.state_hash = incoming.get("state_hash")
        raw_epoch = incoming.get("epoch")
        if isinstance(raw_epoch, int) and not isinstance(raw_epoch, bool):
            self.epoch = raw_epoch
        if incoming_session:
            self.session_id = incoming_session

        # Canonical shared items view comes EXCLUSIVELY from authoritative snapshot.
        raw_items = incoming.get("items")
        if isinstance(raw_items, dict):
            self.local_items = {str(k): dict(v) for k, v in raw_items.items() if isinstance(v, dict)}
        else:
            self.local_items = {}

        if lobby is not None:
            self.current_lobby = lobby
        me = self.self_member()
        if me is not None:
            self.player_id = me.get("player_id", self.player_id)
            if _is_strict_int(me.get("member_gen")):
                new_gen = me["member_gen"]
                if self.member_gen is not None and new_gen != self.member_gen:
                    self._next_force_death_id = 1
                    self._pending_force_death_id = None
                    self._action_request_ids.clear()
                self.member_gen = new_gen
            self.is_host = bool(me.get("is_host", me.get("host", self.is_host)))
            self.queued_for_transition = bool(me.get("queued_for_transition", False))

        rec = incoming.get("recovery")
        if isinstance(rec, dict) and self.player_id and isinstance(rec.get("players"), dict):
            prec = rec["players"].get(self.player_id)
            if isinstance(prec, dict) and _is_strict_int(prec.get("latest_request")):
                latest_req = prec["latest_request"]
                if latest_req >= self._next_force_death_id:
                    self._next_force_death_id = latest_req + 1
                if self._pending_force_death_id is not None and latest_req >= self._pending_force_death_id:
                    self._pending_force_death_id = None

        self.sync_status = "synced"
        self.pending_full_resync = False
        self.last_mismatch_reason = None
        return True

    def apply_sync_response(self, data: dict[str, Any]) -> None:
        """Process /sync response supporting noop, delta (with gap guard), and full modes."""
        mode = data.get("mode")
        lobby = data.get("lobby")
        server_rev = data.get("state_rev")
        server_hash = data.get("state_hash")
        if _is_strict_int(server_rev) and server_rev < self.state_rev:
            # A poll may have been produced before a newer mutation response.
            self.stale_dropped_count += 1
            self._record_trace(
                "stale_snapshot_dropped",
                outcome="rev_regression",
                client_rev=self.state_rev,
                server_rev=server_rev,
                source_layer="sync",
            )
            return
        if mode == "full" and isinstance(data.get("snapshot"), dict):
            self.apply_snapshot(data["snapshot"], lobby=lobby, source="sync_full")
            return
        if mode == "noop":
            if _is_strict_int(server_rev) and (
                server_rev != self.state_rev or (server_hash and server_hash != self.state_hash)
            ):
                self.mismatch_count += 1
                self.last_mismatch_reason = f"noop hash/rev drift (local rev {self.state_rev} vs server {server_rev})"
                self.sync_status = "resyncing"
                self.pending_full_resync = True
                self._record_trace(
                    "hash_mismatch_resync",
                    outcome="noop_drift",
                    client_rev=self.state_rev,
                    server_rev=server_rev,
                    expected_hash=server_hash,
                    actual_hash=self.state_hash,
                )
                self.request_full_snapshot(reason="noop_drift")
                return
            if isinstance(lobby, dict):
                self.current_lobby = lobby
            self.sync_status = "synced"
            return
        if mode == "delta":
            events = data.get("events") if isinstance(data.get("events"), list) else []
            if isinstance(data.get("snapshot"), dict):
                self.apply_snapshot(data["snapshot"], lobby=lobby, source="sync_delta_full")
                return
            # Detect revision gap in delta stream.
            if events and isinstance(events[0], dict):
                first_rev = events[0].get("rev")
                if _is_strict_int(first_rev) and self.state_rev >= 0 and first_rev > self.state_rev + 1:
                    self.mismatch_count += 1
                    self.last_mismatch_reason = f"revision gap (local {self.state_rev}, first delta {first_rev})"
                    self.sync_status = "resyncing"
                    self.pending_full_resync = True
                    self._record_trace(
                        "revision_gap_resync",
                        client_rev=self.state_rev,
                        server_rev=first_rev,
                    )
                for ev in events:
                    if isinstance(ev, dict):
                        self.delta_events.append(scrub_trace_value(ev))
            # Always fetch authoritative full snapshot after deltas so client UI never diverges.
            if (_is_strict_int(server_rev) and server_rev > self.state_rev) or (
                server_hash and server_hash != self.state_hash
            ):
                self.sync_status = "resyncing"
                self.pending_full_resync = True
                self.request_full_snapshot(reason="delta_apply")
                return
            if isinstance(lobby, dict):
                self.current_lobby = lobby
            self.sync_status = "synced"
            return
        # Unknown mode or legacy v1 payload.
        if isinstance(data.get("snapshot"), dict):
            self.apply_snapshot(data["snapshot"], lobby=lobby, source="sync_fallback")
        elif isinstance(lobby, dict):
            self.current_lobby = lobby

    def force_local_item_tamper_for_check(self, item_id: str, fake_state: dict[str, Any]) -> None:
        """Testing hook helper: clients detect divergence against authoritative snapshot on next sync."""
        self.local_items[item_id] = dict(fake_state)

    def verify_local_items_against_snapshot(self) -> bool:
        """Ensure rendered local_items match canonical snapshot['items']; trigger resync on drift."""
        if not self.snapshot or not isinstance(self.snapshot.get("items"), dict):
            return True
        canonical = self.snapshot["items"]
        if self.local_items.keys() != canonical.keys():
            self._flag_local_drift("item set mismatch")
            return False
        for item_id, auth in canonical.items():
            local = self.local_items.get(item_id)
            if not isinstance(local, dict):
                self._flag_local_drift(f"missing local item {item_id}")
                return False
            for key in ("state", "owner_player_id", "owner_gen", "visible", "visible_in_world", "location", "revision", "rev", "checksum"):
                if local.get(key) != auth.get(key):
                    self._flag_local_drift(f"item {item_id} {key} mismatch")
                    return False
        return True

    def _flag_local_drift(self, reason: str) -> None:
        self.mismatch_count += 1
        self.last_mismatch_reason = reason
        self.sync_status = "mismatch"
        self.pending_full_resync = True
        self._record_trace("item_visibility_mismatch", reason=reason)
        if self.joined:
            self.request_full_snapshot(reason=reason)

    def _next_action_request_id(self, action_key: str, *, reuse: bool = True) -> str:
        if reuse and action_key in self._action_request_ids:
            return self._action_request_ids[action_key]
        self._action_seq += 1
        pid = self.player_id or "anon"
        gen = self.member_gen if self.member_gen is not None else 0
        rid = f"{pid}:{gen}:{self._action_seq}"
        self._action_request_ids[action_key] = rid
        return rid

    def _clear_action_request_id(self, action_key: str) -> None:
        self._action_request_ids.pop(action_key, None)

    def _handle_session_enter(self, data: dict[str, Any], req: InflightRequest) -> None:
        lobby = data.get("lobby")
        if not isinstance(lobby, dict) or not data.get("token"):
            self.status_message = "Unexpected response when entering lobby."
            return
        self.session_generation += 1
        for slot in list(self.inflight.keys()):
            if slot not in ("browse", "catalog"):
                self.cancel_slot(slot)
        self.current_id = lobby.get("id")
        self.token = data.get("token")
        # Bind to the exact address that was submitted, NOT self.address (may have changed mid-flight!).
        self.current_address = req.submitted_address
        self.session_id = data.get("session_id") or lobby.get("session_id")
        self.player_id = data.get("player_id")
        self.member_gen = data.get("member_gen")
        self.is_host = bool(data.get("is_host", False))
        self.queued_for_transition = bool(data.get("queued", False))
        self.current_player = req.retry_meta.get("submitted_player") or self.player_name.strip()
        self.current_lobby = lobby
        self.snapshot = None
        self.local_items = {}
        self.delta_events.clear()
        self.server_trace_events = []
        self.state_rev = -1
        self.state_hash = None
        self.epoch = 0
        self.sync_status = "idle"
        self.pending_full_resync = False
        self.last_mismatch_reason = None
        self.last_checkout_message = ""
        self._next_force_death_id = 1
        self._pending_force_death_id = None
        self.last_force_death_outcome = None
        self._action_request_ids.clear()
        self.reconnect_attempts = 0
        self.reconnect_paused = False
        self.last_error = None
        self.last_conflict_message = None
        self.next_poll_at = self._clock() + POLL_INTERVAL_SECONDS

        if isinstance(data.get("snapshot"), dict):
            self.apply_snapshot(data["snapshot"], lobby=lobby, source="enter")
        else:
            self.sync_status = "synced"
        if self.queued_for_transition:
            self.status_message = "Joined — queued at safe checkpoint until current cutscene/sequence finishes."
        else:
            self.status_message = "Connected to lobby service."
        self._record_trace("session_entered", outcome="queued" if self.queued_for_transition else "connected")

    def _handle_action_response(self, data: dict[str, Any], req: InflightRequest) -> None:
        if req.action_key:
            self._clear_action_request_id(req.action_key)
        lobby = data.get("lobby")
        snap = data.get("snapshot")
        if lobby is None and "lobby" in data:
            self.clear_session("Lobby closed or left.")
            return
        if isinstance(snap, dict):
            self.apply_snapshot(snap, lobby=lobby if isinstance(lobby, dict) else None, source=req.route)
        elif isinstance(lobby, dict):
            self.current_lobby = lobby
        self.reconnect_attempts = 0
        self.last_error = None
        self.next_poll_at = self._clock() + POLL_INTERVAL_SECONDS
        if self.status_message.startswith(("Connection ", "Could not reach")):
            self.status_message = "Connected to lobby service."

    def _handle_error(self, error: Exception, req: InflightRequest) -> None:
        if isinstance(error, RequestCancelledError):
            return
        code, message, retryable = describe_error(error)
        # If server included an authoritative snapshot on conflict (e.g., 409 item already grabbed), apply it immediately!
        if isinstance(error, LobbyRequestError) and error.snapshot is not None:
            self.apply_snapshot(error.snapshot, source=f"error:{code}")
            self.last_conflict_message = message

        # Clear action request_id on definitive non-retryable rejection so user can make a fresh attempt.
        if isinstance(error, LobbyRequestError) and error.status < 500 and code not in ("rate_limited",):
            if req.action_key:
                self._clear_action_request_id(req.action_key)

        # Any 403/404 with invalid_membership / membership_expired / host_closed ends a dead session immediately.
        if (
            self.joined
            and isinstance(error, LobbyRequestError)
            and (
                code in ("invalid_membership", "membership_expired", "host_closed", "lobby_not_found")
                or (error.status in (403, 404) and req.route.endswith(("/reconnect", "/sync", "/snapshot", "/leave")))
            )
        ):
            self.clear_session(message)
            self.last_error = {"code": code, "message": message, "retryable": False, "action": "session"}
            self._record_trace("late_join_or_reconnect_issue", error_code=code, outcome="session_cleared")
            return

        # Leave failure offline still lets user exit cleanly so they are never trapped!
        if req.route.endswith("/leave"):
            self.clear_session("Left locally (server was unreachable).")
            self._record_trace("connection_error", error_code=code, outcome="forced_local_leave")
            return

        if not retryable and req.slot == "poll":
            self.status_message = message
            self.last_error = {"code": code, "message": message, "retryable": False, "action": req.slot}
            return

        if not isinstance(error, LobbyRequestError) and self.joined:
            self.reconnect_attempts += 1
            delay = min(BACKOFF_MAX_SECONDS, BACKOFF_BASE_SECONDS * (2 ** min(self.reconnect_attempts - 1, 4)))
            self.next_poll_at = self._clock() + delay
            self.sync_status = "offline"
            if req.automatic or req.route.endswith(("/reconnect", "/sync", "/snapshot")):
                self.status_message = (
                    f"Connection interrupted. Trying to rejoin your session "
                    f"(attempt {self.reconnect_attempts}, next in {delay:.1f}s)..."
                )
            else:
                self.status_message = message
        else:
            self.status_message = message

        self.last_error = {"code": code, "message": message, "retryable": retryable, "action": req.slot}
        self._record_trace(
            "connection_error" if not isinstance(error, LobbyRequestError) else "action_rejected",
            error_code=code,
            action_key=req.action_key,
            outcome=code,
        )

    def drain_events(self) -> int:
        """Drain all completed worker events on the main thread."""
        processed = 0
        while True:
            try:
                event = self._completions.get_nowait()
            except queue.Empty:
                break
            processed += 1
            req = event.req
            # Remove only if this exact request is still the slot owner.
            if self.inflight.get(req.slot) is req:
                del self.inflight[req.slot]
            if req.cancel_event.is_set():
                continue
            # Discard stale browse replies from previous server addresses.
            if req.slot == "browse" and req.generation != self.browse_generation:
                continue
            # Discard stale session replies from before clear_session / room switch.
            if req.slot not in ("browse", "catalog") and req.session_gen != self.session_generation:
                continue

            on_success = req.retry_meta.get("_on_success")
            on_error = req.retry_meta.get("_on_error")
            if event.error is not None:
                if on_error is not None:
                    on_error(event.error, req)
                else:
                    self._handle_error(event.error, req)
            elif event.data is not None:
                if on_success is not None:
                    on_success(event.data, req)
                else:
                    self._handle_action_response(event.data, req)
        if processed:
            self._emit_change()
        return processed

    def tick(self) -> None:
        """Periodic main-thread pump: drain completions and run scheduled poll/resync."""
        self.drain_events()
        if not self.enabled or self.closing:
            return
        now = self._clock()
        if self.joined and not self.reconnect_paused:
            if self.reconnect_attempts and now < self.next_poll_at:
                return
            if self.pending_full_resync and self.sync_status != "offline" and "poll" not in self.inflight:
                self.request_full_snapshot(reason=self.last_mismatch_reason or "pending_resync", automatic=True)
            elif now >= self.next_poll_at and "poll" not in self.inflight:
                self.poll_session(automatic=True)

    # ------------------------------------------------------------------
    # High-level client operations
    # ------------------------------------------------------------------

    def load_catalog(self) -> bool:
        def ok(data: dict[str, Any], _req: InflightRequest) -> None:
            if isinstance(data, dict) and data.get("boundaries"):
                self.catalog = data

        def err(_error: Exception, _req: InflightRequest) -> None:
            # Older v1 servers do not expose /api/catalog; keep bundled defaults silently.
            pass

        return self._submit(
            slot="catalog",
            action_key="catalog",
            route="catalog",
            payload=None,
            automatic=True,
            address_override=self.address,
            on_success=ok,
            on_error=err,
        )

    def refresh_lobbies(self, *, automatic: bool = False) -> bool:
        query: dict[str, Any] = {
            "protocol": self.protocol_version,
            "build": self.steam_build_id,
        }
        if self.steam_id.strip():
            query["steam_id"] = self.steam_id.strip()
        region = self.browse_filters.get("region")
        if region and region != "all":
            query["region"] = region
        q = str(self.browse_filters.get("q", "")).strip()
        if q:
            query["q"] = q
        access = self.browse_filters.get("access")
        if access and access != "all":
            query["access"] = access
        act = self.browse_filters.get("act")
        if act and str(act) != "all":
            query["act"] = str(act)
        if self.browse_filters.get("compatible_only"):
            query["compatible_only"] = "1"

        def ok(data: dict[str, Any], _req: InflightRequest) -> None:
            raw_list = data.get("lobbies")
            if not isinstance(raw_list, list):
                self.status_message = "Invalid lobby list returned by server."
                return
            self.available = {
                str(item["id"]): item
                for item in raw_list
                if isinstance(item, dict) and "id" in item
            }
            self.last_error = None
            if not automatic or self.status_message.startswith(("Could not reach", "Connection ")):
                count = len(self.available)
                self.status_message = (
                    f"{count} lobbies found." if count else "No compatible lobbies found. Create one to begin."
                )

        return self._submit(
            slot="browse",
            action_key="browse",
            route="lobbies",
            payload=None,
            query=query,
            automatic=automatic,
            address_override=self.address,
            on_success=ok,
        )

    def refresh(self, *, automatic: bool = False) -> bool:
        if self.joined:
            return self.poll_session(automatic=automatic, force_reconnect=not automatic)
        return self.refresh_lobbies(automatic=automatic)

    def poll_session(self, *, automatic: bool = False, force_reconnect: bool = False) -> bool:
        if not self.joined:
            return False
        self.reconnect_paused = False
        self.next_poll_at = self._clock() + POLL_INTERVAL_SECONDS
        if force_reconnect or self.state_rev < 0 or self.sync_status == "offline":
            payload: dict[str, Any] = {"token": self.token}
            if self.steam_id.strip():
                payload["steam_id"] = self.steam_id.strip()
            if self.state_rev >= 0:
                payload["since_rev"] = self.state_rev
            if self.state_hash:
                payload["state_hash"] = self.state_hash

            def ok_reconnect(data: dict[str, Any], req: InflightRequest) -> None:
                snapshot = data.get("snapshot")
                if any(
                    self.session_id and session_id and session_id != self.session_id
                    for session_id in (
                        data.get("session_id"),
                        snapshot.get("session_id") if isinstance(snapshot, dict) else None,
                    )
                ) or (
                    self.player_id and data.get("player_id") and data["player_id"] != self.player_id
                ):
                    self.sync_status = "offline"
                    self.reconnect_paused = True
                    error = LobbyRequestError(
                        409,
                        "Reconnect returned a different session or player.",
                        code="reconnect_identity_mismatch",
                    )
                    self._handle_error(error, req)
                    return
                self.reconnect_attempts = 0
                self.last_error = None
                self.next_poll_at = self._clock() + POLL_INTERVAL_SECONDS
                if isinstance(data.get("player_id"), str):
                    self.player_id = data["player_id"]
                if _is_strict_int(data.get("member_gen")):
                    self.member_gen = data["member_gen"]
                if isinstance(data.get("session_id"), str):
                    self.session_id = data["session_id"]
                if isinstance(data.get("snapshot"), dict):
                    self.apply_snapshot(data["snapshot"], lobby=data.get("lobby"), source="reconnect")
                elif isinstance(data.get("sync"), dict):
                    self.apply_sync_response(data["sync"])
                elif isinstance(data.get("lobby"), dict):
                    self.current_lobby = data["lobby"]
                if self.pending_full_resync:
                    self.request_full_snapshot(reason="reconnect_mismatch", automatic=True)
                elif not automatic or self.status_message.startswith(("Connection ", "Could not reach")):
                    self.status_message = "Connected to lobby service."

            return self._submit(
                slot="poll",
                action_key="reconnect",
                route=f"lobbies/{self.current_id}/reconnect",
                payload=payload,
                automatic=automatic,
                on_success=ok_reconnect,
            )

        payload = {
            "token": self.token,
            "since_rev": max(0, self.state_rev),
        }
        if self.state_hash:
            payload["state_hash"] = self.state_hash

        def ok_sync(data: dict[str, Any], _req: InflightRequest) -> None:
            self.reconnect_attempts = 0
            self.last_error = None
            self.next_poll_at = self._clock() + POLL_INTERVAL_SECONDS
            self.apply_sync_response(data)
            self.verify_local_items_against_snapshot()
            if not automatic or self.status_message.startswith(("Connection ", "Could not reach")):
                self.status_message = "Connected to lobby service."

        def err_sync(error: Exception, req: InflightRequest) -> None:
            # Graceful fallback if connected to an older v1 server without /sync.
            if isinstance(error, LobbyRequestError) and error.status == 404 and error.code in ("http_404", "not_found"):
                self.poll_session(automatic=automatic, force_reconnect=True)
                return
            self._handle_error(error, req)

        return self._submit(
            slot="poll",
            action_key="sync",
            route=f"lobbies/{self.current_id}/sync",
            payload=payload,
            automatic=automatic,
            on_success=ok_sync,
            on_error=err_sync,
        )

    def request_full_snapshot(self, *, reason: str = "manual", automatic: bool = False) -> bool:
        if not self.joined:
            return False
        self.cancel_slot("poll")
        self.sync_status = "resyncing"
        self.resync_count += 1
        self._record_trace("full_snapshot_requested", reason=reason)

        def ok(data: dict[str, Any], _req: InflightRequest) -> None:
            if isinstance(data.get("snapshot"), dict):
                accepted = self.apply_snapshot(
                    data["snapshot"],
                    lobby=data.get("lobby"),
                    source=f"full_resync:{reason}",
                )
                if accepted:
                    self.status_message = f"State synchronized (rev {self.state_rev})."
            elif isinstance(data.get("lobby"), dict):
                self.current_lobby = data["lobby"]
                self.sync_status = "synced"

        return self._submit(
            slot="poll",
            action_key="snapshot_resync",
            route=f"lobbies/{self.current_id}/snapshot",
            payload={"token": self.token},
            automatic=automatic,
            coalesce=False,
            on_success=ok,
        )

    def create_lobby(
        self,
        *,
        name: str,
        act: int,
        visibility: str,
        password: str | None = None,
        capacity: int = 4,
        region: str = DEFAULT_REGION,
        allowed_friends: list[str] | None = None,
        modifiers: dict[str, Any] | None = None,
    ) -> bool:
        wire_vis = _ACCESS_TO_WIRE.get(visibility, visibility)
        player = self.player_name.strip()
        payload: dict[str, Any] = {
            "name": name,
            "player": player,
            "act": int(act),
            "visibility": wire_vis,
            "capacity": int(capacity),
            "region": region or DEFAULT_REGION,
            "protocol_version": self.protocol_version,
            "steam_build_id": self.steam_build_id,
            "mod_version": self.mod_version,
        }
        if self.steam_id.strip():
            payload["steam_id"] = self.steam_id.strip()
        if wire_vis == "password" and password is not None:
            payload["password"] = password
        if wire_vis == "friends_only" and allowed_friends:
            payload["allowed_friends"] = [entry.strip() for entry in allowed_friends if entry.strip()]
        if modifiers:
            payload["modifiers"] = dict(modifiers)
        return self._submit(
            slot="session",
            action_key="create_lobby",
            route="lobbies",
            payload=payload,
            address_override=self.address,
            retry_meta={"submitted_player": player},
            on_success=self._handle_session_enter,
        )

    def join_lobby(self, lobby_id: str, *, password: str | None = None) -> bool:
        player = self.player_name.strip()
        payload: dict[str, Any] = {
            "player": player,
            "protocol_version": self.protocol_version,
            "steam_build_id": self.steam_build_id,
            "mod_version": self.mod_version,
        }
        if self.steam_id.strip():
            payload["steam_id"] = self.steam_id.strip()
        if password is not None:
            payload["password"] = password
        self._last_action_retry = ("join", {"lobby_id": lobby_id}, "session")
        return self._submit(
            slot="session",
            action_key=f"join:{lobby_id}",
            route=f"lobbies/{lobby_id}/join",
            payload=payload,
            address_override=self.address,
            retry_meta={"submitted_player": player},
            on_success=self._handle_session_enter,
        )

    def retry_last(self) -> bool:
        if self.joined:
            return self.poll_session(force_reconnect=True)
        return self.refresh_lobbies()

    def leave_lobby(self) -> bool:
        if not self.joined:
            return False
        lobby_id = self.current_id
        token = self.token
        address = self.current_address or self.address

        # Cancel any queued poll so leave always executes promptly even against a slow server.
        self.cancel_slot("poll")

        def ok(_data: dict[str, Any], _req: InflightRequest) -> None:
            self.clear_session("Lobby left.")
            if not self.closing:
                self.refresh_lobbies(automatic=True)

        return self._submit(
            slot="leave",
            action_key="leave",
            route=f"lobbies/{lobby_id}/leave",
            payload={"token": token},
            address_override=address,
            coalesce=True,
            on_success=ok,
        )

    def post_action(self, action: str, **payload: Any) -> bool:
        if not self.joined:
            return False
        action_key = f"action:{action}"
        body = {"token": self.token, **payload}
        return self._submit(
            slot="session",
            action_key=action_key,
            route=f"lobbies/{self.current_id}/{action}",
            payload=body,
        )

    def set_ready(self, ready: bool) -> bool:
        return self.post_action("ready", ready=bool(ready))

    def start_session(self) -> bool:
        return self.post_action("start")

    def set_checkpoint(self, checkpoint: str, boundary_id: str | None = None) -> bool:
        payload: dict[str, Any] = {"checkpoint": checkpoint}
        if boundary_id:
            payload["boundary_id"] = boundary_id
        return self.post_action("checkpoint", **payload)

    def update_friends(self, op: str, *, steam_id: str | None = None, steam_ids: list[str] | None = None) -> bool:
        payload: dict[str, Any] = {"token": self.token, "op": op}
        if steam_id:
            payload["steam_id"] = steam_id
        if steam_ids is not None:
            payload["steam_ids"] = steam_ids
        return self._submit(
            slot="friends",
            action_key=f"friends:{op}",
            route=f"lobbies/{self.current_id}/friends",
            payload=payload,
        )

    def item_op(
        self,
        op: str,
        item_id: str,
        *,
        target_id: str | None = None,
        location: str | None = None,
    ) -> bool:
        if not self.joined:
            return False
        action_key = f"item:{op}:{item_id}"
        if self.is_action_pending(action_key):
            return False
        current = self.local_items.get(item_id) or {}
        req_id = self._next_action_request_id(action_key, reuse=True)
        payload: dict[str, Any] = {
            "token": self.token,
            "op": op,
            "item_id": item_id,
            "request_id": req_id,
        }
        item_rev = current.get("revision") if _is_strict_int(current.get("revision")) else current.get("rev")
        if _is_strict_int(item_rev):
            payload["expected_rev"] = item_rev
        if target_id:
            payload["target_id"] = target_id
        if location:
            payload["location"] = location

        def ok(data: dict[str, Any], req: InflightRequest) -> None:
            self.last_conflict_message = None
            self._handle_action_response(data, req)
            item = data.get("item") if isinstance(data.get("item"), dict) else {}
            self.status_message = (
                f"Item {item.get('name', item_id)}: {item.get('state', op)} "
                f"(rev {data.get('state_rev', self.state_rev)})."
            )

        return self._submit(
            slot=f"item:{item_id}",
            action_key=action_key,
            route=f"lobbies/{self.current_id}/items",
            payload=payload,
            on_success=ok,
        )

    def world_op(
        self,
        object_id: str,
        op: str,
        *,
        item_id: str | None = None,
        value: Any = None,
        position: str | None = None,
    ) -> bool:
        if not self.joined:
            return False
        action_key = f"world:{op}:{object_id}"
        req_id = self._next_action_request_id(action_key, reuse=True)
        payload: dict[str, Any] = {
            "token": self.token,
            "object_id": object_id,
            "op": op,
            "request_id": req_id,
        }
        if item_id:
            payload["item_id"] = item_id
        if value is not None:
            payload["value"] = value
        if position:
            payload["position"] = position
        return self._submit(
            slot="world",
            action_key=action_key,
            route=f"lobbies/{self.current_id}/world",
            payload=payload,
        )

    def cutscene_op(
        self,
        op: str,
        *,
        boundary_id: str | None = None,
        transition_id: str | None = None,
        epoch: int | None = None,
        act: int | None = None,
    ) -> bool:
        if not self.joined:
            return False
        active = (self.snapshot or {}).get("cutscene", {}).get("active") if self.snapshot else None
        tid = transition_id or (active.get("transition_id") if isinstance(active, dict) else None)
        ep = epoch if epoch is not None else (active.get("epoch") if isinstance(active, dict) else self.epoch)
        action_key = f"cutscene:{op}:{tid or boundary_id or 'none'}:{ep}"
        if self.is_action_pending(action_key):
            return False
        req_id = self._next_action_request_id(action_key, reuse=True)
        payload: dict[str, Any] = {
            "token": self.token,
            "op": op,
            "request_id": req_id,
        }
        if boundary_id:
            payload["boundary_id"] = boundary_id
        if tid:
            payload["transition_id"] = tid
        if ep is not None:
            payload["epoch"] = ep
        if act is not None:
            payload["act"] = int(act)

        def ok(data: dict[str, Any], req: InflightRequest) -> None:
            self._handle_action_response(data, req)
            outcome = data.get("outcome", op)
            self.status_message = f"Cutscene {op}: {outcome}."
            self._record_trace("cutscene_ack", op=op, outcome=outcome, transition_id=tid)

        return self._submit(
            slot="cutscene",
            action_key=action_key,
            route=f"lobbies/{self.current_id}/cutscene",
            payload=payload,
            on_success=ok,
        )

    def water_op(self, op: str, water_zone: str = "act2_pool") -> bool:
        if not self.joined:
            return False
        action_key = f"water:{op}"
        req_id = self._next_action_request_id(action_key, reuse=True)
        return self._submit(
            slot="water",
            action_key=action_key,
            route=f"lobbies/{self.current_id}/water",
            payload={"token": self.token, "op": op, "water_zone": water_zone, "request_id": req_id},
        )

    def cart_op(self, op: str, *, item_id: str | None = None, reason: str | None = None) -> bool:
        if not self.joined:
            return False
        action_key = f"cart:{op}:{item_id or 'all'}"
        req_id = self._next_action_request_id(action_key, reuse=True)
        payload: dict[str, Any] = {"token": self.token, "op": op, "request_id": req_id}
        if item_id:
            payload["item_id"] = item_id
        if reason:
            payload["reason"] = reason

        def ok(data: dict[str, Any], req: InflightRequest) -> None:
            self._handle_action_response(data, req)
            if op == "checkout":
                result = data.get("checkout_result")
                if isinstance(result, dict):
                    passed = bool(result.get("passed", result.get("success", result.get("ok"))))
                    if passed:
                        self.last_checkout_message = "Checkout passed! Crouch Concealment unlocked."
                    else:
                        missing = ", ".join(result.get("missing_items") or result.get("missing") or []) or "none"
                        wrong = ", ".join(result.get("wrong_items") or result.get("wrong") or []) or "none"
                        self.last_checkout_message = f"Checkout rejected — missing: {missing} | wrong: {wrong}"
                else:
                    self.last_checkout_message = f"Checkout: {result}"
            elif op == "reset":
                self.last_checkout_message = "Cart reset after capture."
            else:
                self.last_checkout_message = f"Cart updated ({op})."
            self.status_message = self.last_checkout_message

        return self._submit(
            slot="cart",
            action_key=action_key,
            route=f"lobbies/{self.current_id}/cart",
            payload=payload,
            on_success=ok,
        )

    def grant_ability(self, ability_id: str, target_player_id: str | None = None) -> bool:
        if not self.joined:
            return False
        payload: dict[str, Any] = {"token": self.token, "op": "grant", "ability_id": ability_id}
        if target_player_id:
            payload["target_player_id"] = target_player_id
        return self._submit(
            slot="abilities",
            action_key=f"ability:{ability_id}:{target_player_id or 'self'}",
            route=f"lobbies/{self.current_id}/abilities",
            payload=payload,
        )

    def update_modifiers(self, **modifiers: Any) -> bool:
        if not self.joined:
            return False
        payload = {"token": self.token, **modifiers}
        return self._submit(
            slot="modifiers",
            action_key="modifiers:update",
            route=f"lobbies/{self.current_id}/modifiers",
            payload=payload,
        )

    def neighbor_op(
        self,
        op: str,
        *,
        target_player_id: str | None = None,
        neighbor_id: str | None = None,
        ai_state: str | None = None,
        zone: str | None = None,
    ) -> bool:
        if not self.joined:
            return False
        payload: dict[str, Any] = {"token": self.token, "op": op}
        if target_player_id:
            payload["target_player_id"] = target_player_id
        if neighbor_id:
            payload["neighbor_id"] = neighbor_id
        if ai_state:
            payload["ai_state"] = ai_state
        if zone:
            payload["zone"] = zone
        return self._submit(
            slot="neighbor",
            action_key=f"neighbor:{op}",
            route=f"lobbies/{self.current_id}/neighbor",
            payload=payload,
        )

    def request_force_death(self, *, retry_pending: bool = False) -> bool:
        """Issue idempotent monotonic Force Death request; reuses pending ID on retry."""
        if not self.joined:
            return False
        if "recovery" in self.inflight:
            return False
        if self._pending_force_death_id is not None:
            request_id = self._pending_force_death_id
        else:
            request_id = self._next_force_death_id
            self._next_force_death_id += 1
            self._pending_force_death_id = request_id

        self._record_trace("force_death_request", request_id=request_id)

        def ok(data: dict[str, Any], req: InflightRequest) -> None:
            self._pending_force_death_id = None
            self.last_force_death_outcome = {
                "request_id": request_id,
                "status": data.get("status"),
                "ticket": data.get("ticket"),
                "reason": data.get("reason"),
            }
            self._handle_action_response(data, req)
            status = data.get("status", "unknown")
            reason = data.get("reason")
            extra = f" ({reason})" if reason else ""
            self.status_message = f"Force Death #{request_id}: {status}{extra}"
            self._record_trace("force_death_outcome", request_id=request_id, status=status, reason=reason)

        def err(error: Exception, req: InflightRequest) -> None:
            if isinstance(error, LobbyRequestError) and error.status < 500 and error.code != "rate_limited":
                # Server answered definitively: safe to clear pending ID so next click gets a fresh number.
                self._pending_force_death_id = None
                code, msg, _ = describe_error(error)
                self.last_force_death_outcome = {"request_id": request_id, "status": code, "reason": msg}
            # On network timeout/drop, 5xx, or 429, KEEP _pending_force_death_id so Retry replays the exact same ID!
            self._handle_error(error, req)

        return self._submit(
            slot="recovery",
            action_key=f"force_death:{request_id}",
            route=f"lobbies/{self.current_id}/recovery",
            payload={"token": self.token, "op": "request", "request_id": request_id},
            on_success=ok,
            on_error=err,
        )

    def recovery_finish(self, op: str, *, ticket_serial: int | None = None, reason: str | None = None) -> bool:
        if not self.joined:
            return False
        payload: dict[str, Any] = {"token": self.token, "op": op}
        if ticket_serial is not None:
            payload["ticket_serial"] = int(ticket_serial)
        if reason:
            payload["reason"] = reason
        return self._submit(
            slot="recovery",
            action_key=f"recovery:{op}",
            route=f"lobbies/{self.current_id}/recovery",
            payload=payload,
        )

    def finale_op(self, op: str, *, device_id: str | None = None, phase: int | None = None) -> bool:
        if not self.joined:
            return False
        action_key = f"finale:{op}:{device_id or phase or 'main'}"
        req_id = self._next_action_request_id(action_key, reuse=True)
        payload: dict[str, Any] = {"token": self.token, "op": op, "request_id": req_id}
        if device_id:
            payload["device_id"] = device_id
        if phase is not None:
            payload["phase"] = int(phase)
        return self._submit(
            slot="finale",
            action_key=action_key,
            route=f"lobbies/{self.current_id}/finale",
            payload=payload,
        )

    def fetch_diagnostics(self, *, limit: int = 80) -> bool:
        if not self.joined:
            return False

        def ok(data: dict[str, Any], _req: InflightRequest) -> None:
            events = data.get("events")
            if isinstance(events, list):
                self.server_trace_events = [scrub_trace_value(e) for e in events if isinstance(e, dict)]
            self.status_message = f"Loaded {len(self.server_trace_events)} server trace event(s)."

        return self._submit(
            slot="diagnostics",
            action_key="diagnostics",
            route=f"lobbies/{self.current_id}/diagnostics",
            payload={"token": self.token, "limit": limit},
            on_success=ok,
        )

    def close(self) -> None:
        self.closing = True
        self.cancel_all(pause_reconnect=True)


# ----------------------------------------------------------------------
# Desktop Tkinter UI (thin view layer over ClientController)
# ----------------------------------------------------------------------


class _InlinePromptDialog(tk.Toplevel):
    """Non-blocking Toplevel prompt so Tk heartbeats never stall waiting for user input."""

    def __init__(self, parent, title: str, label: str, *, secret: bool = False, on_submit: Callable[[str], None]):
        super().__init__(parent)
        self.title(title)
        self.transient(parent)
        self.resizable(False, False)
        self.configure(bg="#2e2225")
        self._on_submit = on_submit
        self._secret = secret
        self.value = tk.StringVar()

        frame = ttk.Frame(self, padding=14)
        frame.pack(fill="both", expand=True)
        ttk.Label(frame, text=label).pack(anchor="w")
        entry = ttk.Entry(frame, textvariable=self.value, show="*" if secret else "", width=34)
        entry.pack(fill="x", pady=(6, 10))
        entry.bind("<Return>", lambda _: self._confirm())
        entry.bind("<Escape>", lambda _: self._cancel())

        btns = ttk.Frame(frame)
        btns.pack(fill="x")
        ttk.Button(btns, text="Cancel", command=self._cancel).pack(side="right", padx=(6, 0))
        ttk.Button(btns, text="Confirm", style="Primary.TButton", command=self._confirm).pack(side="right")
        self.protocol("WM_DELETE_WINDOW", self._cancel)
        entry.focus_set()

    def _confirm(self):
        val = self.value.get()
        if self._secret:
            self.value.set("")
        self.destroy()
        self._on_submit(val)

    def _cancel(self):
        if self._secret:
            self.value.set("")
        self.destroy()


class LobbyClient:
    """Thin Tkinter desktop menu bound to ClientController."""

    def __init__(self, root, address: str, player: str):
        self.root = root
        self.controller = ClientController(address, player)
        self._syncing_vars = False

        # Public StringVar / BooleanVar bindings (backward-compatible names preserved).
        self.address = tk.StringVar(value=address)
        self.player = tk.StringVar(value=player)
        self.steam_id = tk.StringVar(value="")
        self.name = tk.StringVar(value="Neighbor's house")
        self.act = tk.StringVar(value="1")
        self.capacity = tk.StringVar(value="4")
        self.region = tk.StringVar(value=DEFAULT_REGION)
        self.access = tk.StringVar(value="Open")
        self.password = tk.StringVar()
        self.allowed_friends = tk.StringVar()

        # Browser filter variables.
        self.filter_q = tk.StringVar()
        self.filter_region = tk.StringVar(value="all")
        self.filter_access = tk.StringVar(value="all")
        self.filter_act = tk.StringVar(value="all")
        self.filter_compat = tk.BooleanVar(value=False)

        # Create-lobby Neighbor modifier preview variables.
        self.create_speed = tk.StringVar(value="default")
        self.create_second_neighbor = tk.BooleanVar(value=False)

        # Live session modifier variables.
        self.mod_speed_preset = tk.StringVar(value="default")
        self.mod_speed_mult = tk.StringVar(value="1.0")
        self.mod_second_neighbor = tk.BooleanVar(value=False)
        self.mod_detection = tk.StringVar(value="1.0")
        self.mod_reaction = tk.StringVar(value="1.0")
        self.mod_chase = tk.StringVar(value="1.0")
        self.mod_notice = tk.StringVar(value="")

        # Cutscene / Water / Supermarket / Finale / Friend controls.
        self.selected_boundary = tk.StringVar(value=BOUNDARY_LIST[0].boundary_id)
        self.boundary_meta = tk.StringVar(value="")
        self.transition_summary = tk.StringVar(value="No active cutscene or transition barrier.")
        self.cart_item_choice = tk.StringVar(value="cart_milk")
        self.cart_summary = tk.StringVar(value="Cart empty.")
        self.finale_device = tk.StringVar(value=FINALE_DEVICE_IDS[0])
        self.finale_summary = tk.StringVar(value="Finale not started.")
        self.friend_id_input = tk.StringVar()
        self.water_zone_input = tk.StringVar(value="act2_pool")
        self.item_filter_act = tk.BooleanVar(value=False)
        self.item_feedback = tk.StringVar(value="Items render exclusively from authoritative server state + state_hash.")
        self.force_death_info = tk.StringVar(value="Ready. Simulate being caught by the Neighbor.")
        self.sync_badge = tk.StringVar(value="Idle")
        self.lobby_preview = tk.StringVar(value="Select a lobby to inspect host modifiers, build compatibility, and checkpoint.")
        self.diagnostics_summary = tk.StringVar(value="")

        self.enabled = tk.BooleanVar(value=True)
        self.status = tk.StringVar(value="Connecting to lobby service...")
        self.session = tk.StringVar(value="Choose a lobby or create one.")
        self._last_rendered_rev = -999
        self._last_rendered_session = None
        self._last_render_key = None
        self._close_handle = None
        self._last_list_key = None

        self.build()
        self.address.trace_add("write", self.address_changed)
        self.player.trace_add("write", lambda *_: setattr(self.controller, "player_name", self.player.get()))
        self.steam_id.trace_add("write", lambda *_: setattr(self.controller, "steam_id", self.steam_id.get()))
        self.selected_boundary.trace_add("write", lambda *_: self._update_boundary_meta())
        self._update_boundary_meta()

        self.root.protocol("WM_DELETE_WINDOW", self.close)
        self.tick_handle = self.root.after(80, self.tick)
        self.root.bind("<Destroy>", self.cancel_tick, add="+")
        self.controller.load_catalog()
        self.refresh()

    # Compatibility properties forwarding to ClientController.
    @property
    def token(self) -> str | None:
        return self.controller.token

    @property
    def current_id(self) -> str | None:
        return self.controller.current_id

    @property
    def current_lobby(self) -> dict[str, Any] | None:
        return self.controller.current_lobby

    @property
    def available(self) -> dict[str, dict[str, Any]]:
        return self.controller.available

    @property
    def busy(self) -> bool:
        return self.controller.busy

    @property
    def closing(self) -> bool:
        return self.controller.closing

    def build(self):
        self.root.title("Kaffeins Patches | Multiplayer Sync Prototype")
        self.root.geometry("1120x740")
        self.root.minsize(960, 640)
        self.root.configure(bg="#21191b")

        style = ttk.Style(self.root)
        style.theme_use("clam")
        style.configure(".", font=("Segoe UI", 9), background="#2e2225",
                        foreground="#f6e5cb", bordercolor="#503638")
        style.configure("TEntry", fieldbackground="#21191b", foreground="#f6e5cb")
        style.configure("TSpinbox", fieldbackground="#21191b", foreground="#f6e5cb")
        style.configure("TCombobox", fieldbackground="#21191b", foreground="#f6e5cb")
        style.map("TCombobox", fieldbackground=[("readonly", "#21191b")],
                  foreground=[("readonly", "#f6e5cb")])
        style.configure("TButton", padding=(9, 4), background="#533438")
        style.map("TButton", background=[("active", "#713f3e"), ("disabled", "#33282a")],
                  foreground=[("disabled", "#ab9690")])
        style.configure("Primary.TButton", background="#9b4c37")
        style.configure("Danger.TButton", background="#7a2a2f")
        style.configure("Treeview", background="#21191b", fieldbackground="#21191b",
                        foreground="#f6e5cb", rowheight=24)
        style.configure("Treeview.Heading", background="#533438", foreground="#f6e5cb")
        style.map("Treeview", background=[("selected", "#82504a")])
        style.configure("Accent.TLabel", foreground="#ffca86")

        outer = ttk.Frame(self.root, padding=10)
        outer.pack(fill="both", expand=True)

        # Header
        header = ttk.Frame(outer)
        header.pack(fill="x")
        title_box = ttk.Frame(header)
        title_box.pack(side="left")
        ttk.Label(title_box, text="Kaffeins Patches", font=("Georgia", 22, "bold"),
                  foreground="#ffca86").pack(anchor="w")
        ttk.Label(title_box, text=f"N-Player Host-Authoritative Prototype  |  Protocol v{PROTOCOL_VERSION}  |  Steam build {TARGET_STEAM_BUILD_ID}").pack(anchor="w")

        header_right = ttk.Frame(header)
        header_right.pack(side="right")
        ttk.Label(header_right, textvariable=self.sync_badge, style="Accent.TLabel").pack(anchor="e")
        ttk.Label(header_right, text="Plain HTTP LAN prototype (use test passwords only)").pack(anchor="e")

        switches = ttk.Frame(outer)
        switches.pack(fill="x", pady=(6, 6))
        ttk.Checkbutton(switches, text="Multiplayer lobby", variable=self.enabled,
                        command=self.toggle).pack(side="left", padx=(0, 14))
        ttk.Checkbutton(switches, text="Emote wheel", state="disabled").pack(side="left", padx=(0, 14))
        ttk.Button(switches, text="Stability tools", command=self.open_stability_tools).pack(side="left", padx=(0, 8))
        ttk.Button(switches, text="Retry", command=self.retry).pack(side="left", padx=(0, 6))
        self.cancel_button = ttk.Button(switches, text="Cancel", command=self.cancel_pending)
        self.cancel_button.pack(side="left")

        self.multiplayer = ttk.Frame(outer)
        self.multiplayer.pack(fill="both", expand=True)

        setup = ttk.Frame(self.multiplayer)
        setup.pack(fill="x", pady=(0, 6))
        ttk.Label(setup, text="Server").pack(side="left")
        self.address_entry = ttk.Entry(setup, textvariable=self.address, width=22)
        self.address_entry.pack(side="left", padx=(4, 10))
        ttk.Label(setup, text="Player").pack(side="left")
        self.player_entry = ttk.Entry(setup, textvariable=self.player, width=15)
        self.player_entry.pack(side="left", padx=(4, 10))
        ttk.Label(setup, text="Steam ID (optional)").pack(side="left")
        self.steam_id_entry = ttk.Entry(setup, textvariable=self.steam_id, width=16)
        self.steam_id_entry.pack(side="left", padx=(4, 10))
        self.refresh_button = ttk.Button(setup, text="Refresh", command=self.refresh)
        self.refresh_button.pack(side="right")

        self.notebook = ttk.Notebook(self.multiplayer)
        self.notebook.pack(fill="both", expand=True)

        self._build_browser_tab()
        self._build_session_tab()
        self._build_items_tab()
        self._build_cutscene_tab()
        self._build_market_finale_tab()
        self._build_modifiers_tab()
        self._build_diagnostics_tab()

        footer = ttk.Frame(outer)
        footer.pack(fill="x", pady=(6, 0))
        ttk.Label(footer, textvariable=self.status, wraplength=1060).pack(anchor="w")
        self.update_buttons()

    def _build_browser_tab(self):
        tab = ttk.Frame(self.notebook, padding=10)
        self.browser_tab = tab
        self.notebook.add(tab, text="Lobby Browser")
        tab.columnconfigure(0, weight=3)
        tab.columnconfigure(1, weight=2)
        tab.rowconfigure(0, weight=1)

        browser = ttk.LabelFrame(tab, text="Find a lobby", padding=8)
        browser.grid(row=0, column=0, sticky="nsew", padx=(0, 8))
        filters = ttk.Frame(browser)
        filters.pack(fill="x", pady=(0, 6))
        ttk.Label(filters, text="Search").pack(side="left")
        ttk.Entry(filters, textvariable=self.filter_q, width=12).pack(side="left", padx=(3, 6))
        ttk.Label(filters, text="Region").pack(side="left")
        ttk.Combobox(filters, textvariable=self.filter_region,
                     values=("all",) + SUPPORTED_REGIONS, state="readonly", width=10).pack(side="left", padx=(3, 6))
        ttk.Label(filters, text="Access").pack(side="left")
        ttk.Combobox(filters, textvariable=self.filter_access,
                     values=("all", "open", "password", "friends_only"), state="readonly", width=11).pack(side="left", padx=(3, 6))
        ttk.Label(filters, text="Act").pack(side="left")
        ttk.Combobox(filters, textvariable=self.filter_act, values=("all", "1", "2", "3"),
                     state="readonly", width=4).pack(side="left", padx=(3, 6))
        ttk.Checkbutton(filters, text="Compat", variable=self.filter_compat).pack(side="left")
        ttk.Button(filters, text="Apply", command=self.apply_filters).pack(side="right")

        cols = ("name", "host", "act", "region", "access", "players", "compat", "state")
        self.listing = ttk.Treeview(browser, columns=cols, show="headings", selectmode="browse", height=9)
        for key, label, width in (
            ("name", "Lobby", 140), ("host", "Host", 82), ("act", "Act", 36),
            ("region", "Region", 70), ("access", "Access", 82), ("players", "Players", 56),
            ("compat", "Compat", 58), ("state", "State", 64),
        ):
            self.listing.heading(key, text=label)
            self.listing.column(key, width=width, minwidth=36, stretch=(key == "name"))
        self.listing.pack(fill="both", expand=True)
        self.listing.bind("<<TreeviewSelect>>", lambda _: self._on_lobby_select())

        preview = ttk.LabelFrame(browser, text="Selected lobby preview (modifiers & compatibility)", padding=6)
        preview.pack(fill="x", pady=(6, 0))
        ttk.Label(preview, textvariable=self.lobby_preview, wraplength=600, justify="left").pack(anchor="w")

        join_bar = ttk.Frame(browser)
        join_bar.pack(fill="x", pady=(6, 0))
        self.join_button = ttk.Button(join_bar, text="Join selected", command=self.join, style="Primary.TButton")
        self.join_button.pack(side="right")

        host = ttk.LabelFrame(tab, text="Create a lobby", padding=10)
        host.grid(row=0, column=1, sticky="nsew")
        host.columnconfigure(0, weight=1)
        host.columnconfigure(1, weight=1)

        ttk.Label(host, text="Lobby name").grid(row=0, column=0, columnspan=2, sticky="w")
        ttk.Entry(host, textvariable=self.name).grid(row=1, column=0, columnspan=2, sticky="ew")

        ttk.Label(host, text="Act").grid(row=2, column=0, sticky="w", pady=(6, 0))
        ttk.Label(host, text="Max players (2-16)").grid(row=2, column=1, sticky="w", pady=(6, 0))
        ttk.Combobox(host, textvariable=self.act, values=("1", "2", "3"), state="readonly",
                     width=5).grid(row=3, column=0, sticky="w")
        ttk.Spinbox(host, from_=2, to=16, textvariable=self.capacity, width=6).grid(row=3, column=1, sticky="w")

        ttk.Label(host, text="Region").grid(row=4, column=0, sticky="w", pady=(6, 0))
        ttk.Label(host, text="Access").grid(row=4, column=1, sticky="w", pady=(6, 0))
        ttk.Combobox(host, textvariable=self.region, values=SUPPORTED_REGIONS,
                     state="readonly", width=11).grid(row=5, column=0, sticky="ew", padx=(0, 4))
        access_cb = ttk.Combobox(
            host, textvariable=self.access,
            values=("Open", "Password only", "Friends only"),
            state="readonly", width=15,
        )
        access_cb.grid(row=5, column=1, sticky="ew")
        def _on_access_change(_event=None):
            if self.access.get() != "Password only":
                self.password.set("")
            self.update_buttons()

        access_cb.bind("<<ComboboxSelected>>", _on_access_change)

        ttk.Label(host, text="Password (cleared on submit/error)").grid(row=6, column=0, columnspan=2, sticky="w", pady=(6, 0))
        self.password_entry = ttk.Entry(host, textvariable=self.password, show="*")
        self.password_entry.grid(row=7, column=0, columnspan=2, sticky="ew")

        ttk.Label(host, text="Allowed Steam IDs (comma-separated, Friends only)").grid(row=8, column=0, columnspan=2, sticky="w", pady=(6, 0))
        self.friends_allow_entry = ttk.Entry(host, textvariable=self.allowed_friends)
        self.friends_allow_entry.grid(row=9, column=0, columnspan=2, sticky="ew")

        ttk.Label(host, text="Initial Neighbor speed").grid(row=10, column=0, sticky="w", pady=(6, 0))
        ttk.Combobox(host, textvariable=self.create_speed,
                     values=tuple(NEIGHBOR_SPEED_PRESETS.keys()), state="readonly", width=10).grid(row=11, column=0, sticky="w")
        ttk.Checkbutton(host, text="Second Neighbor", variable=self.create_second_neighbor).grid(row=11, column=1, sticky="w")

        self.create_button = ttk.Button(host, text="Create lobby", command=self.create, style="Primary.TButton")
        self.create_button.grid(row=12, column=0, columnspan=2, sticky="ew", pady=(12, 0))

    def _build_session_tab(self):
        tab = ttk.Frame(self.notebook, padding=10)
        self.session_tab = tab
        self.notebook.add(tab, text="Session & Players")

        summary = ttk.LabelFrame(tab, text="Current session", padding=8)
        summary.pack(fill="x")
        ttk.Label(summary, textvariable=self.session, wraplength=1040, justify="left").pack(anchor="w")

        btns = ttk.Frame(summary)
        btns.pack(fill="x", pady=(6, 0))
        self.ready_button = ttk.Button(btns, text="Ready", command=self.ready)
        self.start_button = ttk.Button(btns, text="Start simulation", command=lambda: self.controller.start_session(), style="Primary.TButton")
        self.checkpoint_button = ttk.Button(btns, text="Set checkpoint", command=self.checkpoint)
        self.leave_button = ttk.Button(btns, text="Leave", command=self.leave)
        for btn in (self.ready_button, self.start_button, self.checkpoint_button, self.leave_button):
            btn.pack(side="left", padx=(0, 6))

        ttk.Separator(btns, orient="vertical").pack(side="left", fill="y", padx=8)
        self.force_death_button = ttk.Button(
            btns, text="Force Death", style="Danger.TButton",
            command=lambda: self.controller.request_force_death(),
        )
        self.force_death_button.pack(side="left", padx=(0, 6))
        ttk.Label(btns, text="Simulate being caught by the Neighbor.").pack(side="left")

        roster_box = ttk.LabelFrame(tab, text="Player roster (per-player water wobble & recovery isolation)", padding=6)
        roster_box.pack(fill="both", expand=True, pady=(8, 0))
        cols = ("name", "role", "status", "zone", "ready", "water", "state", "abilities", "item", "barrier", "locks")
        self.roster_tree = ttk.Treeview(roster_box, columns=cols, show="headings", height=7)
        for key, label, width in (
            ("name", "Player", 105), ("role", "Role", 50), ("status", "Conn", 82),
            ("zone", "Act/Zone", 105), ("ready", "Ready", 48), ("water", "Water", 66),
            ("state", "State", 82), ("abilities", "Abilities", 125), ("item", "Held Item", 105),
            ("barrier", "Barrier", 68), ("locks", "Locks", 110),
        ):
            self.roster_tree.heading(key, text=label)
            self.roster_tree.column(key, width=width, minwidth=40, stretch=(key in ("name", "abilities")))
        self.roster_tree.pack(fill="both", expand=True)

        personal = ttk.LabelFrame(tab, text="Local player actions & Force Death status", padding=6)
        personal.pack(fill="x", pady=(8, 0))
        row1 = ttk.Frame(personal)
        row1.pack(fill="x")
        ttk.Label(row1, text="Water zone").pack(side="left")
        ttk.Entry(row1, textvariable=self.water_zone_input, width=14).pack(side="left", padx=(4, 6))
        self.water_enter_btn = ttk.Button(row1, text="Enter water", command=lambda: self.controller.water_op("enter", self.water_zone_input.get().strip() or "act2_pool"))
        self.water_exit_btn = ttk.Button(row1, text="Exit water", command=lambda: self.controller.water_op("exit", self.water_zone_input.get().strip() or "act2_pool"))
        self.water_enter_btn.pack(side="left", padx=(0, 4))
        self.water_exit_btn.pack(side="left", padx=(0, 10))
        for aid, label in (("crouch_concealment", "Grant Crouch"), ("shove", "Grant Shove"), ("double_jump", "Grant 2xJump")):
            ttk.Button(row1, text=label, command=lambda a=aid: self.controller.grant_ability(a)).pack(side="left", padx=(0, 4))
        ttk.Label(personal, textvariable=self.force_death_info, wraplength=1020).pack(anchor="w", pady=(4, 0))

        # Host friends allowlist management
        friends_box = ttk.LabelFrame(tab, text="Host friends-only allowlist", padding=6)
        friends_box.pack(fill="x", pady=(6, 0))
        ttk.Label(friends_box, text="Steam ID").pack(side="left")
        ttk.Entry(friends_box, textvariable=self.friend_id_input, width=24).pack(side="left", padx=(6, 6))
        self.friend_add_btn = ttk.Button(friends_box, text="Allow", command=lambda: self.controller.update_friends("add", steam_id=self.friend_id_input.get().strip()))
        self.friend_rm_btn = ttk.Button(friends_box, text="Remove", command=lambda: self.controller.update_friends("remove", steam_id=self.friend_id_input.get().strip()))
        self.friend_blk_btn = ttk.Button(friends_box, text="Block", command=lambda: self.controller.update_friends("block", steam_id=self.friend_id_input.get().strip()))
        for btn in (self.friend_add_btn, self.friend_rm_btn, self.friend_blk_btn):
            btn.pack(side="left", padx=(0, 4))

    def _build_items_tab(self):
        tab = ttk.Frame(self.notebook, padding=10)
        self.notebook.add(tab, text="Items & World")
        tab.columnconfigure(0, weight=1)
        tab.rowconfigure(0, weight=1)
        tab.rowconfigure(1, weight=1)

        items_box = ttk.LabelFrame(tab, text="Authoritative Shared Items (Act 1 Red Key, Crowbar, Access Card...)", padding=6)
        items_box.grid(row=0, column=0, sticky="nsew", pady=(0, 6))
        top = ttk.Frame(items_box)
        top.pack(fill="x", pady=(0, 4))
        ttk.Label(top, textvariable=self.item_feedback, wraplength=820).pack(side="left")
        ttk.Checkbutton(top, text="Current act only", variable=self.item_filter_act, command=self._render_items).pack(side="right", padx=(6, 0))
        self.resync_button = ttk.Button(top, text="Force Resync", command=lambda: self.controller.request_full_snapshot(reason="manual"))
        self.resync_button.pack(side="right")

        icols = ("item_id", "name", "act", "state", "owner", "location", "visible", "rev")
        self.items_tree = ttk.Treeview(items_box, columns=icols, show="headings", selectmode="browse", height=7)
        for key, label, width in (
            ("item_id", "ID", 130), ("name", "Item", 140), ("act", "Act", 36),
            ("state", "State", 88), ("owner", "Owner", 100), ("location", "Location", 170),
            ("visible", "Visible", 56), ("rev", "Rev", 44),
        ):
            self.items_tree.heading(key, text=label)
            self.items_tree.column(key, width=width, minwidth=36, stretch=(key == "location"))
        self.items_tree.pack(fill="both", expand=True)

        ibtn = ttk.Frame(items_box)
        ibtn.pack(fill="x", pady=(6, 0))
        for op, label in (("pickup", "Pickup"), ("drop", "Drop"), ("place", "Place"), ("use", "Use")):
            ttk.Button(ibtn, text=label, command=lambda o=op: self._do_item_op(o)).pack(side="left", padx=(0, 6))

        world_box = ttk.LabelFrame(tab, text="Shared Doors, Locks, Valves, Boards, Switches & Props", padding=6)
        world_box.grid(row=1, column=0, sticky="nsew")
        wcols = ("object_id", "name", "kind", "act", "locked", "open", "intact", "activated")
        self.world_tree = ttk.Treeview(world_box, columns=wcols, show="headings", selectmode="browse", height=6)
        for key, label, width in (
            ("object_id", "Object ID", 170), ("name", "Name", 160), ("kind", "Kind", 80),
            ("act", "Act", 36), ("locked", "Locked", 56), ("open", "Open", 50),
            ("intact", "Intact", 56), ("activated", "Active", 56),
        ):
            self.world_tree.heading(key, text=label)
            self.world_tree.column(key, width=width, minwidth=36, stretch=(key == "name"))
        self.world_tree.pack(fill="both", expand=True)
        wbtn = ttk.Frame(world_box)
        wbtn.pack(fill="x", pady=(6, 0))
        for op, label in (
            ("unlock", "Unlock"), ("open", "Open"), ("close", "Close"),
            ("remove_boards", "Remove boards"), ("toggle_switch", "Toggle switch"),
            ("set_valve", "Set valve"), ("deploy_ladder", "Deploy ladder"),
            ("enter_locker", "Enter locker"), ("exit_locker", "Exit locker"),
        ):
            ttk.Button(wbtn, text=label, command=lambda o=op: self._do_world_op(o)).pack(side="left", padx=(0, 4))

    def _build_cutscene_tab(self):
        tab = ttk.Frame(self.notebook, padding=10)
        self.notebook.add(tab, text="Cutscenes & Barrier")

        picker = ttk.LabelFrame(tab, text="Campaign boundary (all 15 boundaries)", padding=8)
        picker.pack(fill="x")
        row = ttk.Frame(picker)
        row.pack(fill="x")
        boundary_ids = [spec.boundary_id for spec in BOUNDARY_LIST]
        ttk.Combobox(row, textvariable=self.selected_boundary, values=boundary_ids,
                     state="readonly", width=14).pack(side="left", padx=(0, 8))
        ttk.Button(row, text="Trigger boundary", style="Primary.TButton",
                   command=lambda: self.controller.cutscene_op("trigger", boundary_id=self.selected_boundary.get())).pack(side="left", padx=(0, 6))
        ttk.Button(row, text="Check timeout", command=lambda: self.controller.cutscene_op("check_timeout")).pack(side="left", padx=(0, 6))
        ttk.Button(row, text="Retry checkpoint", command=lambda: self.controller.cutscene_op("retry_checkpoint")).pack(side="left")
        ttk.Label(picker, textvariable=self.boundary_meta, wraplength=1030, justify="left").pack(anchor="w", pady=(6, 0))

        active_box = ttk.LabelFrame(tab, text="Active transition barrier", padding=8)
        active_box.pack(fill="x", pady=(8, 0))
        ttk.Label(active_box, textvariable=self.transition_summary, wraplength=1030, justify="left").pack(anchor="w")
        abtn = ttk.Frame(active_box)
        abtn.pack(fill="x", pady=(6, 0))
        for op, label in (("ready", "Ready"), ("loaded", "Loaded"), ("ack", "ACK"), ("skip", "Skip")):
            ttk.Button(abtn, text=label, command=lambda o=op: self.controller.cutscene_op(o)).pack(side="left", padx=(0, 6))

        bcols = ("name", "status", "barrier", "queued", "input_locked", "camera_mode", "audio_state")
        self.barrier_tree = ttk.Treeview(tab, columns=bcols, show="headings", height=7)
        for key, label, width in (
            ("name", "Player", 130), ("status", "Conn", 95), ("barrier", "Barrier State", 100),
            ("queued", "Late-Join Queued", 115), ("input_locked", "Input Locked", 95),
            ("camera_mode", "Camera", 110), ("audio_state", "Audio", 110),
        ):
            self.barrier_tree.heading(key, text=label)
            self.barrier_tree.column(key, width=width, minwidth=60, stretch=(key == "name"))
        self.barrier_tree.pack(fill="both", expand=True, pady=(8, 0))

    def _build_market_finale_tab(self):
        tab = ttk.Frame(self.notebook, padding=10)
        self.notebook.add(tab, text="Supermarket & Finale")

        market = ttk.LabelFrame(tab, text="Fear Supermarket Cart & Checkout", padding=8)
        market.pack(fill="x")
        ttk.Label(market, textvariable=self.cart_summary, wraplength=1030, justify="left").pack(anchor="w")
        mrow = ttk.Frame(market)
        mrow.pack(fill="x", pady=(6, 0))
        ttk.Combobox(mrow, textvariable=self.cart_item_choice, values=sorted(SUPERMARKET_ITEM_IDS),
                     state="readonly", width=16).pack(side="left", padx=(0, 6))
        ttk.Button(mrow, text="Add to cart", command=lambda: self.controller.cart_op("add", item_id=self.cart_item_choice.get())).pack(side="left", padx=(0, 4))
        ttk.Button(mrow, text="Remove", command=lambda: self.controller.cart_op("remove", item_id=self.cart_item_choice.get())).pack(side="left", padx=(0, 10))
        ttk.Button(mrow, text="Checkout", style="Primary.TButton", command=lambda: self.controller.cart_op("checkout")).pack(side="left", padx=(0, 6))
        ttk.Button(mrow, text="Capture / Reset cart", style="Danger.TButton", command=lambda: self.controller.cart_op("reset", reason="shopper_capture")).pack(side="left")

        finale = ttk.LabelFrame(tab, text="Finale-1 (Giant Neighbor) & Finale-2 (Young Nicky)", padding=8)
        finale.pack(fill="x", pady=(10, 0))
        ttk.Label(finale, textvariable=self.finale_summary, wraplength=1030, justify="left").pack(anchor="w")
        frow = ttk.Frame(finale)
        frow.pack(fill="x", pady=(6, 0))
        ttk.Combobox(frow, textvariable=self.finale_device, values=FINALE_DEVICE_IDS,
                     state="readonly", width=32).pack(side="left", padx=(0, 6))
        ttk.Button(frow, text="Activate device", command=lambda: self.controller.finale_op("activate_device", device_id=self.finale_device.get().strip())).pack(side="left", padx=(0, 4))
        ttk.Button(frow, text="Enter upper house", command=lambda: self.controller.finale_op("enter_upper_house")).pack(side="left", padx=(0, 10))
        ttk.Button(frow, text="Advance defense phase", command=lambda: self.controller.finale_op("advance_defense")).pack(side="left", padx=(0, 4))
        ttk.Button(frow, text="Complete Finale", style="Primary.TButton", command=lambda: self.controller.finale_op("complete")).pack(side="left")

    def _build_modifiers_tab(self):
        tab = ttk.Frame(self.notebook, padding=10)
        self.notebook.add(tab, text="Neighbor Modifiers")

        box = ttk.LabelFrame(tab, text="Host-controlled Neighbor AI settings (read-only for guests)", padding=10)
        box.pack(fill="x")
        ttk.Label(box, textvariable=self.mod_notice, style="Accent.TLabel", wraplength=1000).pack(anchor="w", pady=(0, 6))

        grid = ttk.Frame(box)
        grid.pack(fill="x")
        ttk.Label(grid, text="Speed preset").grid(row=0, column=0, sticky="w")
        self.mod_preset_cb = ttk.Combobox(grid, textvariable=self.mod_speed_preset, values=tuple(NEIGHBOR_SPEED_PRESETS.keys()), state="readonly", width=10)
        self.mod_preset_cb.grid(row=0, column=1, sticky="w", padx=(6, 16))
        self.mod_preset_cb.bind("<<ComboboxSelected>>", lambda _: self.mod_speed_mult.set(str(NEIGHBOR_SPEED_PRESETS.get(self.mod_speed_preset.get(), 1.0))))
        ttk.Label(grid, text="Speed multiplier (0.5-2.0)").grid(row=0, column=2, sticky="w")
        self.mod_speed_entry = ttk.Entry(grid, textvariable=self.mod_speed_mult, width=7)
        self.mod_speed_entry.grid(row=0, column=3, sticky="w", padx=(6, 16))
        self.mod_second_cb = ttk.Checkbutton(grid, text="Second Neighbor (suspended during cutscenes)", variable=self.mod_second_neighbor)
        self.mod_second_cb.grid(row=0, column=4, sticky="w")

        ttk.Label(grid, text="Detection range").grid(row=1, column=0, sticky="w", pady=(6, 0))
        self.mod_det_entry = ttk.Entry(grid, textvariable=self.mod_detection, width=7)
        self.mod_det_entry.grid(row=1, column=1, sticky="w", padx=(6, 16), pady=(6, 0))
        ttk.Label(grid, text="Reaction time").grid(row=1, column=2, sticky="w", pady=(6, 0))
        self.mod_react_entry = ttk.Entry(grid, textvariable=self.mod_reaction, width=7)
        self.mod_react_entry.grid(row=1, column=3, sticky="w", padx=(6, 16), pady=(6, 0))
        ttk.Label(grid, text="Chase persistence").grid(row=1, column=4, sticky="w", pady=(6, 0))
        self.mod_chase_entry = ttk.Entry(grid, textvariable=self.mod_chase, width=7)
        self.mod_chase_entry.grid(row=1, column=5, sticky="w", padx=(6, 0), pady=(6, 0))

        self.mod_apply_btn = ttk.Button(box, text="Apply modifiers (host only)", style="Primary.TButton", command=self._apply_modifiers)
        self.mod_apply_btn.pack(anchor="w", pady=(10, 0))

        nbox = ttk.LabelFrame(tab, text="Active Neighbor actors (host simulation controls)", padding=8)
        nbox.pack(fill="both", expand=True, pady=(8, 0))
        self.neighbors_tree = ttk.Treeview(nbox, columns=("id", "role", "active", "state", "zone"), show="headings", height=4)
        for key, label, width in (("id", "Actor ID", 140), ("role", "Role", 110), ("active", "Active", 66), ("state", "AI State", 110), ("zone", "Zone", 150)):
            self.neighbors_tree.heading(key, text=label)
            self.neighbors_tree.column(key, width=width, minwidth=60, stretch=(key == "zone"))
        self.neighbors_tree.pack(fill="both", expand=True)
        nbtns = ttk.Frame(nbox)
        nbtns.pack(fill="x", pady=(6, 0))
        self.catch_btn = ttk.Button(nbtns, text="Simulate Story Catch (self)", command=lambda: self.controller.neighbor_op("catch", target_player_id=self.controller.player_id))
        self.dual_catch_btn = ttk.Button(nbtns, text="Simulate Dual-Neighbor Catch (self)", command=lambda: self.controller.neighbor_op("dual_catch", target_player_id=self.controller.player_id))
        self.catch_btn.pack(side="left", padx=(0, 6))
        self.dual_catch_btn.pack(side="left")

    def _build_diagnostics_tab(self):
        tab = ttk.Frame(self.notebook, padding=10)
        self.notebook.add(tab, text="Diagnostics & Trace")
        ttk.Label(tab, textvariable=self.diagnostics_summary, wraplength=1040, justify="left").pack(anchor="w")
        bar = ttk.Frame(tab)
        bar.pack(fill="x", pady=(6, 6))
        ttk.Button(bar, text="Fetch server trace", command=lambda: self.controller.fetch_diagnostics()).pack(side="left", padx=(0, 6))
        ttk.Button(bar, text="Force Full Resync", command=lambda: self.controller.request_full_snapshot(reason="diagnostics")).pack(side="left", padx=(0, 6))
        ttk.Button(bar, text="Export scrubbed bundle...", command=self.open_stability_tools).pack(side="left")

        self.trace_text = tk.Text(tab, wrap="word", height=16, bg="#21191b", fg="#f6e5cb", font=("Consolas", 9), state="disabled")
        scroll = ttk.Scrollbar(tab, command=self.trace_text.yview)
        self.trace_text.configure(yscrollcommand=scroll.set)
        self.trace_text.pack(side="left", fill="both", expand=True)
        scroll.pack(side="right", fill="y")

    # ------------------------------------------------------------------
    # Actions & rendering
    # ------------------------------------------------------------------

    def open_stability_tools(self):
        from stability_ui import open_stability_tools

        try:
            open_stability_tools(self.root, trace_provider=self.controller.get_exportable_traces)
        except TypeError:
            open_stability_tools(self.root)

    def address_changed(self, *_):
        self.password.set("")
        self.controller.set_address(self.address.get())
        children = self.listing.get_children()
        if children:
            self.listing.delete(*children)
        self.status.set(self.controller.status_message)
        self.update_buttons()

    def toggle(self):
        if self.enabled.get():
            self.controller.enabled = True
            self.multiplayer.pack(fill="both", expand=True)
            self.refresh()
        elif self.controller.joined or self.controller.is_slot_busy("session"):
            self.enabled.set(True)
            self.status.set("Leave the lobby and let the current session request finish before turning it off.")
        else:
            self.password.set("")
            self.controller.enabled = False
            self.controller.cancel_all(pause_reconnect=True)
            self.multiplayer.pack_forget()
            self.status.set("Multiplayer lobby turned off.")

    def apply_filters(self):
        self.controller.set_filters(
            region=self.filter_region.get(),
            q=self.filter_q.get(),
            access=self.filter_access.get(),
            act=self.filter_act.get(),
            compatible_only=self.filter_compat.get(),
        )
        self.refresh()

    def retry(self):
        self.controller.retry_last()
        self.update_buttons()

    def cancel_pending(self):
        self.controller.cancel_all(pause_reconnect=True)
        self.status.set(self.controller.status_message)
        self.update_buttons()

    def refresh(self, automatic: bool = False):
        self.controller.player_name = self.player.get()
        self.controller.steam_id = self.steam_id.get()
        self.controller.refresh(automatic=automatic)
        self.update_buttons()

    def create(self):
        pw = self.password.get()
        self.password.set("")  # Clear immediately so passwords never linger on error!
        self.controller.player_name = self.player.get()
        self.controller.steam_id = self.steam_id.get()
        try:
            cap = int(self.capacity.get())
        except ValueError:
            self.status.set("Capacity must be an integer between 2 and 16.")
            return
        friends = [s.strip() for s in self.allowed_friends.get().split(",") if s.strip()]
        speed_preset = self.create_speed.get()
        mods = {
            "speed_preset": speed_preset,
            "speed_multiplier": NEIGHBOR_SPEED_PRESETS.get(speed_preset, 1.0),
            "second_neighbor_enabled": bool(self.create_second_neighbor.get()),
        }
        self.controller.create_lobby(
            name=self.name.get(),
            act=int(self.act.get()),
            visibility=self.access.get(),
            password=pw if self.access.get() == "Password only" else None,
            capacity=cap,
            region=self.region.get(),
            allowed_friends=friends if self.access.get() == "Friends only" else None,
            modifiers=mods,
        )
        self.update_buttons()

    def join(self):
        selected = self.listing.selection()
        if not selected:
            return
        lobby_id = selected[0]
        lobby = self.controller.available.get(lobby_id)
        if not lobby:
            self.status.set("Selected lobby is no longer listed. Refresh and try again.")
            return
        self.controller.player_name = self.player.get()
        self.controller.steam_id = self.steam_id.get()
        submitted_addr = self.controller.address
        if lobby.get("visibility") == "password":
            def submit_pw(pw: str) -> None:
                if self.controller.address == submitted_addr and not self.controller.closing:
                    self.controller.join_lobby(lobby_id, password=pw)

            _InlinePromptDialog(
                self.root,
                "Join lobby",
                f"Enter password for '{lobby.get('name', lobby_id)}':",
                secret=True,
                on_submit=submit_pw,
            )
            return
        self.controller.join_lobby(lobby_id)
        self.update_buttons()

    def post(self, action: str, **payload: Any):
        self.controller.post_action(action, **payload)
        self.update_buttons()

    def ready(self):
        me = self.controller.self_member()
        if me is None:
            self.status.set("Refreshing roster before updating ready state...")
            self.refresh()
            return
        self.controller.set_ready(not bool(me.get("ready")))

    def checkpoint(self):
        _InlinePromptDialog(
            self.root,
            "Simulation checkpoint",
            "Checkpoint name:",
            on_submit=lambda val: self.controller.set_checkpoint(val.strip()) if val.strip() else None,
        )

    def leave(self):
        self.controller.leave_lobby()
        self.update_buttons()

    def _do_item_op(self, op: str):
        sel = self.items_tree.selection()
        if not sel:
            self.status.set("Select an item first.")
            return
        item_id = sel[0]
        item = self.controller.local_items.get(item_id) or {}
        target_id = item.get("target_object_id") if op == "use" else None
        self.controller.item_op(op, item_id, target_id=target_id)

    def _do_world_op(self, op: str):
        sel = self.world_tree.selection()
        if not sel:
            self.status.set("Select a world object first.")
            return
        self.controller.world_op(sel[0], op)

    def _apply_modifiers(self):
        try:
            mods = {
                "speed_preset": self.mod_speed_preset.get(),
                "speed_multiplier": float(self.mod_speed_mult.get()),
                "second_neighbor_enabled": bool(self.mod_second_neighbor.get()),
                "detection_range": float(self.mod_detection.get()),
                "reaction_time": float(self.mod_reaction.get()),
                "chase_persistence": float(self.mod_chase.get()),
            }
        except ValueError:
            self.status.set("Neighbor modifier values must be valid numbers.")
            return
        self.controller.update_modifiers(**mods)

    def _update_boundary_meta(self):
        spec = BOUNDARIES.get(self.selected_boundary.get())
        if not spec:
            self.boundary_meta.set("")
            return
        self.boundary_meta.set(
            f"{spec.title} (Act {spec.act}, zone: {spec.zone}) | Trigger: {spec.trigger_rule} | "
            f"Barrier: {spec.barrier_mode} | Timeout: {spec.wait_timeout_seconds:.0f}s | "
            f"Story Neighbor only: {spec.requires_story_neighbor_only} | Late join: {spec.late_join_policy}\n"
            f"{spec.description}"
        )

    def _on_lobby_select(self):
        self.update_buttons()
        sel = self.listing.selection()
        if not sel:
            self.lobby_preview.set("Select a lobby to inspect host modifiers, build compatibility, and checkpoint.")
            return
        lobby = self.controller.available.get(sel[0])
        if not lobby:
            return
        mods = lobby.get("modifiers") if isinstance(lobby.get("modifiers"), dict) else DEFAULT_NEIGHBOR_MODIFIERS
        compat = "Compatible" if lobby.get("compatible", True) else "INCOMPATIBLE"
        cp = lobby.get("checkpoint") or "None"
        self.lobby_preview.set(
            f"{lobby.get('name')} | Host: {lobby.get('host', '?')} | {compat} "
            f"(proto {lobby.get('protocol_version', '?')}, build {lobby.get('steam_build_id', '?')}) | "
            f"Checkpoint: {cp}\n"
            f"Modifiers — Speed: {mods.get('speed_preset', 'default')} ({mods.get('speed_multiplier', 1.0)}x) | "
            f"Second Neighbor: {'ON' if mods.get('second_neighbor_enabled') else 'OFF'} | "
            f"Detect: {mods.get('detection_range', 1.0)}x | React: {mods.get('reaction_time', 1.0)}x | "
            f"Chase: {mods.get('chase_persistence', 1.0)}x"
        )

    def update_buttons(self):
        ctrl = self.controller
        joined = ctrl.joined
        me = ctrl.self_member()
        is_host = bool(me.get("is_host", me.get("host"))) if me else ctrl.is_host
        started = bool(ctrl.current_lobby and ctrl.current_lobby.get("started"))
        self.ready_button.configure(text="Unready" if me and me.get("ready") else "Ready")
        session_busy = ctrl.is_slot_busy("session")

        for widget, allowed in (
            (self.address_entry, not joined),
            (self.player_entry, not joined),
            (self.steam_id_entry, not joined),
            (self.refresh_button, True),
            (self.cancel_button, ctrl.busy),
            (self.create_button, not joined and not session_busy),
            (self.password_entry, not joined and self.access.get() == "Password only"),
            (self.friends_allow_entry, not joined and self.access.get() == "Friends only"),
            (self.join_button, not joined and bool(self.listing.selection()) and not session_busy),
            (self.ready_button, joined and not is_host and not started and not session_busy),
            (self.start_button, ctrl.can_start() and not session_busy),
            (self.checkpoint_button, joined and is_host and started),
            (self.leave_button, joined and not ctrl.is_slot_busy("leave")),
            (self.force_death_button, joined and not ctrl.is_slot_busy("recovery")),
            (self.water_enter_btn, joined),
            (self.water_exit_btn, joined),
            (self.resync_button, joined),
            (self.friend_add_btn, joined and is_host),
            (self.friend_rm_btn, joined and is_host),
            (self.friend_blk_btn, joined and is_host),
            (self.mod_apply_btn, joined and is_host),
            (self.catch_btn, joined and is_host),
            (self.dual_catch_btn, joined and is_host),
        ):
            widget.state(["!disabled"] if allowed else ["disabled"])

        mod_state = "normal" if (joined and is_host) else "disabled"
        for entry in (self.mod_speed_entry, self.mod_det_entry, self.mod_react_entry, self.mod_chase_entry):
            entry.configure(state=mod_state)
        self.mod_preset_cb.configure(state="readonly" if (joined and is_host) else "disabled")
        self.mod_second_cb.state(["!disabled"] if (joined and is_host) else ["disabled"])

    def _render_list(self):
        available = self.controller.available
        list_key = tuple(
            (lid, l.get("name"), l.get("host"), l.get("act"), l.get("region"), l.get("visibility"),
             l.get("players"), l.get("capacity"), l.get("compatible"), l.get("started"), l.get("state_rev"))
            for lid, l in available.items()
        )
        if list_key == self._last_list_key:
            return
        self._last_list_key = list_key
        selected = self.listing.selection()
        existing = list(self.listing.get_children())
        if existing != list(available.keys()):
            if existing:
                self.listing.delete(*existing)
            for lid, lobby in available.items():
                self.listing.insert("", "end", iid=lid, values=self._lobby_row(lobby))
        else:
            for lid, lobby in available.items():
                self.listing.item(lid, values=self._lobby_row(lobby))
        if selected and selected[0] in available:
            self.listing.selection_set(selected)

    @staticmethod
    def _lobby_row(lobby: dict[str, Any]) -> tuple[Any, ...]:
        return (
            lobby.get("name", "?"),
            lobby.get("host", "?"),
            lobby.get("act", "?"),
            lobby.get("region", DEFAULT_REGION),
            format_access_label(lobby.get("visibility")),
            f"{lobby.get('players', 0)}/{lobby.get('capacity', 4)}",
            "OK" if lobby.get("compatible", True) else "NO",
            "Started" if lobby.get("started") else "Waiting",
        )

    def _render_items(self):
        sel = self.items_tree.selection()
        children = self.items_tree.get_children()
        if children:
            self.items_tree.delete(*children)
        snap = self.controller.snapshot or {}
        cur_act = snap.get("act")
        players = snap.get("players") if isinstance(snap.get("players"), dict) else {}
        items = list(self.controller.local_items.values())
        # Sort objective-critical Act 1 Red Key first, then act + name.
        items.sort(key=lambda i: (i.get("item_id") != "item_a1_red_key", i.get("act", 99), str(i.get("name", ""))))
        for item in items:
            if self.item_filter_act.get() and cur_act is not None and item.get("act") != cur_act:
                continue
            owner_id = item.get("owner_player_id")
            owner_name = players.get(owner_id, {}).get("name", owner_id) if owner_id else "-"
            iid = str(item.get("item_id", ""))
            if not iid:
                continue
            self.items_tree.insert("", "end", iid=iid, values=(
                iid, item.get("name", iid), item.get("act", "?"), item.get("state", "?"),
                owner_name, item.get("location", "-"),
                "YES" if item.get("visible", False) else "NO",
                item.get("revision", item.get("rev", 0)),
            ))
        if sel and self.items_tree.exists(sel[0]):
            self.items_tree.selection_set(sel)

    def _render_world(self):
        sel = self.world_tree.selection()
        children = self.world_tree.get_children()
        if children:
            self.world_tree.delete(*children)
        snap = self.controller.snapshot or {}
        objs = snap.get("world_objects") if isinstance(snap.get("world_objects"), dict) else {}
        for oid in sorted(objs.keys()):
            obj = objs[oid]
            if not isinstance(obj, dict):
                continue
            self.world_tree.insert("", "end", iid=oid, values=(
                oid, obj.get("name", oid), obj.get("kind", "-"), obj.get("act", "?"),
                "YES" if obj.get("locked") else "no",
                "YES" if obj.get("open") else "no",
                "YES" if obj.get("intact", True) else "NO",
                "YES" if obj.get("activated") else "no",
            ))
        if sel and self.world_tree.exists(sel[0]):
            self.world_tree.selection_set(sel)

    def _render_session(self):
        ctrl = self.controller
        short_hash = ctrl.state_hash[:10] if ctrl.state_hash else "-"
        self.sync_badge.set(
            f"Sync: {ctrl.sync_status.upper()} | rev={ctrl.state_rev if ctrl.state_rev >= 0 else '-'} | "
            f"hash={short_hash} | stale={ctrl.stale_dropped_count} | resync={ctrl.resync_count}"
        )
        if not ctrl.joined or not ctrl.current_lobby:
            if self._last_render_key is None:
                return
            self._last_render_key = None
            self.session.set("Choose a lobby or create one.")
            for tree in (self.roster_tree, self.items_tree, self.world_tree, self.barrier_tree, self.neighbors_tree):
                ch = tree.get_children()
                if ch:
                    tree.delete(*ch)
            self.transition_summary.set("No active cutscene or transition barrier.")
            self.cart_summary.set("Cart empty.")
            self.finale_summary.set("Finale not started.")
            self.mod_notice.set("Join a lobby to inspect Neighbor modifiers.")
            return

        lobby = ctrl.current_lobby
        snap = ctrl.snapshot or {}
        render_key = (
            ctrl.session_id,
            ctrl.state_rev,
            ctrl.state_hash,
            ctrl.sync_status,
            ctrl.queued_for_transition,
            ctrl.last_conflict_message,
            ctrl.last_checkout_message,
            str(ctrl.last_force_death_outcome),
            ctrl._seq_counter,
            len(ctrl.server_trace_events),
            bool(lobby.get("started")),
            lobby.get("checkpoint"),
            len(lobby.get("members") or ()),
            tuple((m.get("name"), m.get("ready"), m.get("status")) for m in (lobby.get("members") or ())),
        )
        if render_key == self._last_render_key:
            return
        self._last_render_key = render_key
        roster = ctrl.get_roster()
        members_inline = ", ".join(
            str(m.get("name", "?")) + (" (host)" if m.get("is_host", m.get("host")) else " (ready)" if m.get("ready") else "")
            for m in roster
        )
        state = "Simulation started" if lobby.get("started") else "Waiting for guests"
        checkpoint = f" | Checkpoint: {lobby.get('checkpoint')}" if lobby.get("checkpoint") else ""
        boundary = f" | Boundary: {snap.get('current_boundary', lobby.get('current_boundary', '-'))}"
        queued_banner = " | QUEUED FOR SAFE CHECKPOINT" if ctrl.queued_for_transition else ""
        self.session.set(
            f"{lobby.get('name', '?')} | Act {snap.get('act', lobby.get('act', '?'))} | {state}"
            f"{checkpoint}{boundary}{queued_banner}\n"
            f"Players ({len(roster)}/{lobby.get('capacity', 4)}): {members_inline}"
        )

        # Roster & barrier trees
        for tree in (self.roster_tree, self.barrier_tree):
            ch = tree.get_children()
            if ch:
                tree.delete(*ch)
        for m in roster:
            pid = str(m.get("player_id") or m.get("name") or id(m))
            wobble = "WOBBLE" if (m.get("in_water") or m.get("water_wobble")) else "dry"
            pstate = "Queued" if m.get("queued_for_transition") else ("Respawn" if m.get("respawning") else ("Caught" if m.get("caught") else "OK"))
            held = m.get("carried_item_id") or "-"
            if held in ctrl.local_items:
                held = ctrl.local_items[held].get("name", held)
            self.roster_tree.insert("", "end", iid=f"r:{pid}", values=(
                m.get("name", "?"),
                "Host" if m.get("is_host", m.get("host")) else "Guest",
                m.get("status", "connected"),
                f"A{m.get('act', snap.get('act', '?'))}/{m.get('zone', '-')}",
                "Yes" if m.get("ready") else "No",
                wobble,
                pstate,
                format_ability_summary(m.get("abilities")),
                held,
                m.get("barrier_state", "none"),
                format_lock_summary(m),
            ))
            self.barrier_tree.insert("", "end", iid=f"b:{pid}", values=(
                m.get("name", "?"),
                m.get("status", "connected"),
                m.get("barrier_state", "none"),
                "YES" if m.get("queued_for_transition") else "no",
                "LOCKED" if m.get("input_locked") else "free",
                m.get("camera_mode", "gameplay"),
                m.get("audio_state", "normal"),
            ))

        # Force Death status
        rec = snap.get("recovery") if isinstance(snap.get("recovery"), dict) else {}
        if rec.get("transition_locked"):
            self.force_death_info.set(f"Deferred during transition ({rec.get('lock_reason', 'unsafe transition')}). Requesting queues recovery safely.")
        elif ctrl.last_force_death_outcome:
            out = ctrl.last_force_death_outcome
            self.force_death_info.set(f"Last Force Death #{out.get('request_id')}: {out.get('status')} {out.get('reason') or ''}".strip())
        else:
            self.force_death_info.set("Ready. Simulate being caught by the Neighbor.")

        # Items feedback
        if ctrl.last_conflict_message:
            self.item_feedback.set(ctrl.last_conflict_message)
        elif ctrl.sync_status in ("mismatch", "resyncing"):
            self.item_feedback.set(f"Mismatch detected ({ctrl.last_mismatch_reason}) — auto-resyncing from server!")
        else:
            self.item_feedback.set("Items render exclusively from authoritative server state + state_hash.")

        # Cutscene active summary
        cutscene = snap.get("cutscene") if isinstance(snap.get("cutscene"), dict) else {}
        active = cutscene.get("active")
        if isinstance(active, dict):
            queued_list = active.get("late_join_queued") or []
            rem = active.get("remaining_s", active.get("remaining_seconds", "?"))
            self.transition_summary.set(
                f"ACTIVE: {active.get('boundary_id')} | transition_id={active.get('transition_id')} | "
                f"epoch={active.get('epoch')} | status={active.get('status')} | timeout_rem={rem}s | "
                f"story_neighbor_only={active.get('story_neighbor_only', active.get('requires_story_neighbor_only', True))} | "
                f"late_join_queued={len(queued_list)}"
            )
        else:
            last = cutscene.get("last_completed")
            if isinstance(last, dict):
                detail = last.get("status") or last.get("outcome") or "done"
                fb = f", fallback={last['fallback_reason']}" if last.get("fallback_reason") else ""
                self.transition_summary.set(f"Idle. Last completed: {last.get('boundary_id')} ({detail}{fb}).")
            else:
                self.transition_summary.set("No active cutscene or transition barrier.")

        # Supermarket cart
        cart = snap.get("cart") if isinstance(snap.get("cart"), dict) else {}
        slots = cart.get("slots") or []
        slot_labels = [
            f"{s.get('item_id', '?')}" if isinstance(s, dict) else str(s)
            for s in slots
        ]
        req_items = cart.get("required_items") or sorted(SUPERMARKET_REQUIRED_ITEMS)
        extra = f" | {ctrl.last_checkout_message}" if ctrl.last_checkout_message else ""
        self.cart_summary.set(
            f"Cart ({len(slot_labels)} items): {', '.join(slot_labels) if slot_labels else 'empty'}\n"
            f"Required: {', '.join(req_items)} | Status: {cart.get('checkout_status', 'idle')} | Resets: {cart.get('reset_count', 0)}{extra}"
        )

        # Finale
        fin = snap.get("finale") if isinstance(snap.get("finale"), dict) else {}
        upper_in = fin.get("finale_1_players_in_upper_house") or []
        self.finale_summary.set(
            f"Finale-1 hits: {fin.get('finale_1_hits', 0)}/{fin.get('finale_1_required_hits', FINALE_1_REQUIRED_HITS)} "
            f"(upper house unlocked: {fin.get('finale_1_upper_house_unlocked', False)}, inside: {len(upper_in)}) | "
            f"Finale-2 defense phases: {fin.get('finale_2_defense_phase', fin.get('finale_2_phase', 0))}/"
            f"{fin.get('finale_2_required_phases', FINALE_2_REQUIRED_DEFENSE_PHASES)} "
            f"| Closing door: {fin.get('finale_2_closing_door_unlocked', False)} "
            f"| Credits committed: {fin.get('finale_2_credits_committed', fin.get('completed', False))}"
        )

        # Neighbors & modifiers
        mods = snap.get("modifiers") if isinstance(snap.get("modifiers"), dict) else {}
        neighbors = snap.get("neighbors") if isinstance(snap.get("neighbors"), dict) else {}
        me = ctrl.self_member()
        is_host = bool(me.get("is_host", me.get("host"))) if me else ctrl.is_host
        notice_parts = []
        if not is_host:
            notice_parts.append("Read-only for guests (host controls shared Neighbor settings).")
        if neighbors.get("story_neighbor_only") or neighbors.get("second_neighbor_suspended"):
            notice_parts.append("NOTICE: Second Neighbor is SUSPENDED during this cutscene/puzzle/minigame (single Story Neighbor active).")
        self.mod_notice.set(" ".join(notice_parts) if notice_parts else "Host controls active.")

        if mods and (ctrl.state_rev != self._last_rendered_rev or ctrl.session_id != self._last_rendered_session):
            self.mod_speed_preset.set(str(mods.get("speed_preset", "default")))
            self.mod_speed_mult.set(str(mods.get("speed_multiplier", 1.0)))
            self.mod_second_neighbor.set(bool(mods.get("second_neighbor_enabled", False)))
            self.mod_detection.set(str(mods.get("detection_range", 1.0)))
            self.mod_reaction.set(str(mods.get("reaction_time", 1.0)))
            self.mod_chase.set(str(mods.get("chase_persistence", 1.0)))

        ch = self.neighbors_tree.get_children()
        if ch:
            self.neighbors_tree.delete(*ch)
        actors = neighbors.get("actors") if isinstance(neighbors.get("actors"), dict) else {}
        for nid, actor in actors.items():
            if not isinstance(actor, dict):
                continue
            self.neighbors_tree.insert("", "end", iid=str(nid), values=(
                nid, actor.get("role", "story"), "YES" if actor.get("active", True) else "suspended",
                actor.get("ai_state", "patrol"), actor.get("zone", "-"),
            ))

        self._render_items()
        self._render_world()
        self._render_diagnostics()
        self._last_rendered_rev = ctrl.state_rev
        self._last_rendered_session = ctrl.session_id

    def _render_diagnostics(self):
        ctrl = self.controller
        snap = ctrl.snapshot or {}
        hashes = snap.get("hashes") if isinstance(snap.get("hashes"), dict) else {}
        hash_line = ", ".join(f"{k}={str(v)[:8]}" for k, v in sorted(hashes.items())) or "-"
        self.diagnostics_summary.set(
            f"session={ctrl.session_id or '-'} | rev={ctrl.state_rev} | epoch={ctrl.epoch} | "
            f"state_hash={str(ctrl.state_hash or '-')[:12]} | stale_dropped={ctrl.stale_dropped_count} | "
            f"mismatches={ctrl.mismatch_count} | resyncs={ctrl.resync_count}\n"
            f"Subsystem hashes: {hash_line}"
        )
        events = ctrl.get_exportable_traces()[-60:]
        content = "\n".join(json.dumps(e, ensure_ascii=True) for e in events) or "No trace events recorded yet."
        self.trace_text.configure(state="normal")
        self.trace_text.delete("1.0", "end")
        self.trace_text.insert("1.0", content)
        self.trace_text.configure(state="disabled")

    def tick(self):
        self.tick_handle = None
        if self.controller.closing:
            self.controller.drain_events()
            if not self.controller.is_slot_busy("leave"):
                if self.root.winfo_exists():
                    self.root.destroy()
                return
            if self.root.winfo_exists():
                self.tick_handle = self.root.after(80, self.tick)
            return
        self.controller.tick()
        self.status.set(self.controller.status_message)
        self._render_list()
        self._render_session()
        self.update_buttons()
        if self.root.winfo_exists():
            self.tick_handle = self.root.after(80, self.tick)

    def cancel_tick(self, event):
        if event.widget is self.root:
            if self.tick_handle is not None:
                self.root.after_cancel(self.tick_handle)
                self.tick_handle = None
            if self._close_handle is not None:
                self.root.after_cancel(self._close_handle)
                self._close_handle = None

    def close(self):
        self.password.set("")
        if self.controller.joined and not self.controller.is_slot_busy("leave"):
            self.controller.closing = True
            self.controller.leave_lobby()
            # Bound close wait so a hung server never traps the user.
            if self._close_handle is None and self.root.winfo_exists():
                self._close_handle = self.root.after(600, self._force_destroy)
        else:
            self.controller.close()
            if self.root.winfo_exists():
                self.root.destroy()

    def _force_destroy(self):
        self._close_handle = None
        if self.root.winfo_exists():
            self.controller.close()
            self.root.destroy()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--address", default=DEFAULT_ADDRESS, help="Lobby service address.")
    parser.add_argument("--player", default="Player", help="Initial display name.")
    parser.add_argument("--local", action="store_true", help="Start a temporary loopback lobby service.")
    args = parser.parse_args()
    service = None
    if args.local:
        from server import create_server

        service = create_server("127.0.0.1", 0)
        threading.Thread(target=service.serve_forever, daemon=True).start()
        args.address = f"127.0.0.1:{service.server_port}"
    try:
        root = tk.Tk()
        LobbyClient(root, args.address, args.player)
        root.mainloop()
    finally:
        if service:
            service.shutdown()
            service.server_close()


if __name__ == "__main__":
    main()
