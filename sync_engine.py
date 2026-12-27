"""Host-authoritative N-player campaign synchronization engine for Kaffeins Patches.

Supports 2, 3, 4+ players with:
- Canonical item/entity registry (solving Act 1 Red Key & visibility mismatches)
  with deterministic derived visibility, atomic single-winner pickup/drop/place/use,
  and safe item release on disconnect, lease expiry, catch, or Force Death.
- Monotonic state_rev, epoch, deterministic SHA-256 state_hash & subsystem hashes,
  compact delta ring buffer, and automatic full-snapshot resync on gap or hash mismatch.
- Cutscene & transition barrier coordinator across all 15 CAMPAIGN-QA boundaries
  with host-owned transition_id + epoch, strict stale/duplicate/wrong-world rejection,
  configurable wait timeout with fallback reason, disconnect auto-release, late-join
  safe-checkpoint queueing, and per-player input/camera/audio restoration.
- Shared doors, locks, switches, boards, valves, pool water level, moving props,
  Fear School lockers, and Act 2 alternate escape routes (monotonic, commit-once).
- Fear Supermarket canonical cart slots, checkout validation, and capture/reset.
- Strictly per-player scoped water/underwater wobble and persistent abilities.
- Host-only Neighbor AI modifiers, Second Neighbor auto-suspension during story
  cutscenes/puzzles/minigames, and dual-Neighbor catch deduplication.
- Integrated PersonalRecovery (Force Death) for N players.
- Finale-1 (Giant Neighbor devices/hits) & Finale-2 (Young Nicky defense/commit-once).
- Privacy-scrubbed structured diagnostics trace ring buffer.
"""

from __future__ import annotations

from collections import deque
from copy import deepcopy
from dataclasses import dataclass, field
from datetime import datetime, timezone
import hashlib
import json
import math
import os
from pathlib import Path
import re
import sys
import threading
from time import monotonic
import traceback
from typing import Any, Callable

from campaign_data import (
    ABILITY_SPECS,
    ACT_INITIAL_BOUNDARY,
    ACT_INITIAL_SPAWN,
    BOUNDARIES,
    DEFAULT_NEIGHBOR_MODIFIERS,
    FINALE_1_REQUIRED_HITS,
    FINALE_2_REQUIRED_DEFENSE_PHASES,
    ITEM_LIST,
    ITEM_SPECS,
    MOD_VERSION,
    NEIGHBOR_MODIFIER_BOUNDS,
    NEIGHBOR_SPEED_PRESETS,
    PROTOCOL_VERSION,
    SUPERMARKET_CART_MAX_SLOTS,
    SUPERMARKET_ITEM_IDS,
    SUPERMARKET_REQUIRED_ITEMS,
    TARGET_STEAM_BUILD_ID,
    VALID_ABILITIES,
    VALID_ACTS,
    WORLD_OBJECT_LIST,
    WORLD_OBJECT_SPECS,
)
from recovery import CatchTicket, PersonalRecovery, RequestStatus

MAX_INVENTORY_SLOTS = 4
DEFAULT_DELTA_LOG_SIZE = 256
DEFAULT_TRACE_BUFFER_SIZE = 512
MAX_REQUEST_CACHE_PER_PLAYER = 64

_BARRIER_ORDER = {
    "pending": 0,
    "ready": 1,
    "loaded": 2,
    "acked": 3,
    "skipped": 3,
}

_UNSAFE_DROP_LOCATIONS = frozenset({"", "void", "out_of_bounds", "underwater", "invalid"})

_LOG_DISABLE_SENTINELS = frozenset({"0", "off", "none", "false", "disable", "disabled"})
_LOG_TRUTHY_VALUES = frozenset({"1", "true", "yes", "on"})
_SENSITIVE_LOG_KEY_PARTS = (
    "password",
    "passwd",
    "token",
    "secret",
    "auth",
    "cookie",
    "credential",
    "api_key",
    "apikey",
    "bearer",
    "resume",
)
_LOG_SECRET_KV_RE = re.compile(
    r"(?i)\b([A-Za-z0-9_]*?(?:password|passwd|secret|token|auth|bearer|api[_-]?key|cookie|credential|resume)[A-Za-z0-9_]*)"
    r"(\s*[:=]\s*)([^\s,;\"'&]+)"
)
_LOG_BEARER_RE = re.compile(r"(?i)\bBearer\s+[A-Za-z0-9._~+/=-]+")

_log_lock = threading.Lock()
_resolved_log_path: Path | None = None
_exception_hooks_installed = False
_prev_sys_excepthook = None
_prev_threading_excepthook = None

DEFAULT_LOG_PATH = Path(__file__).resolve().parent / "kaffeins-patches.log"


def _is_sensitive_log_key(key: str) -> bool:
    folded = str(key).casefold()
    return any(part in folded for part in _SENSITIVE_LOG_KEY_PARTS)


def scrub_log_text(value: str, *, max_length: int = 4000) -> str:
    """Scrub passwords, tokens, bearer credentials, and raw secrets from log text."""
    text = _LOG_BEARER_RE.sub("Bearer <redacted>", str(value))
    text = _LOG_SECRET_KV_RE.sub(r"\1\2<redacted>", text)
    if len(text) > max_length:
        text = text[:max_length] + "...<truncated>"
    return text


def scrub_log_value(value: Any, *, key: str | None = None) -> Any:
    """Recursively scrub secrets from values before writing them to the .log file."""
    if key is not None and _is_sensitive_log_key(key):
        return "<redacted>"
    if value is None or isinstance(value, (bool, int, float)):
        return value
    if isinstance(value, str):
        return scrub_log_text(value)
    if isinstance(value, dict):
        return {
            str(k): scrub_log_value(v, key=str(k))
            for k, v in value.items()
        }
    if isinstance(value, (list, tuple, set)):
        return [scrub_log_value(item) for item in value]
    return scrub_log_text(repr(value), max_length=500)


def _format_log_value(value: Any) -> str:
    if isinstance(value, str):
        if any(ch in value for ch in (" ", "\t", "\n", "\r", "=", '"')):
            return json.dumps(value, ensure_ascii=True)
        return value
    if isinstance(value, (dict, list)):
        return json.dumps(value, ensure_ascii=True, sort_keys=True, default=str)
    return str(value)


def resolve_log_path(*, standalone: bool = False, default_path: Path | str | None = None) -> Path | None:
    """Resolve the log file path honoring KAFFEINS_LOG_PATH and KAFFEINS_LOG_DISABLE.

    During unit tests (standalone=False and KAFFEINS_LOG_PATH unset), returns None so
    the repo root is not polluted.
    """
    disable_env = os.environ.get("KAFFEINS_LOG_DISABLE", "").strip().casefold()
    if disable_env in _LOG_TRUTHY_VALUES:
        return None
    env_path = os.environ.get("KAFFEINS_LOG_PATH", "").strip()
    if env_path:
        if env_path.casefold() in _LOG_DISABLE_SENTINELS:
            return None
        return Path(env_path).expanduser().resolve()
    if standalone:
        return Path(default_path).expanduser().resolve() if default_path else DEFAULT_LOG_PATH
    return None


def configure_sync_logging(
    *,
    standalone: bool = False,
    log_path: Path | str | None = None,
) -> Path | None:
    """Configure verbose append-mode file logging for sync_engine / server."""
    global _resolved_log_path
    if log_path is not None:
        raw = str(log_path).strip()
        resolved = None if (not raw or raw.casefold() in _LOG_DISABLE_SENTINELS) else Path(raw).expanduser().resolve()
    else:
        resolved = resolve_log_path(standalone=standalone)
    with _log_lock:
        _resolved_log_path = resolved
    return resolved


def get_resolved_log_path() -> Path | None:
    """Return the active log file path, resolving from environment if not configured."""
    with _log_lock:
        configured = _resolved_log_path
    if configured is not None:
        return configured
    return resolve_log_path(standalone=False)


def log_event(
    severity: str,
    component: str,
    message: str,
    **fields: Any,
) -> str | None:
    """Append a single scrubbed [PY] line to the configured .log file.

    Uses append + flush + close per write so Python and Lua never hold conflicting
    file locks on Windows. Never raises.
    """
    target = get_resolved_log_path()
    if target is None:
        return None
    ts = datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")
    sev = str(severity or "INFO").upper()
    comp = str(component or "sync").strip()
    safe_msg = scrub_log_text(message)
    parts = [f"{ts} [PY] [{sev}] [{comp}] {safe_msg}"]
    for k, v in fields.items():
        if v is None:
            continue
        cleaned = scrub_log_value(v, key=k)
        parts.append(f"{k}={_format_log_value(cleaned)}")
    line = " ".join(parts) + "\n"
    try:
        with _log_lock:
            target.parent.mkdir(parents=True, exist_ok=True)
            with open(target, "a", encoding="utf-8", errors="replace") as handle:
                handle.write(line)
                handle.flush()
    except OSError:
        return None
    return line


def install_exception_hooks(*, component: str = "server") -> None:
    """Install sys.excepthook and threading.excepthook to dump full tracebacks."""
    global _exception_hooks_installed, _prev_sys_excepthook, _prev_threading_excepthook
    with _log_lock:
        if _exception_hooks_installed:
            return
        _exception_hooks_installed = True
        _prev_sys_excepthook = sys.excepthook
        _prev_threading_excepthook = getattr(threading, "excepthook", None)

    def _sys_hook(exc_type: type[BaseException], exc_value: BaseException, exc_tb: Any) -> None:
        tb_text = "".join(traceback.format_exception(exc_type, exc_value, exc_tb))
        log_event(
            "CRASH",
            component,
            f"Unhandled exception: {exc_type.__name__}: {exc_value}",
            traceback=tb_text,
        )
        if _prev_sys_excepthook is not None:
            _prev_sys_excepthook(exc_type, exc_value, exc_tb)

    def _thread_hook(args: Any) -> None:
        tb_text = "".join(traceback.format_exception(args.exc_type, args.exc_value, args.exc_traceback))
        thread_name = getattr(args.thread, "name", "unknown") if getattr(args, "thread", None) else "unknown"
        log_event(
            "CRASH",
            component,
            f"Unhandled thread exception in '{thread_name}': {args.exc_type.__name__}: {args.exc_value}",
            thread=thread_name,
            traceback=tb_text,
        )
        if _prev_threading_excepthook is not None:
            _prev_threading_excepthook(args)

    sys.excepthook = _sys_hook
    if hasattr(threading, "excepthook"):
        threading.excepthook = _thread_hook


class SyncError(Exception):
    """Typed domain error mapped to HTTP status + structured JSON error payload."""

    def __init__(
        self,
        status: int,
        code: str,
        message: str,
        *,
        details: dict[str, Any] | None = None,
        include_snapshot: bool = False,
    ) -> None:
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message
        self.details = details or {}
        self.include_snapshot = include_snapshot
        severity = "ERROR" if status >= 500 else ("MISMATCH" if code in (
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
            "sync",
            f"SyncError {code} ({status}): {message}",
            status=status,
            code=code,
            details=self.details if self.details else None,
        )


def _safe_finite_float(val: Any) -> float | None:
    if type(val) not in (int, float):
        return None
    try:
        num = float(val)
    except OverflowError:
        return None
    return num if math.isfinite(num) else None


def _short_hash(payload: Any, length: int = 16) -> str:
    encoded = json.dumps(
        payload, sort_keys=True, separators=(",", ":"), ensure_ascii=True, allow_nan=False
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()[:length]


@dataclass
class PlayerState:
    player_id: str
    member_gen: int
    name: str
    is_host: bool
    act: int
    zone: str
    location: str
    ready: bool = False
    status: str = "connected"  # connected | reconnecting | disconnected
    in_water: bool = False
    water_wobble: bool = False
    water_zone: str | None = None
    caught: bool = False
    respawning: bool = False
    abilities: set[str] = field(default_factory=set)
    inventory: list[str] = field(default_factory=list)
    carried_item_id: str | None = None
    barrier_state: str = "none"  # none | pending | ready | loaded | acked | skipped
    queued_for_transition: str | None = None
    input_locked: bool = False
    camera_mode: str = "gameplay"  # gameplay | cutscene | catch | menu_queued
    audio_state: str = "normal"  # normal | cutscene | underwater | catch
    locker_id: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "player_id": self.player_id,
            "member_gen": self.member_gen,
            "name": self.name,
            "host": self.is_host,
            "is_host": self.is_host,
            "ready": self.ready,
            "status": self.status,
            "connected": self.status == "connected",
            "act": self.act,
            "zone": self.zone,
            "location": self.location,
            "in_water": self.in_water,
            "water_wobble": self.water_wobble,
            "water_zone": self.water_zone,
            "caught": self.caught,
            "respawning": self.respawning,
            "abilities": sorted(self.abilities),
            "carried_item_id": self.carried_item_id,
            "inventory": list(self.inventory),
            "barrier_state": self.barrier_state,
            "queued_for_transition": self.queued_for_transition,
            "input_locked": self.input_locked,
            "camera_mode": self.camera_mode,
            "audio_state": self.audio_state,
            "locker_id": self.locker_id,
        }


@dataclass
class ItemRecord:
    item_id: str
    name: str
    act: int
    zone: str
    location: str
    fallback_spawn: str
    objective_critical: bool
    consumable: bool
    target_object_id: str | None
    supermarket_item: bool
    required_for_checkout: bool
    state: str = "world"  # world | carried | placed | consumed | hidden_story
    owner_player_id: str | None = None
    owner_gen: int = 0
    placed_target: str | None = None
    revision: int = 0

    @property
    def visible_in_world(self) -> bool:
        return self.state in ("world", "placed")

    @property
    def visible(self) -> bool:
        return self.state in ("world", "carried", "placed")

    @property
    def render_mode(self) -> str:
        if self.state == "world":
            return "world_mesh"
        if self.state == "placed":
            return "placed_mesh"
        if self.state == "carried":
            return "attached_to_owner"
        return "hidden"

    @property
    def checksum(self) -> str:
        return _short_hash(
            [
                self.item_id,
                self.state,
                self.owner_player_id,
                self.owner_gen,
                self.location,
                self.zone,
                self.placed_target,
                self.revision,
                self.visible,
                self.visible_in_world,
            ],
            length=12,
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "item_id": self.item_id,
            "name": self.name,
            "act": self.act,
            "zone": self.zone,
            "state": self.state,
            "owner_player_id": self.owner_player_id,
            "owner_gen": self.owner_gen,
            "location": self.location,
            "fallback_spawn": self.fallback_spawn,
            "placed_target": self.placed_target,
            "target_object_id": self.target_object_id,
            "objective_critical": self.objective_critical,
            "consumable": self.consumable,
            "supermarket_item": self.supermarket_item,
            "required_for_checkout": self.required_for_checkout,
            "revision": self.revision,
            "visible": self.visible,
            "visible_in_world": self.visible_in_world,
            "render_mode": self.render_mode,
            "checksum": self.checksum,
        }


@dataclass
class ActiveTransition:
    transition_id: str
    epoch: int
    boundary_id: str
    triggered_by: str
    trigger_rule: str
    barrier_mode: str
    status: str  # waiting_ready | playing | completed | timed_out_fallback | aborted_retry
    started_at: float
    timeout_at: float
    participants: dict[str, str]
    skip_votes: set[str] = field(default_factory=set)
    late_join_queued: list[str] = field(default_factory=list)
    fallback_reason: str | None = None
    story_neighbor_only: bool = True
    missing_abilities: dict[str, list[str]] = field(default_factory=dict)

    def to_dict(self, now: float) -> dict[str, Any]:
        remaining = max(0.0, round(self.timeout_at - now, 3)) if self.status in ("waiting_ready", "playing") else 0.0
        return {
            "transition_id": self.transition_id,
            "epoch": self.epoch,
            "boundary_id": self.boundary_id,
            "triggered_by": self.triggered_by,
            "trigger_rule": self.trigger_rule,
            "barrier_mode": self.barrier_mode,
            "status": self.status,
            "started_at": round(self.started_at, 3),
            "timeout_at": round(self.timeout_at, 3),
            "remaining_s": remaining,
            "participants": dict(self.participants),
            "skip_votes": sorted(self.skip_votes),
            "late_join_queued": list(self.late_join_queued),
            "fallback_reason": self.fallback_reason,
            "story_neighbor_only": self.story_neighbor_only,
            "missing_abilities": {k: list(v) for k, v in sorted(self.missing_abilities.items())},
        }


class SyncEngine:
    """Host-authoritative N-player game state and synchronization state machine."""

    def __init__(
        self,
        *,
        session_id: str,
        lobby_id: str,
        act: int,
        clock: Callable[[], float] = monotonic,
        protocol_version: str = PROTOCOL_VERSION,
        mod_version: str = MOD_VERSION,
        steam_build_id: str = TARGET_STEAM_BUILD_ID,
        initial_modifiers: dict[str, Any] | None = None,
        transition_timeout_s: float | None = None,
        delta_log_size: int = DEFAULT_DELTA_LOG_SIZE,
        trace_buffer_size: int = DEFAULT_TRACE_BUFFER_SIZE,
        start_boundary: str | None = None,
    ) -> None:
        if act not in VALID_ACTS:
            raise SyncError(400, "bad_request", "Act must be 1, 2, or 3.")
        if start_boundary is not None:
            spec = BOUNDARIES.get(start_boundary)
            if spec is None or spec.act != act:
                raise SyncError(
                    400,
                    "bad_request",
                    f"start_boundary '{start_boundary}' is not valid for Act {act}.",
                )
        self.session_id = session_id
        self.lobby_id = lobby_id
        self._clock = clock
        self.protocol_version = protocol_version
        self.mod_version = mod_version
        self.steam_build_id = steam_build_id
        self.default_transition_timeout_s = transition_timeout_s

        self.act = act
        self.current_boundary = start_boundary or ACT_INITIAL_BOUNDARY[act]
        self.completed_boundaries: list[str] = (
            list(BOUNDARIES[self.current_boundary].prerequisites) if start_boundary else []
        )
        self.checkpoint: str | None = None
        self.objective: str = BOUNDARIES[self.current_boundary].default_objective
        self.phase: str = "waiting"  # waiting | playing | transition | completed
        self.started: bool = False

        self.epoch: int = 1
        self.state_rev: int = 1
        self._event_seq: int = 0
        self._trace_seq: int = 0
        self._transition_seq: int = 0
        self._delta_log: deque[dict[str, Any]] = deque(maxlen=max(16, delta_log_size))
        self._rev_hashes: dict[int, str] = {}
        self._trace_log: deque[dict[str, Any]] = deque(maxlen=max(32, trace_buffer_size))
        self._request_cache: dict[tuple[str, int], dict[tuple[str, str, str], dict[str, Any]]] = {}

        # Players keyed by stable host-assigned player_id.
        self.players: dict[str, PlayerState] = {}
        self.team_abilities: set[str] = set()

        # Replicated items initialized from canonical catalog.
        self.items: dict[str, ItemRecord] = {
            spec.item_id: ItemRecord(
                item_id=spec.item_id,
                name=spec.name,
                act=spec.act,
                zone=spec.zone,
                location=spec.default_location,
                fallback_spawn=spec.fallback_spawn,
                objective_critical=spec.objective_critical,
                consumable=spec.consumable,
                target_object_id=spec.target_object_id,
                supermarket_item=spec.supermarket_item,
                required_for_checkout=spec.required_for_checkout,
                state=spec.initial_state,
            )
            for spec in ITEM_LIST
        }

        # Replicated world objects (doors, locks, valves, boards, switches, props, water, lockers, devices).
        self.world_objects: dict[str, dict[str, Any]] = {
            spec.object_id: spec.initial_state_dict() for spec in WORLD_OBJECT_LIST
        }

        # Act 2 alternate escape routes state (monotonic — never re-locks!).
        self.completed_routes: set[str] = set()
        self.a2_exit_committed: bool = False

        # Fear Supermarket cart state.
        self.cart_slots: list[dict[str, Any]] = []
        self.cart_checkout_status: str = "open"  # open | rejected | passed | reset
        self.cart_checkout_committed: bool = False
        self.cart_last_missing: list[str] = []
        self.cart_last_wrong: list[str] = []
        self.cart_reset_count: int = 0

        # Cutscene / transition barrier state.
        self.active_transition: ActiveTransition | None = None
        self.last_completed_transition: dict[str, Any] | None = None
        self._committed_transitions: dict[str, dict[str, Any]] = {}

        # Multiplayer gather / auto-teleport zone state (e.g. Fear Supermarket, cutscenes).
        self.gather_state: dict[str, Any] | None = None
        self._gather_teleport_seq: int = 0
        self.last_gather_teleport: dict[str, Any] | None = None

        # Neighbor modifiers & tracked actors.
        self.modifiers: dict[str, Any] = dict(DEFAULT_NEIGHBOR_MODIFIERS)
        self.story_neighbor_only: bool = False
        self.second_neighbor_suspended: bool = False
        self.neighbor_actors: dict[str, dict[str, Any]] = {
            "story_neighbor": {
                "neighbor_id": "story_neighbor",
                "role": "story",
                "active": True,
                "suspended": False,
                "suspend_reason": None,
                "ai_state": "patrol",  # patrol | investigate | chase | stunned | stuck | missing
                "target_player_id": None,
                "zone": BOUNDARIES[self.current_boundary].zone,
            }
        }
        if initial_modifiers:
            self._validate_and_apply_modifiers(initial_modifiers, record_event=False)
        self._reconcile_neighbor_suspension()

        # Personal recovery (Force Death) engine.
        self.recovery = PersonalRecovery()

        # Finale-1 & Finale-2 state.
        self.finale_1_hits: int = 0
        self.finale_1_devices_used: list[str] = []
        self.finale_1_upper_house_unlocked: bool = False
        self.finale_1_players_in_upper_house: list[str] = []
        self.finale_2_defense_phase: int = 0
        self.finale_2_completed_phases: list[int] = []
        self.finale_2_closing_door_unlocked: bool = False
        self.finale_2_credits_committed: bool = False

        self._emit_trace(
            kind="session_created",
            outcome="ok",
            actor_id=None,
            details={"act": act, "boundary_id": self.current_boundary},
        )
        self._rev_hashes[self.state_rev] = self.state_hash()

    # ------------------------------------------------------------------
    # Hashing, Snapshots, Deltas, and Diagnostics
    # ------------------------------------------------------------------

    def _compute_hashes(self) -> tuple[str, dict[str, str]]:
        items_payload = {
            item_id: self.items[item_id].to_dict() for item_id in sorted(self.items.keys())
        }
        world_payload = {
            obj_id: self.world_objects[obj_id] for obj_id in sorted(self.world_objects.keys())
        }
        cart_payload = self._cart_dict()
        cutscene_payload = self._cutscene_hash_view()
        gather_payload = self._gather_dict()
        players_payload = {
            pid: self.players[pid].to_dict() for pid in sorted(self.players.keys())
        }

        items_hash = _short_hash(items_payload)
        world_hash = _short_hash(
            {
                "world_objects": world_payload,
                "completed_routes": sorted(self.completed_routes),
                "a2_exit_committed": self.a2_exit_committed,
            }
        )
        cart_hash = _short_hash(cart_payload)
        cutscene_hash = _short_hash(cutscene_payload)
        players_hash = _short_hash(players_payload)

        composite = _short_hash(
            {
                "act": self.act,
                "current_boundary": self.current_boundary,
                "completed_boundaries": self.completed_boundaries,
                "checkpoint": self.checkpoint,
                "objective": self.objective,
                "phase": self.phase,
                "started": self.started,
                "epoch": self.epoch,
                "items_hash": items_hash,
                "world_hash": world_hash,
                "cart_hash": cart_hash,
                "cutscene_hash": cutscene_hash,
                "gather": gather_payload,
                "players_hash": players_hash,
                "modifiers": self.modifiers,
                "neighbors": {
                    "story_neighbor_only": self.story_neighbor_only,
                    "second_neighbor_suspended": self.second_neighbor_suspended,
                    "actors": self.neighbor_actors,
                },
                "finale": self._finale_dict(),
                "team_abilities": sorted(self.team_abilities),
            }
        )
        return composite, {
            "items": items_hash,
            "world": world_hash,
            "cart": cart_hash,
            "cutscene": cutscene_hash,
            "players": players_hash,
        }

    def _cutscene_hash_view(self) -> dict[str, Any]:
        # Exclude wall-clock remaining_s so hash stays deterministic across ticks!
        active_view = None
        if self.active_transition is not None:
            tr = self.active_transition
            active_view = {
                "transition_id": tr.transition_id,
                "epoch": tr.epoch,
                "boundary_id": tr.boundary_id,
                "triggered_by": tr.triggered_by,
                "status": tr.status,
                "participants": dict(sorted(tr.participants.items())),
                "skip_votes": sorted(tr.skip_votes),
                "late_join_queued": list(tr.late_join_queued),
                "fallback_reason": tr.fallback_reason,
                "story_neighbor_only": tr.story_neighbor_only,
            }
        last_view = None
        if self.last_completed_transition is not None:
            last_view = {
                "transition_id": self.last_completed_transition["transition_id"],
                "boundary_id": self.last_completed_transition["boundary_id"],
                "status": self.last_completed_transition["status"],
                "fallback_reason": self.last_completed_transition["fallback_reason"],
            }
        return {"active": active_view, "last_completed": last_view}

    def _gather_dict(self) -> dict[str, Any]:
        active = None
        if self.gather_state is not None:
            active = {
                "zone_id": self.gather_state["zone_id"],
                "boundary_id": self.gather_state.get("boundary_id"),
                "label": self.gather_state["label"],
                "map_name": self.gather_state.get("map_name"),
                "players_present": list(self.gather_state["players_present"]),
                "present_count": int(self.gather_state["present_count"]),
                "total_required": int(self.gather_state["total_required"]),
                "ready_to_teleport": bool(self.gather_state["ready_to_teleport"]),
            }
        return {
            "active": active,
            "last_teleport": deepcopy(self.last_gather_teleport),
        }

    def _cart_dict(self) -> dict[str, Any]:
        return {
            "slots": [dict(slot) for slot in self.cart_slots],
            "required_items": sorted(SUPERMARKET_REQUIRED_ITEMS),
            "checkout_status": self.cart_checkout_status,
            "checkout_committed": self.cart_checkout_committed,
            "last_missing_items": list(self.cart_last_missing),
            "last_wrong_items": list(self.cart_last_wrong),
            "reset_count": self.cart_reset_count,
        }

    def _finale_dict(self) -> dict[str, Any]:
        return {
            "finale_1_hits": self.finale_1_hits,
            "finale_1_required_hits": FINALE_1_REQUIRED_HITS,
            "finale_1_devices_used": list(self.finale_1_devices_used),
            "finale_1_upper_house_unlocked": self.finale_1_upper_house_unlocked,
            "finale_1_players_in_upper_house": list(self.finale_1_players_in_upper_house),
            "finale_2_defense_phase": self.finale_2_defense_phase,
            "finale_2_required_phases": FINALE_2_REQUIRED_DEFENSE_PHASES,
            "finale_2_completed_phases": list(self.finale_2_completed_phases),
            "finale_2_closing_door_unlocked": self.finale_2_closing_door_unlocked,
            "finale_2_credits_committed": self.finale_2_credits_committed,
        }

    def state_hash(self) -> str:
        composite, _ = self._compute_hashes()
        return composite

    def snapshot(self) -> dict[str, Any]:
        self.check_timeouts()
        now = self._clock()
        composite, hashes = self._compute_hashes()
        return {
            "session_id": self.session_id,
            "lobby_id": self.lobby_id,
            "protocol_version": self.protocol_version,
            "mod_version": self.mod_version,
            "steam_build_id": self.steam_build_id,
            "act": self.act,
            "current_boundary": self.current_boundary,
            "completed_boundaries": list(self.completed_boundaries),
            "checkpoint": self.checkpoint,
            "objective": self.objective,
            "phase": self.phase,
            "started": self.started,
            "epoch": self.epoch,
            "state_rev": self.state_rev,
            "state_hash": composite,
            "hashes": hashes,
            "players": {
                pid: self.players[pid].to_dict() for pid in sorted(self.players.keys())
            },
            "items": {
                item_id: self.items[item_id].to_dict() for item_id in sorted(self.items.keys())
            },
            "world_objects": {
                obj_id: deepcopy(self.world_objects[obj_id])
                for obj_id in sorted(self.world_objects.keys())
            },
            "routes": {
                "completed_routes": sorted(self.completed_routes),
                "a2_exit_committed": self.a2_exit_committed,
            },
            "cart": self._cart_dict(),
            "cutscene": {
                "active": self.active_transition.to_dict(now) if self.active_transition else None,
                "last_completed": deepcopy(self.last_completed_transition),
            },
            "gather": self._gather_dict(),
            "modifiers": dict(self.modifiers),
            "neighbors": {
                "story_neighbor_only": self.story_neighbor_only,
                "second_neighbor_suspended": self.second_neighbor_suspended,
                "actors": deepcopy(self.neighbor_actors),
            },
            "recovery": self.recovery.snapshot(),
            "finale": self._finale_dict(),
            "team_abilities": sorted(self.team_abilities),
        }

    def sync_since(
        self,
        since_rev: int,
        *,
        client_state_hash: str | None = None,
        actor_id: str | None = None,
    ) -> dict[str, Any]:
        """Compute noop, incremental delta, or forced full-snapshot resync."""
        self.check_timeouts()
        current_hash = self.state_hash()

        if type(since_rev) is not int or since_rev < 0 or since_rev > self.state_rev:
            self._emit_trace(
                kind="state_resync_full",
                outcome="full_resync",
                actor_id=actor_id,
                code="revision_out_of_range",
                details={"since_rev": since_rev, "state_rev": self.state_rev},
            )
            return {
                "mode": "full",
                "reason": "revision_out_of_range",
                "state_rev": self.state_rev,
                "state_hash": current_hash,
                "epoch": self.epoch,
                "events": [],
                "snapshot": self.snapshot(),
            }

        if since_rev == self.state_rev:
            if client_state_hash is not None and client_state_hash != current_hash:
                self._emit_trace(
                    kind="state_hash_mismatch",
                    outcome="full_resync",
                    actor_id=actor_id,
                    code="state_hash_mismatch",
                    details={
                        "since_rev": since_rev,
                        "client_state_hash": client_state_hash,
                        "server_state_hash": current_hash,
                    },
                )
                return {
                    "mode": "full",
                    "reason": "state_hash_mismatch",
                    "state_rev": self.state_rev,
                    "state_hash": current_hash,
                    "epoch": self.epoch,
                    "events": [],
                    "snapshot": self.snapshot(),
                }
            return {
                "mode": "noop",
                "state_rev": self.state_rev,
                "state_hash": current_hash,
                "epoch": self.epoch,
                "events": [],
            }

        # Client is behind: check if delta buffer covers since_rev + 1 .. state_rev.
        if not self._delta_log:
            return {
                "mode": "full",
                "reason": "delta_buffer_empty",
                "state_rev": self.state_rev,
                "state_hash": current_hash,
                "epoch": self.epoch,
                "events": [],
                "snapshot": self.snapshot(),
            }

        oldest_rev = self._delta_log[0]["rev"]
        if since_rev < oldest_rev - 1:
            self._emit_trace(
                kind="state_resync_full",
                outcome="full_resync",
                actor_id=actor_id,
                code="delta_buffer_evicted",
                details={"since_rev": since_rev, "oldest_rev": oldest_rev, "state_rev": self.state_rev},
            )
            return {
                "mode": "full",
                "reason": "delta_buffer_evicted",
                "state_rev": self.state_rev,
                "state_hash": current_hash,
                "epoch": self.epoch,
                "events": [],
                "snapshot": self.snapshot(),
            }

        # If the client sent a client_state_hash for since_rev, validate it against the
        # recorded state_hash at since_rev (including initial rev 1).
        if client_state_hash is not None:
            expected_at_rev = self._rev_hashes.get(since_rev)
            if expected_at_rev is not None and expected_at_rev != client_state_hash:
                self._emit_trace(
                    kind="state_hash_mismatch",
                    outcome="full_resync",
                    actor_id=actor_id,
                    code="state_hash_mismatch",
                    details={
                        "since_rev": since_rev,
                        "client_state_hash": client_state_hash,
                        "expected_hash": expected_at_rev,
                    },
                )
                return {
                    "mode": "full",
                    "reason": "state_hash_mismatch",
                    "state_rev": self.state_rev,
                    "state_hash": current_hash,
                    "epoch": self.epoch,
                    "events": [],
                    "snapshot": self.snapshot(),
                }

        events = [deepcopy(entry) for entry in self._delta_log if entry["rev"] > since_rev]
        return {
            "mode": "delta",
            "from_rev": since_rev,
            "state_rev": self.state_rev,
            "state_hash": current_hash,
            "epoch": self.epoch,
            "events": events,
        }

    def get_diagnostics(self, *, since_seq: int = 0, limit: int = 100) -> dict[str, Any]:
        self.check_timeouts()
        bounded_limit = max(1, min(int(limit), len(self._trace_log) or 1, DEFAULT_TRACE_BUFFER_SIZE))
        events = [deepcopy(ev) for ev in self._trace_log if ev["seq"] > since_seq][:bounded_limit]
        return {
            "session_id": self.session_id,
            "lobby_id": self.lobby_id,
            "state_rev": self.state_rev,
            "state_hash": self.state_hash(),
            "events": events,
            "total_events": self._trace_seq,
        }

    def _record_mutation(
        self,
        *,
        kind: str,
        actor_id: str | None,
        payload: dict[str, Any],
        outcome: str = "ok",
        code: str | None = None,
    ) -> dict[str, Any]:
        self.state_rev += 1
        self._event_seq += 1
        event_id = f"ev-{self._event_seq:06d}"
        hash_after = self.state_hash()
        delta_entry = {
            "rev": self.state_rev,
            "event_id": event_id,
            "epoch": self.epoch,
            "kind": kind,
            "actor_id": actor_id,
            "payload": deepcopy(payload),
            "state_hash_after": hash_after,
        }
        self._delta_log.append(delta_entry)
        self._rev_hashes[self.state_rev] = hash_after
        if len(self._rev_hashes) > (self._delta_log.maxlen or DEFAULT_DELTA_LOG_SIZE) + 4:
            oldest_allowed = self._delta_log[0]["rev"] - 1
            for stale_rev in [r for r in self._rev_hashes if r < oldest_allowed]:
                self._rev_hashes.pop(stale_rev, None)
        self._emit_trace(
            kind=kind,
            outcome=outcome,
            actor_id=actor_id,
            code=code,
            details=payload,
            event_id=event_id,
        )
        return delta_entry

    def _emit_trace(
        self,
        *,
        kind: str,
        outcome: str,
        actor_id: str | None,
        code: str | None = None,
        details: dict[str, Any] | None = None,
        event_id: str | None = None,
    ) -> dict[str, Any]:
        self._trace_seq += 1
        trace = {
            "event_id": event_id or f"trc-{self._trace_seq:06d}",
            "seq": self._trace_seq,
            "ts": round(self._clock(), 3),
            "session_id": self.session_id,
            "lobby_id": self.lobby_id,
            "act": self.act,
            "boundary_id": self.current_boundary,
            "transition_id": self.active_transition.transition_id if self.active_transition else None,
            "epoch": self.epoch,
            "state_rev": self.state_rev,
            "actor_id": actor_id,
            "player_id": actor_id,
            "kind": kind,
            "outcome": outcome,
            "code": code,
            "details": deepcopy(details or {}),
        }
        self._trace_log.append(trace)
        self._maybe_log_trace(trace)
        return trace

    def _maybe_log_trace(self, trace: dict[str, Any]) -> None:
        kind = str(trace.get("kind") or "")
        outcome = str(trace.get("outcome") or "")
        code = str(trace.get("code") or "")
        severity: str | None = None

        if kind in (
            "state_hash_mismatch",
            "state_resync_full",
            "cart_checkout_rejected",
        ):
            severity = "MISMATCH"
        elif kind in (
            "cutscene_timed_out_fallback",
            "cutscene_participant_departed",
            "cutscene_trigger_duplicate",
            "checkpoint_retry",
            "cart_reset",
            "item_released",
            "force_death_queued",
            "force_death_failed",
            "force_death_response",
            "host_permission_denied",
            "neighbor_catch_blocked_locker",
            "water_enter",
            "water_exit",
        ) or kind.endswith("_duplicate"):
            severity = "WARN" if kind not in ("water_enter", "water_exit") else "INFO"
        elif outcome in ("conflict", "rejected", "fallback", "full_resync"):
            severity = "MISMATCH"
        elif outcome in ("failed", "error"):
            severity = "ERROR"
        elif code:
            severity = "WARN"

        # Detect lease expiries and friendship revocations emitted via player_removed.
        details = trace.get("details") or {}
        if kind == "player_removed" and details.get("reason") in ("lease_expired", "friendship_revoked"):
            severity = "WARN"

        if severity is not None:
            log_event(
                severity,
                "sync",
                f"trace {kind} outcome={outcome}" + (f" code={code}" if code else ""),
                session_id=self.session_id,
                lobby_id=self.lobby_id,
                act=trace.get("act"),
                boundary_id=trace.get("boundary_id"),
                transition_id=trace.get("transition_id"),
                epoch=trace.get("epoch"),
                state_rev=trace.get("state_rev"),
                actor_id=trace.get("actor_id"),
                event_id=trace.get("event_id"),
                code=code or None,
                details=details if details else None,
            )

        # Invariant check: detect any water wobble leak across all players.
        for pid, p in self.players.items():
            if not p.in_water and (p.water_wobble or p.audio_state == "underwater"):
                log_event(
                    "MISMATCH",
                    "sync.water",
                    f"Water wobble leak detected for player '{pid}'",
                    session_id=self.session_id,
                    lobby_id=self.lobby_id,
                    player_id=pid,
                    in_water=p.in_water,
                    water_wobble=p.water_wobble,
                    water_zone=p.water_zone,
                    audio_state=p.audio_state,
                    state_rev=self.state_rev,
                )

    # ------------------------------------------------------------------
    # Request Idempotency Helper
    # ------------------------------------------------------------------

    def _get_cached_request(
        self, player: PlayerState, scope: str, op: str, request_id: Any
    ) -> dict[str, Any] | None:
        if not isinstance(request_id, str) or not request_id.strip():
            return None
        cache = self._request_cache.get((player.player_id, player.member_gen))
        cache_key = (scope, op, request_id)
        if cache and cache_key in cache:
            return deepcopy(cache[cache_key])
        return None

    def _store_cached_request(
        self, player: PlayerState, scope: str, op: str, request_id: Any, response: dict[str, Any]
    ) -> None:
        if not isinstance(request_id, str) or not request_id.strip():
            return
        key = (player.player_id, player.member_gen)
        cache = self._request_cache.setdefault(key, {})
        if len(cache) >= MAX_REQUEST_CACHE_PER_PLAYER:
            oldest_key = next(iter(cache))
            cache.pop(oldest_key, None)
        cache[(scope, op, request_id)] = deepcopy(response)

    def _require_player(self, player_id: str) -> PlayerState:
        player = self.players.get(player_id)
        if player is None:
            raise SyncError(403, "invalid_membership", "A valid session player is required.")
        return player

    def _require_host(self, player_id: str) -> PlayerState:
        player = self._require_player(player_id)
        if not player.is_host:
            self._emit_trace(
                kind="host_permission_denied",
                outcome="rejected",
                actor_id=player_id,
                code="host_only",
            )
            raise SyncError(403, "host_only", "Only the host can perform this action.")
        return player

    def _require_interactive_player(self, player_id: str) -> PlayerState:
        player = self._require_player(player_id)
        if player.queued_for_transition is not None:
            raise SyncError(
                409,
                "player_queued_for_transition",
                "Player is queued at a safe checkpoint until the active transition finishes.",
                include_snapshot=True,
            )
        if player.caught or player.respawning:
            raise SyncError(
                409,
                "player_caught",
                "Cannot interact while caught or respawning.",
                include_snapshot=True,
            )
        if player.input_locked:
            raise SyncError(
                409,
                "player_input_locked",
                "Cannot interact while input is locked during a cutscene or transition.",
                include_snapshot=True,
            )
        return player

    # ------------------------------------------------------------------
    # Player Membership & Session Lifecycle
    # ------------------------------------------------------------------

    def add_player(
        self,
        player_id: str,
        name: str,
        *,
        is_host: bool = False,
        member_gen: int | None = None,
    ) -> tuple[PlayerState, bool]:
        """Add a player to the authoritative sync state. Returns (player, queued_for_transition)."""
        self.check_timeouts()
        assigned_gen = self.recovery.add_player(player_id, member_gen=member_gen)
        boundary_spec = BOUNDARIES[self.current_boundary]
        spawn_location = boundary_spec.safe_spawn or ACT_INITIAL_SPAWN[self.act]

        player = PlayerState(
            player_id=player_id,
            member_gen=assigned_gen,
            name=name,
            is_host=is_host,
            act=self.act,
            zone=boundary_spec.zone,
            location=spawn_location,
            abilities=set(self.team_abilities),
        )

        queued = False
        if self.active_transition is not None:
            active_spec = BOUNDARIES[self.active_transition.boundary_id]
            if active_spec.late_join_policy == "queue_until_complete":
                queued = True
                player.queued_for_transition = self.active_transition.transition_id
                player.location = "queued_safe_checkpoint"
                player.input_locked = True
                player.camera_mode = "menu_queued"
                player.audio_state = "normal"
                self.active_transition.late_join_queued.append(player_id)

        self.players[player_id] = player
        self._record_mutation(
            kind="player_joined",
            actor_id=player_id,
            payload={
                "player_id": player_id,
                "member_gen": assigned_gen,
                "name": name,
                "is_host": is_host,
                "queued": queued,
                "act": self.act,
                "boundary_id": self.current_boundary,
            },
        )
        return player, queued

    def set_ready(self, player_id: str, ready: bool) -> PlayerState:
        player = self._require_player(player_id)
        if self.started:
            raise SyncError(409, "session_already_started", "The session has already started.")
        player.ready = ready
        self._record_mutation(
            kind="player_ready",
            actor_id=player_id,
            payload={"player_id": player_id, "ready": ready},
        )
        return player

    def start_session(self, host_player_id: str) -> None:
        self._require_host(host_player_id)
        if not self.started:
            guests = [p for p in self.players.values() if not p.is_host]
            if not guests or not all(guest.ready for guest in guests):
                raise SyncError(
                    409,
                    "guests_not_ready",
                    "At least one guest must join and all guests must be ready.",
                )
            self.started = True
            self.phase = "playing"
            self._reconcile_neighbor_suspension()
            self._record_mutation(
                kind="session_started",
                actor_id=host_player_id,
                payload={"act": self.act, "boundary_id": self.current_boundary},
            )

    def set_checkpoint(
        self,
        host_player_id: str,
        checkpoint: str,
        *,
        boundary_id: str | None = None,
    ) -> None:
        self._require_host(host_player_id)
        if not self.started:
            raise SyncError(
                409,
                "session_not_started",
                "Start the session before updating the checkpoint.",
            )
        if boundary_id is not None:
            spec = BOUNDARIES.get(boundary_id)
            if spec is None:
                raise SyncError(404, "unknown_boundary", f"Unknown campaign boundary: {boundary_id}.")
            self.current_boundary = boundary_id
            self.act = spec.act
            self.objective = spec.default_objective
            for p in self.players.values():
                if p.queued_for_transition is None:
                    p.act = self.act
                    p.zone = spec.zone
                    p.location = spec.safe_spawn
            self._reconcile_neighbor_suspension()
        self.checkpoint = checkpoint
        self._record_mutation(
            kind="checkpoint_updated",
            actor_id=host_player_id,
            payload={
                "checkpoint": checkpoint,
                "act": self.act,
                "boundary_id": self.current_boundary,
            },
        )

    def mark_reconnected(self, player_id: str) -> PlayerState:
        self.check_timeouts()
        player = self._require_player(player_id)
        self.recovery.resume_player(player_id)
        was_reconnecting = player.status != "connected"
        player.status = "connected"
        if was_reconnecting:
            self._record_mutation(
                kind="player_reconnected",
                actor_id=player_id,
                payload={"player_id": player_id, "member_gen": player.member_gen},
            )
        return player

    def remove_player(self, player_id: str, *, reason: str = "leave") -> None:
        """Remove a departing/expired player and safely release all owned locks/items/barriers."""
        player = self.players.get(player_id)
        if player is None:
            return

        released_items = self._release_player_items(player_id, reason=reason, use_fallback=True)

        # Clear per-player water & locker occupancy.
        self._clear_player_water(player, reason=f"remove_player:{reason}")
        if player.locker_id and player.locker_id in self.world_objects:
            if self.world_objects[player.locker_id].get("occupant_player_id") == player_id:
                self.world_objects[player.locker_id]["occupant_player_id"] = None
                self.world_objects[player.locker_id]["revision"] += 1
        player.locker_id = None

        # Clear Neighbor targeting of departed player.
        for actor in self.neighbor_actors.values():
            if actor.get("target_player_id") == player_id:
                actor["target_player_id"] = None
                if actor.get("ai_state") == "chase":
                    actor["ai_state"] = "patrol"

        # Cancel any pending or active Force Death recovery ticket.
        self.recovery.remove_player(player_id)
        self._request_cache.pop((player.player_id, player.member_gen), None)
        del self.players[player_id]

        # Remove departing player from any active gather zone and auto-teleport if everyone left is present.
        if self.gather_state is not None:
            present = self.gather_state["players_present"]
            if player_id in present:
                present.remove(player_id)
            eligible = self._eligible_gather_players()
            total_required = len(eligible)
            present_count = len([pid for pid in present if pid in eligible])
            self.gather_state["players_present"] = sorted(pid for pid in present if pid in eligible)
            self.gather_state["present_count"] = present_count
            self.gather_state["total_required"] = total_required
            if present_count == 0 or total_required == 0:
                self.gather_state = None
            elif present_count >= total_required:
                self._commit_gather_teleport(actor_id=player_id, reason=f"player_departed:{player_id}")

        # Release cutscene barrier participant / late-join queue entry.
        auto_completed_transition = False
        if self.active_transition is not None:
            tr = self.active_transition
            if player_id in tr.late_join_queued:
                tr.late_join_queued.remove(player_id)
            if player_id in tr.participants:
                tr.participants.pop(player_id, None)
                tr.skip_votes.discard(player_id)
                self._emit_trace(
                    kind="cutscene_participant_departed",
                    outcome="released",
                    actor_id=player_id,
                    details={
                        "reason": reason,
                        "transition_id": tr.transition_id,
                        "remaining_participants": list(tr.participants.keys()),
                    },
                )
                # Auto-advance if all remaining participants already completed/skipped!
                if tr.participants and all(
                    state in ("acked", "skipped") for state in tr.participants.values()
                ):
                    auto_completed_transition = True
                elif not tr.participants and (self.players or tr.late_join_queued):
                    auto_completed_transition = True
                elif tr.participants and all(
                    _BARRIER_ORDER.get(state, 0) >= 1 for state in tr.participants.values()
                ):
                    tr.status = "playing"

        self._record_mutation(
            kind="player_removed",
            actor_id=player_id,
            payload={
                "player_id": player_id,
                "reason": reason,
                "released_items": released_items,
            },
        )
        if auto_completed_transition and self.active_transition is not None:
            self._complete_active_transition(
                status="completed",
                fallback_reason=f"participant_departed:{player_id}",
            )

    # ------------------------------------------------------------------
    # Authoritative Item Registry (Act 1 Red Key & All Objective Items)
    # ------------------------------------------------------------------

    def _release_player_items(
        self,
        player_id: str,
        *,
        reason: str,
        use_fallback: bool = True,
    ) -> list[str]:
        player = self.players.get(player_id)
        released: list[str] = []
        for item in self.items.values():
            if item.owner_player_id == player_id and item.state == "carried":
                if use_fallback or player is None or player.in_water or player.location in _UNSAFE_DROP_LOCATIONS:
                    drop_loc = item.fallback_spawn
                else:
                    drop_loc = player.location
                item.state = "world"
                item.owner_player_id = None
                item.placed_target = None
                item.location = drop_loc
                item.revision += 1
                released.append(item.item_id)
                self._emit_trace(
                    kind="item_released",
                    outcome="ok",
                    actor_id=player_id,
                    details={
                        "item_id": item.item_id,
                        "reason": reason,
                        "location": drop_loc,
                        "item_rev": item.revision,
                    },
                )
        if player is not None:
            player.inventory.clear()
            player.carried_item_id = None
        return released

    def item_op(
        self,
        player_id: str,
        op: str,
        item_id: str,
        *,
        target_id: str | None = None,
        location: str | None = None,
        expected_rev: int | None = None,
        request_id: str | None = None,
    ) -> dict[str, Any]:
        self.check_timeouts()
        player = self._require_interactive_player(player_id)
        cached = self._get_cached_request(player, "items", op, request_id)
        if cached is not None:
            return cached

        item = self.items.get(item_id)
        if item is None:
            raise SyncError(404, "item_not_found", f"Unknown item: {item_id}.")

        if expected_rev is not None:
            if type(expected_rev) is not int or expected_rev != item.revision:
                self._emit_trace(
                    kind=f"item_{op}",
                    outcome="rejected",
                    actor_id=player_id,
                    code="stale_item_revision",
                    details={
                        "item_id": item_id,
                        "expected_rev": expected_rev,
                        "actual_rev": item.revision,
                    },
                )
                raise SyncError(
                    409,
                    "stale_item_revision",
                    f"Item {item_id} revision mismatch (expected {expected_rev}, actual {item.revision}).",
                    details={
                        "item": item.to_dict(),
                        "expected_rev": expected_rev,
                        "actual_rev": item.revision,
                        "state_rev": self.state_rev,
                        "state_hash": self.state_hash(),
                    },
                    include_snapshot=True,
                )

        if op == "pickup":
            if item.state == "carried":
                if item.owner_player_id != player_id:
                    self._emit_trace(
                        kind="item_pickup",
                        outcome="conflict",
                        actor_id=player_id,
                        code="conflict_item_taken",
                        details={
                            "item_id": item_id,
                            "owner_player_id": item.owner_player_id,
                            "item_rev": item.revision,
                        },
                    )
                    raise SyncError(
                        409,
                        "conflict_item_taken",
                        f"Item {item_id} is already carried by another player.",
                        details={
                            "item": item.to_dict(),
                            "owner_player_id": item.owner_player_id,
                            "state_rev": self.state_rev,
                            "state_hash": self.state_hash(),
                        },
                        include_snapshot=True,
                    )
                raise SyncError(
                    409,
                    "conflict_item_unavailable",
                    f"You are already carrying {item_id}.",
                    details={
                        "item": item.to_dict(),
                        "reason": "already_carried_by_self",
                        "state_rev": self.state_rev,
                        "state_hash": self.state_hash(),
                    },
                    include_snapshot=True,
                )
            if item.state != "world":
                self._emit_trace(
                    kind="item_pickup",
                    outcome="conflict",
                    actor_id=player_id,
                    code="conflict_item_unavailable",
                    details={"item_id": item_id, "state": item.state},
                )
                raise SyncError(
                    409,
                    "conflict_item_unavailable",
                    f"Item {item_id} cannot be picked up in state '{item.state}'.",
                    details={
                        "item": item.to_dict(),
                        "state": item.state,
                        "state_rev": self.state_rev,
                        "state_hash": self.state_hash(),
                    },
                    include_snapshot=True,
                )
            if len(player.inventory) >= MAX_INVENTORY_SLOTS:
                raise SyncError(
                    409,
                    "inventory_full",
                    f"Inventory is full (max {MAX_INVENTORY_SLOTS} items).",
                    details={"inventory": list(player.inventory)},
                    include_snapshot=True,
                )
            item.state = "carried"
            item.owner_player_id = player_id
            item.owner_gen = player.member_gen
            item.location = f"carried:{player_id}"
            item.placed_target = None
            item.revision += 1
            player.inventory.append(item_id)
            player.carried_item_id = item_id
            self._record_mutation(
                kind="item_pickup",
                actor_id=player_id,
                payload={"item_id": item_id, "item": item.to_dict()},
            )

        elif op == "drop":
            if item.state != "carried" or item.owner_player_id != player_id:
                raise SyncError(
                    409,
                    "not_item_owner",
                    f"You do not hold item {item_id}.",
                    details={"item": item.to_dict()},
                    include_snapshot=True,
                )
            if isinstance(location, str) and location.strip() and location.strip() not in _UNSAFE_DROP_LOCATIONS:
                drop_loc = location.strip()
            elif not player.in_water and player.location not in _UNSAFE_DROP_LOCATIONS:
                drop_loc = player.location
            else:
                drop_loc = item.fallback_spawn
            item.state = "world"
            item.owner_player_id = None
            item.placed_target = None
            item.location = drop_loc
            item.revision += 1
            if item_id in player.inventory:
                player.inventory.remove(item_id)
            player.carried_item_id = player.inventory[-1] if player.inventory else None
            self._record_mutation(
                kind="item_drop",
                actor_id=player_id,
                payload={"item_id": item_id, "location": drop_loc, "item": item.to_dict()},
            )

        elif op == "place":
            if not isinstance(target_id, str) or not target_id.strip():
                raise SyncError(400, "bad_request", "target_id is required to place an item.")
            target_clean = target_id.strip()
            if target_clean == "supermarket_cart":
                result = self.cart_op(player_id, "add", item_id=item_id)
                result["item"] = self.items[item_id].to_dict()
                self._store_cached_request(player, "items", op, request_id, result)
                return result
            if item.state != "carried" or item.owner_player_id != player_id:
                raise SyncError(
                    409,
                    "not_item_owner",
                    f"You must hold {item_id} before placing it.",
                    details={"item": item.to_dict()},
                    include_snapshot=True,
                )
            item.state = "placed"
            item.owner_player_id = None
            item.placed_target = target_clean
            item.location = f"placed:{target_clean}"
            item.revision += 1
            if item_id in player.inventory:
                player.inventory.remove(item_id)
            player.carried_item_id = player.inventory[-1] if player.inventory else None
            self._record_mutation(
                kind="item_place",
                actor_id=player_id,
                payload={"item_id": item_id, "target_id": target_clean, "item": item.to_dict()},
            )

        elif op == "use":
            if item.state != "carried" or item.owner_player_id != player_id:
                raise SyncError(
                    409,
                    "not_item_owner",
                    f"You must hold {item_id} before using it.",
                    details={"item": item.to_dict()},
                    include_snapshot=True,
                )
            resolved_target = target_id.strip() if isinstance(target_id, str) and target_id.strip() else item.target_object_id
            if not resolved_target or resolved_target not in self.world_objects:
                raise SyncError(404, "object_not_found", f"Unknown target object for item {item_id}.")
            obj = self.world_objects[resolved_target]
            req_item = obj.get("required_item_id")
            if req_item is not None and req_item != item_id:
                raise SyncError(
                    409,
                    "wrong_item_for_object",
                    f"{resolved_target} requires {req_item}, not {item_id}.",
                    details={"required_item_id": req_item, "item_id": item_id},
                    include_snapshot=True,
                )
            self._apply_item_to_object(player_id, item, obj)
            if item.consumable:
                item.state = "consumed"
                item.owner_player_id = None
                item.placed_target = resolved_target
                item.location = f"consumed:{resolved_target}"
                if item_id in player.inventory:
                    player.inventory.remove(item_id)
                player.carried_item_id = player.inventory[-1] if player.inventory else None
            item.revision += 1
            self._record_mutation(
                kind="item_use",
                actor_id=player_id,
                payload={
                    "item_id": item_id,
                    "target_id": resolved_target,
                    "consumed": item.consumable,
                    "item": item.to_dict(),
                    "object": deepcopy(obj),
                },
            )
        else:
            raise SyncError(400, "invalid_action", f"Unsupported item op: {op}.")

        response = {
            "ok": True,
            "item": item.to_dict(),
            "state_rev": self.state_rev,
            "state_hash": self.state_hash(),
        }
        self._store_cached_request(player, "items", op, request_id, response)
        return response

    def _apply_item_to_object(
        self, player_id: str, item: ItemRecord, obj: dict[str, Any]
    ) -> None:
        obj_id = obj["object_id"]
        kind = obj["kind"]
        if obj_id in ("door_a1_basement", "padlock_a1_basement"):
            for linked_id in ("door_a1_basement", "padlock_a1_basement"):
                linked = self.world_objects[linked_id]
                linked["locked"] = False
                linked["revision"] += 1
            if "A1-DOOR" not in self.completed_boundaries:
                self.completed_boundaries.append("A1-DOOR")
            if self.current_boundary in ("A1-INTRO", "A1-DOOR"):
                self.objective = "Enter the unlocked basement door."
            self._reconcile_neighbor_suspension()
        elif kind == "boards":
            obj["intact"] = False
            obj["locked"] = False
            obj["open"] = True
            obj["revision"] += 1
        elif kind == "valve":
            obj["activated"] = True
            obj["revision"] += 1
            self._apply_valve_drain(obj, drained=True)
        elif kind in ("door", "lock"):
            obj["locked"] = False
            obj["revision"] += 1
        else:
            obj["activated"] = True
            obj["revision"] += 1

        route_id = obj.get("route_id")
        if route_id:
            self.completed_routes.add(route_id)

    def _apply_valve_drain(self, valve_obj: dict[str, Any], *, drained: bool) -> None:
        linked_water = valve_obj.get("linked_water_zone")
        if linked_water and linked_water in self.world_objects:
            water_obj = self.world_objects[linked_water]
            water_obj["water_level"] = 0.0 if drained else 1.0
            water_obj["revision"] += 1
            if drained:
                for p in self.players.values():
                    if p.water_zone == linked_water:
                        self._clear_player_water(p, reason=f"valve_drained:{linked_water}")

    # ------------------------------------------------------------------
    # Shared World Objects (Doors, Locks, Valves, Boards, Props, Routes)
    # ------------------------------------------------------------------

    def world_op(
        self,
        player_id: str,
        object_id: str,
        op: str,
        *,
        position: str | None = None,
        value: float | None = None,
        item_id: str | None = None,
        request_id: str | None = None,
    ) -> dict[str, Any]:
        self.check_timeouts()
        player = self._require_interactive_player(player_id)
        cached = self._get_cached_request(player, "world", op, request_id)
        if cached is not None:
            return cached

        obj = self.world_objects.get(object_id)
        if obj is None:
            raise SyncError(404, "object_not_found", f"Unknown world object: {object_id}.")

        kind = obj["kind"]
        req_item = obj.get("required_item_id")

        if op == "unlock":
            if req_item is not None:
                supplied = item_id or req_item
                if supplied != req_item or req_item not in player.inventory:
                    raise SyncError(
                        409,
                        "missing_required_item",
                        f"Unlocking {object_id} requires holding {req_item}.",
                        details={"required_item_id": req_item},
                        include_snapshot=True,
                    )
                item = self.items[req_item]
                self._apply_item_to_object(player_id, item, obj)
                if item.consumable:
                    item.state = "consumed"
                    item.owner_player_id = None
                    item.placed_target = object_id
                    item.location = f"consumed:{object_id}"
                    item.revision += 1
                    if req_item in player.inventory:
                        player.inventory.remove(req_item)
                    player.carried_item_id = player.inventory[-1] if player.inventory else None
            else:
                obj["locked"] = False
                obj["revision"] += 1
                if obj.get("route_id"):
                    self.completed_routes.add(obj["route_id"])

        elif op == "open":
            if obj.get("locked"):
                raise SyncError(
                    409,
                    "object_locked",
                    f"{object_id} is locked.",
                    details={"required_item_id": req_item},
                    include_snapshot=True,
                )
            obj["open"] = True
            obj["revision"] += 1
            if obj.get("route_id"):
                self.completed_routes.add(obj["route_id"])

        elif op == "close":
            # Never re-lock a completed Act 2 escape route!
            route_id = obj.get("route_id")
            if route_id and route_id in self.completed_routes:
                obj["open"] = True
            else:
                obj["open"] = False
                obj["revision"] += 1

        elif op == "remove_boards":
            if kind != "boards":
                raise SyncError(400, "invalid_action", f"{object_id} is not removable boards.")
            if req_item and req_item not in player.inventory:
                raise SyncError(
                    409,
                    "missing_required_item",
                    f"Removing {object_id} requires holding {req_item}.",
                    details={"required_item_id": req_item},
                    include_snapshot=True,
                )
            obj["intact"] = False
            obj["locked"] = False
            obj["open"] = True
            obj["revision"] += 1
            if obj.get("route_id"):
                self.completed_routes.add(obj["route_id"])

        elif op == "toggle_switch":
            if kind != "switch":
                raise SyncError(400, "invalid_action", f"{object_id} is not a switch.")
            obj["activated"] = not obj["activated"]
            obj["uses"] += 1
            obj["revision"] += 1

        elif op == "set_valve":
            if kind != "valve":
                raise SyncError(400, "invalid_action", f"{object_id} is not a valve.")
            if req_item and req_item not in player.inventory and not obj["activated"]:
                raise SyncError(
                    409,
                    "missing_required_item",
                    f"Turning {object_id} requires holding {req_item}.",
                    details={"required_item_id": req_item},
                    include_snapshot=True,
                )
            drained = True if value is None else bool(value)
            obj["activated"] = drained
            obj["uses"] += 1
            obj["revision"] += 1
            self._apply_valve_drain(obj, drained=drained)

        elif op == "deploy_ladder":
            if kind != "ladder":
                raise SyncError(400, "invalid_action", f"{object_id} is not a ladder.")
            obj["activated"] = True
            obj["open"] = True
            obj["revision"] += 1

        elif op == "move_prop":
            if kind != "moving_prop":
                raise SyncError(400, "invalid_action", f"{object_id} is not a moving prop.")
            new_pos = position.strip() if isinstance(position, str) and position.strip() else "moved"
            obj["position"] = new_pos
            obj["activated"] = True
            obj["revision"] += 1
            if obj.get("route_id"):
                self.completed_routes.add(obj["route_id"])

        elif op == "enter_locker":
            if kind != "locker":
                raise SyncError(400, "invalid_action", f"{object_id} is not a locker.")
            if obj.get("occupant_player_id") not in (None, player_id):
                raise SyncError(
                    409,
                    "locker_occupied",
                    f"{object_id} is occupied by another player.",
                    details={"occupant_player_id": obj["occupant_player_id"]},
                    include_snapshot=True,
                )
            # Exit any previously occupied locker cleanly.
            if player.locker_id and player.locker_id != object_id:
                prev = self.world_objects.get(player.locker_id)
                if prev and prev.get("occupant_player_id") == player_id:
                    prev["occupant_player_id"] = None
                    prev["revision"] += 1
            obj["occupant_player_id"] = player_id
            obj["open"] = False
            obj["revision"] += 1
            player.locker_id = object_id

        elif op == "exit_locker":
            if kind != "locker":
                raise SyncError(400, "invalid_action", f"{object_id} is not a locker.")
            if obj.get("occupant_player_id") == player_id:
                obj["occupant_player_id"] = None
                obj["revision"] += 1
            if player.locker_id == object_id:
                player.locker_id = None

        else:
            raise SyncError(400, "invalid_action", f"Unsupported world op: {op}.")

        # Update A2-ROUTES completion if any Act 2 escape route is done (without firing A2-EXIT!).
        if self.completed_routes and "A2-ROUTES" not in self.completed_boundaries:
            self.completed_boundaries.append("A2-ROUTES")

        self._record_mutation(
            kind=f"world_{op}",
            actor_id=player_id,
            payload={
                "object_id": object_id,
                "object": deepcopy(obj),
                "completed_routes": sorted(self.completed_routes),
            },
        )
        response = {
            "ok": True,
            "object": deepcopy(obj),
            "completed_routes": sorted(self.completed_routes),
            "state_rev": self.state_rev,
            "state_hash": self.state_hash(),
        }
        self._store_cached_request(player, "world", op, request_id, response)
        return response

    # ------------------------------------------------------------------
    # Cutscene & Transition Barrier Coordinator (All 15 Boundaries)
    # ------------------------------------------------------------------

    def cutscene_op(
        self,
        player_id: str,
        op: str,
        *,
        boundary_id: str | None = None,
        transition_id: str | None = None,
        epoch: int | None = None,
        act: int | None = None,
        timeout_s: float | None = None,
        enforce_abilities: bool = False,
        request_id: str | None = None,
    ) -> dict[str, Any]:
        self.check_timeouts()
        player = self._require_player(player_id)
        cached = self._get_cached_request(player, "cutscene", op, request_id)
        if cached is not None:
            return cached

        if op == "check_timeout":
            now = self._clock()
            return {
                "ok": True,
                "outcome": "checked",
                "transition": self.active_transition.to_dict(now) if self.active_transition else deepcopy(self.last_completed_transition),
                "state_rev": self.state_rev,
                "state_hash": self.state_hash(),
            }

        if op == "retry_checkpoint":
            self._require_host(player_id)
            aborted = None
            if self.active_transition is not None:
                self.active_transition.status = "aborted_retry"
                self.active_transition.fallback_reason = "host_checkpoint_retry"
                aborted = self.active_transition.to_dict(self._clock())
                self.last_completed_transition = aborted
                self.active_transition = None
            spec = BOUNDARIES[self.current_boundary]
            self.epoch += 1
            self.phase = "playing" if self.started else "waiting"
            for p in self.players.values():
                p.act = self.act
                p.zone = spec.zone
                p.location = spec.safe_spawn
                p.queued_for_transition = None
                p.barrier_state = "none"
                self._clear_player_water(p, reason="checkpoint_retry")
                if not p.caught and not p.respawning:
                    p.input_locked = False
                    p.camera_mode = "gameplay"
                    p.audio_state = "normal"
                else:
                    p.input_locked = True
                    p.camera_mode = "catch"
                    p.audio_state = "catch"
            self._reconcile_neighbor_suspension()
            deferred = self.recovery.unlock_transition()
            for ticket in deferred:
                self._apply_catch_side_effects(ticket)
            self._record_mutation(
                kind="checkpoint_retry",
                actor_id=player_id,
                payload={"aborted": aborted, "boundary_id": self.current_boundary, "epoch": self.epoch},
            )
            response = {
                "ok": True,
                "outcome": "checkpoint_retried",
                "transition": aborted,
                "state_rev": self.state_rev,
                "state_hash": self.state_hash(),
            }
            self._store_cached_request(player, "cutscene", op, request_id, response)
            return response

        if op == "trigger":
            if not isinstance(boundary_id, str) or boundary_id not in BOUNDARIES:
                raise SyncError(404, "unknown_boundary", f"Unknown campaign boundary: {boundary_id}.")
            if player.queued_for_transition is not None:
                raise SyncError(
                    409,
                    "not_transition_participant",
                    "Queued late-join players cannot trigger a new transition.",
                )
            spec = BOUNDARIES[boundary_id]

            # Check already active (commit-once under simultaneous triggers!).
            if self.active_transition is not None:
                if self.active_transition.boundary_id == boundary_id:
                    self._emit_trace(
                        kind="cutscene_trigger_duplicate",
                        outcome="already_active",
                        actor_id=player_id,
                        details={"boundary_id": boundary_id, "transition_id": self.active_transition.transition_id},
                    )
                    response = {
                        "ok": True,
                        "outcome": "already_active",
                        "transition": self.active_transition.to_dict(self._clock()),
                        "state_rev": self.state_rev,
                        "state_hash": self.state_hash(),
                    }
                    self._store_cached_request(player, "cutscene", op, request_id, response)
                    return response
                raise SyncError(
                    409,
                    "transition_already_active",
                    f"Another transition ({self.active_transition.boundary_id}) is already active.",
                    details={"active_transition": self.active_transition.to_dict(self._clock())},
                    include_snapshot=True,
                )

            # Check irreversible commit-once (e.g., A1-INTRO, A1-EXIT, A2-EXIT, FINALE-2).
            if spec.irreversible and boundary_id in self.completed_boundaries:
                self._emit_trace(
                    kind="cutscene_trigger_duplicate",
                    outcome="already_completed",
                    actor_id=player_id,
                    details={"boundary_id": boundary_id},
                )
                response = {
                    "ok": True,
                    "outcome": "already_completed",
                    "transition": deepcopy(self._committed_transitions.get(boundary_id)),
                    "state_rev": self.state_rev,
                    "state_hash": self.state_hash(),
                }
                self._store_cached_request(player, "cutscene", op, request_id, response)
                return response

            # Check required abilities across active participants (for A3-BASE / FINALE-1).
            missing_abilities: dict[str, list[str]] = {}
            if spec.required_abilities:
                for pid, p in self.players.items():
                    if p.queued_for_transition is None:
                        missing = [ab for ab in spec.required_abilities if ab not in p.abilities]
                        if missing:
                            missing_abilities[pid] = missing
                if enforce_abilities and missing_abilities:
                    raise SyncError(
                        409,
                        "missing_abilities",
                        f"Players are missing required abilities for {boundary_id}.",
                        details={"missing_abilities": missing_abilities},
                        include_snapshot=True,
                    )

            now = self._clock()
            self._transition_seq += 1
            tr_id = f"tr-{self._transition_seq}-{boundary_id}"
            parsed_timeout = _safe_finite_float(timeout_s) if timeout_s is not None else None
            if timeout_s is not None and (parsed_timeout is None or parsed_timeout <= 0):
                raise SyncError(400, "bad_request", "timeout_s must be a positive finite number.")
            eff_timeout = (
                parsed_timeout
                if parsed_timeout is not None
                else (
                    float(self.default_transition_timeout_s)
                    if self.default_transition_timeout_s is not None
                    else spec.wait_timeout_seconds
                )
            )
            participants = {
                pid: "pending"
                for pid, p in self.players.items()
                if p.status == "connected" and p.queued_for_transition is None
            }
            if not participants:
                participants[player_id] = "pending"

            tr = ActiveTransition(
                transition_id=tr_id,
                epoch=self.epoch,
                boundary_id=boundary_id,
                triggered_by=player_id,
                trigger_rule=spec.trigger_rule,
                barrier_mode=spec.barrier_mode,
                status="waiting_ready",
                started_at=now,
                timeout_at=now + eff_timeout,
                participants=participants,
                story_neighbor_only=spec.requires_story_neighbor_only,
                missing_abilities=missing_abilities,
            )
            self.active_transition = tr
            self.phase = "transition"
            self.current_boundary = boundary_id

            # Lock Force Death during unsafe transition and lock participant input/camera/audio.
            self.recovery.lock_transition(
                reason=f"transition:{boundary_id}",
                global_reset_only=spec.global_reset_only,
            )
            for pid in participants:
                p = self.players[pid]
                p.barrier_state = "pending"
                self._clear_player_water(p, reason=f"cutscene_trigger:{boundary_id}")
                if spec.barrier_mode != "checkpoint_only":
                    p.input_locked = True
                    p.camera_mode = "cutscene"
                    p.audio_state = "cutscene"

            # Suspend Second Neighbor if story Neighbor is required!
            self._reconcile_neighbor_suspension()

            self._record_mutation(
                kind="cutscene_triggered",
                actor_id=player_id,
                payload=tr.to_dict(now),
            )

            # Checkpoint-only boundaries commit immediately without holding a barrier.
            if spec.barrier_mode == "checkpoint_only":
                completed = self._complete_active_transition(
                    status="completed", fallback_reason=None
                )
                response = {
                    "ok": True,
                    "outcome": "completed",
                    "transition": completed,
                    "state_rev": self.state_rev,
                    "state_hash": self.state_hash(),
                }
            else:
                response = {
                    "ok": True,
                    "outcome": "started",
                    "transition": tr.to_dict(now),
                    "state_rev": self.state_rev,
                    "state_hash": self.state_hash(),
                }
            self._store_cached_request(player, "cutscene", op, request_id, response)
            return response

        if op in ("ready", "loaded", "ack", "skip"):
            tr = self.active_transition
            if tr is None:
                self._emit_trace(
                    kind=f"cutscene_{op}",
                    outcome="rejected",
                    actor_id=player_id,
                    code="no_active_transition",
                    details={"transition_id": transition_id, "epoch": epoch},
                )
                raise SyncError(
                    409,
                    "no_active_transition",
                    "No active cutscene or transition barrier.",
                    include_snapshot=True,
                )
            if not isinstance(transition_id, str) or transition_id != tr.transition_id:
                self._emit_trace(
                    kind=f"cutscene_{op}",
                    outcome="rejected",
                    actor_id=player_id,
                    code="stale_transition_id",
                    details={"expected": tr.transition_id, "received": transition_id},
                )
                raise SyncError(
                    409,
                    "stale_transition_id",
                    f"Stale or mismatched transition_id (expected {tr.transition_id}).",
                    details={"expected_transition_id": tr.transition_id, "received": transition_id},
                    include_snapshot=True,
                )
            if type(epoch) is not int or epoch != tr.epoch:
                self._emit_trace(
                    kind=f"cutscene_{op}",
                    outcome="rejected",
                    actor_id=player_id,
                    code="invalid_epoch",
                    details={"expected_epoch": tr.epoch, "received_epoch": epoch},
                )
                raise SyncError(
                    409,
                    "invalid_epoch",
                    f"Stale or invalid epoch (expected {tr.epoch}, got {epoch}).",
                    details={"expected_epoch": tr.epoch, "received_epoch": epoch},
                    include_snapshot=True,
                )
            if act is not None and (type(act) is not int or act != self.act):
                self._emit_trace(
                    kind=f"cutscene_{op}",
                    outcome="rejected",
                    actor_id=player_id,
                    code="wrong_world_act",
                    details={"expected_act": self.act, "received_act": act},
                )
                raise SyncError(
                    409,
                    "wrong_world_act",
                    f"Callback act {act} does not match authoritative act {self.act}.",
                    details={"expected_act": self.act, "received_act": act},
                    include_snapshot=True,
                )
            if player_id not in tr.participants:
                raise SyncError(
                    403,
                    "not_transition_participant",
                    "You are not an active participant in this transition.",
                    include_snapshot=True,
                )

            current_state = tr.participants[player_id]
            target_state = {
                "ready": "ready",
                "loaded": "loaded",
                "ack": "acked",
                "skip": "skipped",
            }[op]

            if op == "skip":
                if _BARRIER_ORDER[current_state] >= 3:
                    self._emit_trace(
                        kind="cutscene_skip_duplicate",
                        outcome="duplicate",
                        actor_id=player_id,
                        details={"transition_id": tr.transition_id, "current_state": current_state},
                    )
                    return {
                        "ok": True,
                        "outcome": "duplicate",
                        "duplicate": True,
                        "transition": tr.to_dict(self._clock()),
                        "state_rev": self.state_rev,
                        "state_hash": self.state_hash(),
                    }
                tr.skip_votes.add(player_id)
                tr.participants[player_id] = "skipped"
                player.barrier_state = "skipped"
            else:
                if _BARRIER_ORDER[current_state] >= _BARRIER_ORDER[target_state]:
                    self._emit_trace(
                        kind=f"cutscene_{op}_duplicate",
                        outcome="duplicate",
                        actor_id=player_id,
                        details={"transition_id": tr.transition_id, "current_state": current_state},
                    )
                    return {
                        "ok": True,
                        "outcome": "duplicate",
                        "duplicate": True,
                        "transition": tr.to_dict(self._clock()),
                        "state_rev": self.state_rev,
                        "state_hash": self.state_hash(),
                    }
                tr.participants[player_id] = target_state
                player.barrier_state = target_state

            if all(_BARRIER_ORDER[st] >= 1 for st in tr.participants.values()):
                tr.status = "playing"

            self._record_mutation(
                kind=f"cutscene_{op}",
                actor_id=player_id,
                payload={
                    "transition_id": tr.transition_id,
                    "boundary_id": tr.boundary_id,
                    "participant_state": tr.participants[player_id],
                    "participants": dict(tr.participants),
                    "skip_votes": sorted(tr.skip_votes),
                },
            )

            # Complete ONLY when ALL active participants have acked or skipped!
            if all(st in ("acked", "skipped") for st in tr.participants.values()):
                reason = "all_skipped" if all(st == "skipped" for st in tr.participants.values()) else None
                completed = self._complete_active_transition(
                    status="completed", fallback_reason=reason
                )
                outcome = "completed"
                tr_dict = completed
            else:
                outcome = "recorded"
                tr_dict = tr.to_dict(self._clock())

            response = {
                "ok": True,
                "outcome": outcome,
                "transition": tr_dict,
                "state_rev": self.state_rev,
                "state_hash": self.state_hash(),
            }
            self._store_cached_request(player, "cutscene", op, request_id, response)
            return response

        raise SyncError(400, "invalid_action", f"Unsupported cutscene op: {op}.")

    def check_timeouts(self) -> bool:
        """Auto-complete stalled cutscene barriers once their wait timeout elapses."""
        tr = self.active_transition
        if tr is None:
            return False
        now = self._clock()
        if now < tr.timeout_at:
            return False
        missing = sorted(
            pid for pid, st in tr.participants.items() if st not in ("acked", "skipped")
        )
        reason = f"timeout_waiting_for:{','.join(missing) if missing else 'none'}"
        self._complete_active_transition(
            status="timed_out_fallback",
            fallback_reason=reason,
        )
        return True

    def _complete_active_transition(
        self,
        *,
        status: str,
        fallback_reason: str | None,
    ) -> dict[str, Any]:
        tr = self.active_transition
        assert tr is not None
        spec = BOUNDARIES[tr.boundary_id]
        tr.status = status
        tr.fallback_reason = fallback_reason

        if spec.boundary_id not in self.completed_boundaries:
            self.completed_boundaries.append(spec.boundary_id)
        if spec.boundary_id == "A2-EXIT":
            self.a2_exit_committed = True
        if spec.boundary_id == "FINALE-2":
            self.finale_2_credits_committed = True
            self.finale_2_closing_door_unlocked = True

        # Apply boundary object unlocks so late joiners see persistent open/unlocked paths.
        for obj_id in spec.unlocks_objects:
            obj = self.world_objects.get(obj_id)
            if obj is not None:
                obj["locked"] = False
                if obj["kind"] == "door":
                    obj["open"] = True
                obj["revision"] += 1

        # Grant boundary ability (survives act travel & reconnects).
        if spec.grants_ability and spec.grants_ability in VALID_ABILITIES:
            self.team_abilities.add(spec.grants_ability)
            for p in self.players.values():
                p.abilities.add(spec.grants_ability)

        # Advance act, current boundary, checkpoint, objective, and world epoch.
        if spec.next_act is not None:
            self.act = spec.next_act
        next_boundary = spec.next_boundary or spec.boundary_id
        self.current_boundary = next_boundary
        next_spec = BOUNDARIES[next_boundary]
        self.checkpoint = next_boundary if spec.next_boundary else f"{spec.boundary_id}:complete"
        self.objective = next_spec.default_objective
        self.epoch += 1
        self.phase = "completed" if spec.boundary_id == "FINALE-2" else ("playing" if self.started else "waiting")

        # Release ALL participants and queued late-joiners into valid post-transition gameplay state!
        # Preserve catch locks for any player who still has an active catch/respawn ticket.
        released_late_joiners = list(tr.late_join_queued)
        for p in self.players.values():
            p.act = self.act
            p.zone = next_spec.zone
            p.location = spec.safe_spawn
            p.queued_for_transition = None
            p.barrier_state = "none"
            self._clear_player_water(p, reason=f"cutscene_complete:{tr.boundary_id}")
            p.abilities.update(self.team_abilities)
            if not p.caught and not p.respawning:
                p.input_locked = False
                p.camera_mode = "gameplay"
                p.audio_state = "normal"
            else:
                p.input_locked = True
                p.camera_mode = "catch"
                p.audio_state = "catch"

        completed_dict = tr.to_dict(self._clock())
        self.last_completed_transition = completed_dict
        if spec.irreversible:
            self._committed_transitions[spec.boundary_id] = deepcopy(completed_dict)
        self.active_transition = None

        # Restore Second Neighbor if new section supports free-roam.
        self._reconcile_neighbor_suspension()

        # Unlock Force Death and run any queued personal catches for still-connected players!
        deferred_catches = self.recovery.unlock_transition()
        for ticket in deferred_catches:
            self._apply_catch_side_effects(ticket)

        self._record_mutation(
            kind="cutscene_timed_out_fallback" if status == "timed_out_fallback" else "cutscene_completed",
            actor_id=tr.triggered_by,
            outcome="fallback" if status == "timed_out_fallback" else "ok",
            code=fallback_reason,
            payload={
                "transition": completed_dict,
                "new_act": self.act,
                "new_boundary": self.current_boundary,
                "new_epoch": self.epoch,
                "released_late_joiners": released_late_joiners,
                "deferred_catches": [t.to_dict() for t in deferred_catches],
            },
        )
        return completed_dict

    # ------------------------------------------------------------------
    # Multiplayer Gather / Ready Zone & Auto-Teleport
    # ------------------------------------------------------------------

    def _eligible_gather_players(self) -> set[str]:
        return {
            pid
            for pid, p in self.players.items()
            if p.status == "connected" and p.queued_for_transition is None
        }

    def _commit_gather_teleport(
        self,
        *,
        actor_id: str,
        reason: str = "all_players_present",
    ) -> dict[str, Any]:
        assert self.gather_state is not None
        g = self.gather_state
        g["ready_to_teleport"] = True
        self._gather_teleport_seq += 1
        teleport = {
            "seq": self._gather_teleport_seq,
            "zone_id": g["zone_id"],
            "boundary_id": g.get("boundary_id"),
            "label": g["label"],
            "map_name": g.get("map_name"),
            "players": list(g["players_present"]),
            "reason": reason,
        }
        self.last_gather_teleport = teleport
        self.gather_state = None
        self._record_mutation(
            kind="gather_auto_teleport",
            actor_id=actor_id,
            payload=teleport,
        )
        return teleport

    def gather_op(
        self,
        player_id: str,
        op: str,
        *,
        zone_id: str | None = None,
        label: str | None = None,
        map_name: str | None = None,
        boundary_id: str | None = None,
        request_id: str | None = None,
    ) -> dict[str, Any]:
        """Track players gathered at a cutscene/side-game entrance and auto-teleport when all arrive."""
        player = self._require_player(player_id)
        cached = self._get_cached_request(player, "gather", op, request_id)
        if cached is not None:
            return cached

        eligible = self._eligible_gather_players()
        if op == "enter":
            if not zone_id:
                raise SyncError(400, "bad_request", "zone_id is required to enter a gather zone.")
            clean_label = (label or zone_id.replace("_", " ")).strip()[:64] or zone_id
            if self.gather_state is None or self.gather_state["zone_id"] != zone_id:
                self.gather_state = {
                    "zone_id": zone_id,
                    "boundary_id": boundary_id,
                    "label": clean_label,
                    "map_name": map_name,
                    "players_present": [],
                    "present_count": 0,
                    "total_required": max(1, len(eligible)),
                    "ready_to_teleport": False,
                }
            g = self.gather_state
            if boundary_id and not g.get("boundary_id"):
                g["boundary_id"] = boundary_id
            if map_name and not g.get("map_name"):
                g["map_name"] = map_name
            present_set = set(g["players_present"]) & eligible
            if player_id in eligible:
                present_set.add(player_id)
            g["players_present"] = sorted(present_set)
            g["present_count"] = len(g["players_present"])
            g["total_required"] = max(1, len(eligible))

            if g["present_count"] >= g["total_required"]:
                teleport = self._commit_gather_teleport(actor_id=player_id)
                response = {
                    "ok": True,
                    "outcome": "teleport",
                    "gather": self._gather_dict(),
                    "teleport": teleport,
                    "state_rev": self.state_rev,
                    "state_hash": self.state_hash(),
                }
            else:
                self._record_mutation(
                    kind="gather_player_entered",
                    actor_id=player_id,
                    payload={
                        "zone_id": g["zone_id"],
                        "label": g["label"],
                        "present_count": g["present_count"],
                        "total_required": g["total_required"],
                    },
                )
                response = {
                    "ok": True,
                    "outcome": "waiting",
                    "gather": self._gather_dict(),
                    "teleport": None,
                    "state_rev": self.state_rev,
                    "state_hash": self.state_hash(),
                }
            self._store_cached_request(player, "gather", op, request_id, response)
            return response

        if op == "leave":
            if self.gather_state is None:
                return {
                    "ok": True,
                    "outcome": "empty",
                    "gather": self._gather_dict(),
                    "state_rev": self.state_rev,
                    "state_hash": self.state_hash(),
                }
            if zone_id and self.gather_state["zone_id"] != zone_id:
                return {
                    "ok": True,
                    "outcome": "different_zone",
                    "gather": self._gather_dict(),
                    "state_rev": self.state_rev,
                    "state_hash": self.state_hash(),
                }
            g = self.gather_state
            present_set = (set(g["players_present"]) - {player_id}) & eligible
            g["players_present"] = sorted(present_set)
            g["present_count"] = len(g["players_present"])
            g["total_required"] = max(1, len(eligible))
            if g["present_count"] == 0:
                old_zone = g["zone_id"]
                self.gather_state = None
                self._record_mutation(
                    kind="gather_cleared",
                    actor_id=player_id,
                    payload={"zone_id": old_zone, "reason": "last_player_left"},
                )
            elif g["present_count"] >= g["total_required"]:
                teleport = self._commit_gather_teleport(actor_id=player_id, reason="remaining_players_present")
                response = {
                    "ok": True,
                    "outcome": "teleport",
                    "gather": self._gather_dict(),
                    "teleport": teleport,
                    "state_rev": self.state_rev,
                    "state_hash": self.state_hash(),
                }
                self._store_cached_request(player, "gather", op, request_id, response)
                return response
            else:
                self._record_mutation(
                    kind="gather_player_left",
                    actor_id=player_id,
                    payload={
                        "zone_id": g["zone_id"],
                        "present_count": g["present_count"],
                        "total_required": g["total_required"],
                    },
                )
            response = {
                "ok": True,
                "outcome": "left",
                "gather": self._gather_dict(),
                "state_rev": self.state_rev,
                "state_hash": self.state_hash(),
            }
            self._store_cached_request(player, "gather", op, request_id, response)
            return response

        if op == "clear":
            self._require_host(player_id)
            old_zone = self.gather_state["zone_id"] if self.gather_state else None
            self.gather_state = None
            self._record_mutation(
                kind="gather_cleared",
                actor_id=player_id,
                payload={"zone_id": old_zone, "reason": "host_clear"},
            )
            response = {
                "ok": True,
                "outcome": "cleared",
                "gather": self._gather_dict(),
                "state_rev": self.state_rev,
                "state_hash": self.state_hash(),
            }
            self._store_cached_request(player, "gather", op, request_id, response)
            return response

        raise SyncError(400, "invalid_action", f"Unsupported gather op: {op}.")

    # ------------------------------------------------------------------
    # Per-Player Scoped Water & Abilities
    # ------------------------------------------------------------------

    def _clear_player_water(self, player: PlayerState, *, reason: str) -> None:
        was_active = player.in_water or player.water_wobble or player.audio_state == "underwater"
        prev_zone = player.water_zone
        prev_in_water = player.in_water
        prev_wobble = player.water_wobble
        prev_audio = player.audio_state
        player.in_water = False
        player.water_wobble = False
        player.water_zone = None
        if player.audio_state == "underwater":
            player.audio_state = "normal"
        if was_active:
            is_leak = (not prev_in_water) and (prev_wobble or prev_audio == "underwater")
            log_event(
                "MISMATCH" if is_leak else "INFO",
                "sync.water",
                f"Water wobble cleared for player '{player.player_id}' ({reason})",
                session_id=self.session_id,
                lobby_id=self.lobby_id,
                player_id=player.player_id,
                water_zone=prev_zone,
                wobble_cleared=True,
                was_leak=is_leak or None,
                reason=reason,
                state_rev=self.state_rev,
            )

    def water_op(
        self,
        player_id: str,
        op: str,
        *,
        water_zone: str | None = None,
        request_id: str | None = None,
    ) -> dict[str, Any]:
        """Strictly per-player water/underwater wobble effect — never affects other players."""
        self.check_timeouts()
        player = self._require_player(player_id)
        cached = self._get_cached_request(player, "water", op, request_id)
        if cached is not None:
            return cached

        if op == "enter":
            if player.queued_for_transition is not None or player.input_locked:
                raise SyncError(
                    409,
                    "player_input_locked",
                    "Cannot enter water during a cutscene or queued transition.",
                    include_snapshot=True,
                )
            zone_id = water_zone or "water_a1_flooded_room"
            water_obj = self.world_objects.get(zone_id)
            if water_obj is not None and water_obj.get("kind") == "water_zone":
                if water_obj.get("water_level", 1.0) <= 0.0:
                    raise SyncError(
                        409,
                        "water_zone_drained",
                        f"Water zone {zone_id} is drained.",
                        details={"water_zone": zone_id, "water_level": 0.0},
                        include_snapshot=True,
                    )
            player.in_water = True
            player.water_wobble = True
            player.water_zone = zone_id
            player.audio_state = "underwater"
            self._record_mutation(
                kind="water_enter",
                actor_id=player_id,
                payload={"player_id": player_id, "water_zone": zone_id, "in_water": True, "water_wobble": True},
            )
        elif op == "exit":
            prev_zone = player.water_zone
            player.in_water = False
            player.water_wobble = False
            player.water_zone = None
            if player.audio_state == "underwater":
                player.audio_state = "normal"
            self._record_mutation(
                kind="water_exit",
                actor_id=player_id,
                payload={"player_id": player_id, "water_zone": prev_zone, "in_water": False, "water_wobble": False},
            )
        else:
            raise SyncError(400, "invalid_action", f"Unsupported water op: {op}.")

        response = {
            "ok": True,
            "player": player.to_dict(),
            "state_rev": self.state_rev,
            "state_hash": self.state_hash(),
        }
        self._store_cached_request(player, "water", op, request_id, response)
        return response

    def grant_ability(
        self,
        actor_id: str,
        ability_id: str,
        *,
        target_player_id: str | None = None,
    ) -> dict[str, Any]:
        self._require_host(actor_id)
        if ability_id not in VALID_ABILITIES:
            raise SyncError(400, "invalid_ability", f"Unknown ability: {ability_id}.")
        if target_player_id is not None:
            target = self._require_player(target_player_id)
            target.abilities.add(ability_id)
            granted_to = [target.player_id]
        else:
            self.team_abilities.add(ability_id)
            for p in self.players.values():
                p.abilities.add(ability_id)
            granted_to = sorted(self.players.keys())

        self._record_mutation(
            kind="ability_granted",
            actor_id=actor_id,
            payload={"ability_id": ability_id, "granted_to": granted_to},
        )
        return {
            "ok": True,
            "ability": ABILITY_SPECS[ability_id].to_dict(),
            "abilities": {pid: sorted(p.abilities) for pid, p in sorted(self.players.items())},
            "state_rev": self.state_rev,
            "state_hash": self.state_hash(),
        }

    # ------------------------------------------------------------------
    # Fear Supermarket Cart & Checkout (F-MARKET)
    # ------------------------------------------------------------------

    def cart_op(
        self,
        player_id: str,
        op: str,
        *,
        item_id: str | None = None,
        reason: str | None = None,
        request_id: str | None = None,
    ) -> dict[str, Any]:
        self.check_timeouts()
        player = self._require_player(player_id)
        cached = self._get_cached_request(player, "cart", op, request_id)
        if cached is not None:
            return cached

        checkout_result: dict[str, Any] | None = None

        if op == "add":
            self._require_interactive_player(player_id)
            if not isinstance(item_id, str) or item_id not in SUPERMARKET_ITEM_IDS:
                raise SyncError(400, "invalid_cart_item", f"Unknown supermarket item: {item_id}.")
            if any(slot["item_id"] == item_id for slot in self.cart_slots):
                raise SyncError(
                    409,
                    "cart_item_already_present",
                    f"{item_id} is already in the cart.",
                    details={"cart": self._cart_dict()},
                    include_snapshot=True,
                )
            if len(self.cart_slots) >= SUPERMARKET_CART_MAX_SLOTS:
                raise SyncError(
                    409,
                    "cart_full",
                    f"Shopping cart is full (max {SUPERMARKET_CART_MAX_SLOTS} items).",
                    include_snapshot=True,
                )
            item = self.items[item_id]
            # If carried by someone else, reject conflict!
            if item.state == "carried" and item.owner_player_id != player_id:
                raise SyncError(
                    409,
                    "conflict_item_taken",
                    f"{item_id} is currently carried by another player.",
                    details={"item": item.to_dict()},
                    include_snapshot=True,
                )
            if item.state == "carried" and item.owner_player_id == player_id:
                if item_id in player.inventory:
                    player.inventory.remove(item_id)
                player.carried_item_id = player.inventory[-1] if player.inventory else None

            slot_idx = len(self.cart_slots)
            item.state = "placed"
            item.owner_player_id = None
            item.placed_target = "supermarket_cart"
            item.location = f"cart_slot:{slot_idx}"
            item.revision += 1
            self.cart_slots.append(
                {
                    "slot_index": slot_idx,
                    "item_id": item_id,
                    "added_by": player_id,
                    "rev": item.revision,
                }
            )
            self.cart_checkout_status = "open"
            self._record_mutation(
                kind="cart_add",
                actor_id=player_id,
                payload={"item_id": item_id, "slot_index": slot_idx, "cart": self._cart_dict()},
            )

        elif op == "remove":
            self._require_interactive_player(player_id)
            if not isinstance(item_id, str) or item_id not in SUPERMARKET_ITEM_IDS:
                raise SyncError(400, "invalid_cart_item", f"Unknown supermarket item: {item_id}.")
            idx = next((i for i, s in enumerate(self.cart_slots) if s["item_id"] == item_id), None)
            if idx is None:
                raise SyncError(
                    409,
                    "cart_item_not_present",
                    f"{item_id} is not in the shopping cart.",
                    include_snapshot=True,
                )
            self.cart_slots.pop(idx)
            # Re-index remaining slots deterministically.
            for new_idx, slot in enumerate(self.cart_slots):
                slot["slot_index"] = new_idx
                self.items[slot["item_id"]].location = f"cart_slot:{new_idx}"
            item = self.items[item_id]
            spec = ITEM_SPECS[item_id]
            item.state = "world"
            item.owner_player_id = None
            item.placed_target = None
            item.location = spec.default_location
            item.revision += 1
            self.cart_checkout_status = "open"
            self._record_mutation(
                kind="cart_remove",
                actor_id=player_id,
                payload={"item_id": item_id, "cart": self._cart_dict()},
            )

        elif op == "checkout":
            self._require_interactive_player(player_id)
            present = {slot["item_id"] for slot in self.cart_slots}
            missing = sorted(SUPERMARKET_REQUIRED_ITEMS - present)
            wrong = sorted(present - SUPERMARKET_REQUIRED_ITEMS)
            passed = not missing and not wrong
            self.cart_last_missing = missing
            self.cart_last_wrong = wrong

            if passed:
                already_committed = self.cart_checkout_committed
                self.cart_checkout_status = "passed"
                self.cart_checkout_committed = True
                self.team_abilities.add("crouch_concealment")
                for p in self.players.values():
                    p.abilities.add("crouch_concealment")
                if "F-MARKET" not in self.completed_boundaries:
                    self.completed_boundaries.append("F-MARKET")
                checkout_result = {
                    "passed": True,
                    "already_committed": already_committed,
                    "granted_ability": "crouch_concealment",
                    "missing_items": [],
                    "wrong_items": [],
                }
                self._record_mutation(
                    kind="cart_checkout_passed",
                    actor_id=player_id,
                    payload={"checkout_result": checkout_result, "cart": self._cart_dict()},
                )
            else:
                self.cart_checkout_status = "rejected"
                checkout_result = {
                    "passed": False,
                    "already_committed": False,
                    "granted_ability": None,
                    "missing_items": missing,
                    "wrong_items": wrong,
                }
                self._record_mutation(
                    kind="cart_checkout_rejected",
                    actor_id=player_id,
                    outcome="rejected",
                    code="cart_checkout_rejected",
                    payload={"checkout_result": checkout_result, "cart": self._cart_dict()},
                )

        elif op == "reset":
            if player.queued_for_transition is not None:
                raise SyncError(
                    409,
                    "player_queued_for_transition",
                    "Queued late-join players cannot reset the shopping cart.",
                    include_snapshot=True,
                )
            reset_reason = reason.strip() if isinstance(reason, str) and reason.strip() else "shopper_capture"
            returned_items: list[str] = []
            for slot in self.cart_slots:
                it_id = slot["item_id"]
                item = self.items[it_id]
                spec = ITEM_SPECS[it_id]
                item.state = "world"
                item.owner_player_id = None
                item.placed_target = None
                item.location = spec.default_location
                item.revision += 1
                returned_items.append(it_id)
            self.cart_slots.clear()
            self.cart_checkout_status = "reset"
            self.cart_last_missing = []
            self.cart_last_wrong = []
            self.cart_reset_count += 1
            self._record_mutation(
                kind="cart_reset",
                actor_id=player_id,
                payload={
                    "reason": reset_reason,
                    "returned_items": returned_items,
                    "reset_count": self.cart_reset_count,
                },
            )
        else:
            raise SyncError(400, "invalid_action", f"Unsupported cart op: {op}.")

        response: dict[str, Any] = {
            "ok": True,
            "cart": self._cart_dict(),
            "state_rev": self.state_rev,
            "state_hash": self.state_hash(),
        }
        if checkout_result is not None:
            response["checkout_result"] = checkout_result
        self._store_cached_request(player, "cart", op, request_id, response)
        return response

    # ------------------------------------------------------------------
    # Host-Only Neighbor Modifiers & Dual-Neighbor Tracking
    # ------------------------------------------------------------------

    def _validate_and_apply_modifiers(
        self,
        updates: dict[str, Any],
        *,
        record_event: bool = True,
        actor_id: str | None = None,
    ) -> dict[str, Any]:
        if not isinstance(updates, dict):
            raise SyncError(400, "bad_request", "Modifiers must be a JSON object.")
        candidate = dict(self.modifiers)

        if "speed_preset" in updates and updates["speed_preset"] is not None:
            preset = updates["speed_preset"]
            if not isinstance(preset, str) or preset not in NEIGHBOR_SPEED_PRESETS:
                raise SyncError(
                    400,
                    "invalid_modifier_bounds",
                    f"speed_preset must be one of {sorted(NEIGHBOR_SPEED_PRESETS.keys())}.",
                )
            candidate["speed_preset"] = preset
            if "speed_multiplier" not in updates:
                candidate["speed_multiplier"] = NEIGHBOR_SPEED_PRESETS[preset]

        for key, (low, high) in NEIGHBOR_MODIFIER_BOUNDS.items():
            if key in updates and updates[key] is not None:
                val = updates[key]
                parsed_val = _safe_finite_float(val)
                if parsed_val is None or not (low <= parsed_val <= high):
                    raise SyncError(
                        400,
                        "invalid_modifier_bounds",
                        f"{key} must be a number between {low} and {high}.",
                        details={"field": key, "min": low, "max": high},
                    )
                candidate[key] = round(parsed_val, 3)
                if key == "speed_multiplier" and "speed_preset" not in updates:
                    matched = next(
                        (p for p, v in NEIGHBOR_SPEED_PRESETS.items() if abs(v - candidate[key]) < 1e-6),
                        "custom",
                    )
                    candidate["speed_preset"] = matched

        if "second_neighbor_enabled" in updates and updates["second_neighbor_enabled"] is not None:
            val = updates["second_neighbor_enabled"]
            if type(val) is not bool:
                raise SyncError(
                    400,
                    "invalid_modifier_bounds",
                    "second_neighbor_enabled must be true or false.",
                )
            candidate["second_neighbor_enabled"] = val

        self.modifiers = candidate
        self._reconcile_neighbor_suspension()
        if record_event:
            self._record_mutation(
                kind="modifiers_updated",
                actor_id=actor_id,
                payload={
                    "modifiers": dict(self.modifiers),
                    "story_neighbor_only": self.story_neighbor_only,
                    "second_neighbor_suspended": self.second_neighbor_suspended,
                },
            )
        return dict(self.modifiers)

    def _reconcile_neighbor_suspension(self) -> None:
        """Auto-suspend Second Neighbor during story cutscenes/puzzles/minigames; restore in free-roam."""
        spec = BOUNDARIES[self.current_boundary]
        must_be_story_only = self.active_transition is not None or spec.requires_story_neighbor_only
        self.story_neighbor_only = must_be_story_only
        self.neighbor_actors["story_neighbor"]["zone"] = spec.zone

        if self.modifiers["second_neighbor_enabled"]:
            actor = self.neighbor_actors.setdefault(
                "second_neighbor",
                {
                    "neighbor_id": "second_neighbor",
                    "role": "extra",
                    "active": True,
                    "suspended": False,
                    "suspend_reason": None,
                    "ai_state": "patrol",
                    "target_player_id": None,
                    "zone": spec.zone,
                },
            )
            actor["zone"] = spec.zone
            if must_be_story_only or not spec.supports_second_neighbor:
                self.second_neighbor_suspended = True
                actor["active"] = False
                actor["suspended"] = True
                actor["suspend_reason"] = (
                    f"active_transition:{self.active_transition.boundary_id}"
                    if self.active_transition is not None
                    else f"story_only_boundary:{self.current_boundary}"
                )
                actor["target_player_id"] = None
                actor["ai_state"] = "suspended"
            else:
                self.second_neighbor_suspended = False
                actor["active"] = True
                actor["suspended"] = False
                actor["suspend_reason"] = None
                if actor["ai_state"] == "suspended":
                    actor["ai_state"] = "patrol"
        else:
            self.second_neighbor_suspended = False
            self.neighbor_actors.pop("second_neighbor", None)

    def update_modifiers(self, actor_id: str, updates: dict[str, Any]) -> dict[str, Any]:
        """Host-only Neighbor modifier updates."""
        self.check_timeouts()
        self._require_host(actor_id)
        self._validate_and_apply_modifiers(updates, record_event=True, actor_id=actor_id)
        return {
            "ok": True,
            "modifiers": dict(self.modifiers),
            "neighbors": {
                "story_neighbor_only": self.story_neighbor_only,
                "second_neighbor_suspended": self.second_neighbor_suspended,
                "actors": deepcopy(self.neighbor_actors),
            },
            "state_rev": self.state_rev,
            "state_hash": self.state_hash(),
        }

    def neighbor_op(
        self,
        actor_id: str,
        op: str,
        *,
        target_player_id: str | None = None,
        neighbor_id: str = "story_neighbor",
        ai_state: str | None = None,
        zone: str | None = None,
    ) -> dict[str, Any]:
        """Host-authoritative Neighbor AI state updates and single/dual-Neighbor catch handling."""
        self.check_timeouts()
        self._require_host(actor_id)

        if op == "set_state":
            actor = self.neighbor_actors.get(neighbor_id)
            if actor is None:
                raise SyncError(404, "neighbor_inactive", f"Neighbor actor '{neighbor_id}' is not present.")
            if ai_state is not None:
                if ai_state not in ("patrol", "investigate", "chase", "stunned", "stuck", "missing"):
                    raise SyncError(400, "invalid_action", f"Invalid neighbor ai_state: {ai_state}.")
                actor["ai_state"] = ai_state
            if zone is not None:
                actor["zone"] = zone
            if target_player_id is not None:
                self._require_player(target_player_id)
                actor["target_player_id"] = target_player_id
            story = self.neighbor_actors["story_neighbor"]
            self.recovery.set_neighbor_ai_available(story["ai_state"] not in ("stuck", "missing"))
            self._record_mutation(
                kind="neighbor_state_updated",
                actor_id=actor_id,
                payload={"neighbor_id": neighbor_id, "actor": deepcopy(actor)},
            )
            return {
                "ok": True,
                "neighbors": {
                    "story_neighbor_only": self.story_neighbor_only,
                    "second_neighbor_suspended": self.second_neighbor_suspended,
                    "actors": deepcopy(self.neighbor_actors),
                },
                "state_rev": self.state_rev,
                "state_hash": self.state_hash(),
            }

        if op in ("catch", "dual_catch"):
            if not target_player_id:
                raise SyncError(400, "bad_request", "target_player_id is required.")
            target = self._require_player(target_player_id)
            # Players safely hiding inside a Fear School locker are immune to mannequin/neighbor catch!
            if target.locker_id is not None:
                self._emit_trace(
                    kind="neighbor_catch_blocked_locker",
                    outcome="blocked",
                    actor_id=target_player_id,
                    details={"locker_id": target.locker_id, "neighbor_id": neighbor_id},
                )
                return {
                    "ok": True,
                    "catch": None,
                    "blocked_by_locker": target.locker_id,
                    "neighbors": {
                        "story_neighbor_only": self.story_neighbor_only,
                        "second_neighbor_suspended": self.second_neighbor_suspended,
                        "actors": deepcopy(self.neighbor_actors),
                    },
                    "state_rev": self.state_rev,
                    "state_hash": self.state_hash(),
                }

            if op == "catch":
                actor = self.neighbor_actors.get(neighbor_id)
                if actor is None or not actor.get("active"):
                    raise SyncError(
                        409,
                        "neighbor_inactive",
                        f"Neighbor actor '{neighbor_id}' is inactive or suspended.",
                    )
                ticket = self.recovery.observe_neighbor_catch(target_player_id, neighbor_id=neighbor_id)
            else:
                active_ids = tuple(
                    nid for nid, act_info in self.neighbor_actors.items() if act_info.get("active")
                )
                if not active_ids:
                    active_ids = ("story_neighbor",)
                ticket = self.recovery.observe_dual_neighbor_catch(target_player_id, active_ids)

            if ticket is not None:
                self._apply_catch_side_effects(ticket)
                self._record_mutation(
                    kind="neighbor_dual_catch" if op == "dual_catch" else "neighbor_catch",
                    actor_id=target_player_id,
                    payload={"ticket": ticket.to_dict()},
                )
            return {
                "ok": True,
                "catch": ticket.to_dict() if ticket is not None else None,
                "deduplicated": ticket is None,
                "neighbors": {
                    "story_neighbor_only": self.story_neighbor_only,
                    "second_neighbor_suspended": self.second_neighbor_suspended,
                    "actors": deepcopy(self.neighbor_actors),
                },
                "state_rev": self.state_rev,
                "state_hash": self.state_hash(),
            }

        raise SyncError(400, "invalid_action", f"Unsupported neighbor op: {op}.")

    # ------------------------------------------------------------------
    # Personal Recovery (Force Death) Integration
    # ------------------------------------------------------------------

    def _apply_catch_side_effects(self, ticket: CatchTicket) -> list[str]:
        """Apply requester-only catch side effects without disturbing other players or shared puzzles."""
        player = self.players.get(ticket.player_id)
        if player is None:
            return []
        released = self._release_player_items(
            ticket.player_id, reason=ticket.source, use_fallback=True
        )
        # Clear requester's water/wobble, locker, and stale locks — ONLY for requester!
        self._clear_player_water(player, reason=f"catch:{ticket.source}")
        if player.locker_id and player.locker_id in self.world_objects:
            if self.world_objects[player.locker_id].get("occupant_player_id") == player.player_id:
                self.world_objects[player.locker_id]["occupant_player_id"] = None
                self.world_objects[player.locker_id]["revision"] += 1
        player.locker_id = None
        player.caught = True
        player.respawning = True
        player.input_locked = True
        player.camera_mode = "catch"
        player.audio_state = "catch"
        return released

    def _restore_player_after_catch(self, player: PlayerState) -> None:
        spec = BOUNDARIES[self.current_boundary]
        player.caught = False
        player.respawning = False
        self._clear_player_water(player, reason="restore_after_catch")
        player.location = spec.safe_spawn
        if self.active_transition is None and player.queued_for_transition is None:
            player.input_locked = False
            player.camera_mode = "gameplay"
            player.audio_state = "normal"

    def recovery_op(
        self,
        player_id: str,
        op: str,
        *,
        request_id: int | None = None,
        ticket_serial: int | None = None,
        reason: str | None = None,
    ) -> dict[str, Any]:
        """Handle Force Death request, ack (respawn complete), or fail for the authenticated caller."""
        self.check_timeouts()
        player = self._require_player(player_id)

        if op == "request":
            if request_id is None or type(request_id) is not int or request_id < 1:
                raise SyncError(
                    400,
                    "force_death_rejected",
                    "request_id must be a positive integer.",
                )
            reply = self.recovery.request_force_death(player_id, request_id)
            released_items: list[str] = []
            if reply.status == RequestStatus.STARTED and reply.catch is not None:
                released_items = self._apply_catch_side_effects(reply.catch)
                self._record_mutation(
                    kind="force_death_started",
                    actor_id=player_id,
                    payload={
                        "request_id": request_id,
                        "ticket": reply.catch.to_dict(),
                        "released_items": released_items,
                        "reason": reply.reason,
                    },
                )
            elif reply.status == RequestStatus.QUEUED:
                self._record_mutation(
                    kind="force_death_queued",
                    actor_id=player_id,
                    payload={"request_id": request_id, "reason": reply.reason},
                )
            else:
                self._emit_trace(
                    kind="force_death_response",
                    outcome=reply.status.name.lower(),
                    actor_id=player_id,
                    code=f"force_death_{reply.status.name.lower()}",
                    details={"request_id": request_id, "reason": reply.reason},
                )
            return {
                "ok": reply.status in (RequestStatus.STARTED, RequestStatus.QUEUED, RequestStatus.DUPLICATE),
                "status": reply.status.name.lower(),
                "ticket": reply.catch.to_dict() if reply.catch else None,
                "released_items": released_items,
                "reason": reply.reason,
                "state_rev": self.state_rev,
                "state_hash": self.state_hash(),
            }

        if op == "ack":
            if type(ticket_serial) is not int:
                raise SyncError(400, "bad_request", "ticket_serial must be an integer.")
            finished = self.recovery.finish_catch_by_serial(player_id, ticket_serial)
            if finished is None:
                raise SyncError(
                    409,
                    "stale_catch_ticket",
                    f"Catch ticket {ticket_serial} is not active for this player.",
                    include_snapshot=True,
                )
            self._restore_player_after_catch(player)
            self._record_mutation(
                kind="force_death_completed",
                actor_id=player_id,
                payload={"ticket": finished.to_dict(), "spawn": player.location},
            )
            return {
                "ok": True,
                "status": "completed",
                "ticket": finished.to_dict(),
                "state_rev": self.state_rev,
                "state_hash": self.state_hash(),
            }

        if op == "fail":
            if type(ticket_serial) is not int:
                raise SyncError(400, "bad_request", "ticket_serial must be an integer.")
            fail_reason = reason.strip() if isinstance(reason, str) and reason.strip() else "catch_execution_failed"
            failed = self.recovery.fail_catch_by_serial(player_id, ticket_serial, reason=fail_reason)
            if failed is None:
                raise SyncError(
                    409,
                    "stale_catch_ticket",
                    f"Catch ticket {ticket_serial} is not active for this player.",
                    include_snapshot=True,
                )
            self._restore_player_after_catch(player)
            self._record_mutation(
                kind="force_death_failed",
                actor_id=player_id,
                outcome="failed",
                code="force_death_failed",
                payload={"ticket": failed.to_dict(), "reason": fail_reason},
            )
            return {
                "ok": True,
                "status": "failed",
                "ticket": failed.to_dict(),
                "reason": fail_reason,
                "state_rev": self.state_rev,
                "state_hash": self.state_hash(),
            }

        raise SyncError(400, "invalid_action", f"Unsupported recovery op: {op}.")

    # ------------------------------------------------------------------
    # Finale-1 (Giant Neighbor) & Finale-2 (Young Nicky Defense)
    # ------------------------------------------------------------------

    def finale_op(
        self,
        player_id: str,
        op: str,
        *,
        device_id: str | None = None,
        phase: int | None = None,
        request_id: str | None = None,
    ) -> dict[str, Any]:
        self.check_timeouts()
        player = self._require_interactive_player(player_id)
        cached = self._get_cached_request(player, "finale", op, request_id)
        if cached is not None:
            return cached

        if op == "activate_device":
            if not isinstance(device_id, str) or device_id not in self.world_objects:
                raise SyncError(404, "object_not_found", f"Unknown Finale device: {device_id}.")
            obj = self.world_objects[device_id]
            if obj["kind"] != "finale_device":
                raise SyncError(400, "invalid_action", f"{device_id} is not a Finale-1 device.")
            # Deduplicate simultaneous activations of the same already-activated device.
            if device_id in self.finale_1_devices_used:
                response = {
                    "ok": True,
                    "outcome": "already_activated",
                    "finale": self._finale_dict(),
                    "state_rev": self.state_rev,
                    "state_hash": self.state_hash(),
                }
                self._store_cached_request(player, "finale", op, request_id, response)
                return response
            obj["activated"] = True
            obj["uses"] += 1
            obj["revision"] += 1
            self.finale_1_devices_used.append(device_id)
            if self.finale_1_hits < FINALE_1_REQUIRED_HITS:
                self.finale_1_hits += 1
            if self.finale_1_hits >= FINALE_1_REQUIRED_HITS:
                self.finale_1_upper_house_unlocked = True
                entrance = self.world_objects["entrance_finale_upper_house"]
                entrance["locked"] = False
                entrance["open"] = True
                entrance["revision"] += 1
            self._record_mutation(
                kind="finale_1_device_activated",
                actor_id=player_id,
                payload={"device_id": device_id, "finale": self._finale_dict()},
            )

        elif op == "enter_upper_house":
            if not self.finale_1_upper_house_unlocked:
                raise SyncError(
                    409,
                    "invalid_finale_phase",
                    "Upper house entrance is still locked; complete Finale-1 hits first.",
                    include_snapshot=True,
                )
            if player_id not in self.finale_1_players_in_upper_house:
                self.finale_1_players_in_upper_house.append(player_id)
            if "FINALE-1" not in self.completed_boundaries:
                self.completed_boundaries.append("FINALE-1")
                self.current_boundary = "FINALE-2"
                self.objective = BOUNDARIES["FINALE-2"].default_objective
                self._reconcile_neighbor_suspension()
            self._record_mutation(
                kind="finale_1_enter_upper_house",
                actor_id=player_id,
                payload={"player_id": player_id, "finale": self._finale_dict()},
            )

        elif op == "advance_defense":
            if type(phase) is not int or not (1 <= phase <= FINALE_2_REQUIRED_DEFENSE_PHASES):
                raise SyncError(
                    400,
                    "invalid_finale_phase",
                    f"Defense phase must be between 1 and {FINALE_2_REQUIRED_DEFENSE_PHASES}.",
                )
            if phase in self.finale_2_completed_phases:
                response = {
                    "ok": True,
                    "outcome": "already_completed",
                    "finale": self._finale_dict(),
                    "state_rev": self.state_rev,
                    "state_hash": self.state_hash(),
                }
                self._store_cached_request(player, "finale", op, request_id, response)
                return response
            if phase != self.finale_2_defense_phase + 1:
                raise SyncError(
                    409,
                    "invalid_finale_phase",
                    f"Expected defense phase {self.finale_2_defense_phase + 1}, got {phase}.",
                    include_snapshot=True,
                )
            self.finale_2_defense_phase = phase
            self.finale_2_completed_phases.append(phase)
            if self.finale_2_defense_phase >= FINALE_2_REQUIRED_DEFENSE_PHASES:
                self.finale_2_closing_door_unlocked = True
                door = self.world_objects["door_finale_closing"]
                door["locked"] = False
                door["revision"] += 1
            self._record_mutation(
                kind="finale_2_defense_advanced",
                actor_id=player_id,
                payload={"phase": phase, "finale": self._finale_dict()},
            )

        elif op == "complete":
            if not self.finale_2_closing_door_unlocked:
                raise SyncError(
                    409,
                    "invalid_finale_phase",
                    "Complete all Finale-2 defense phases before opening the closing door.",
                    include_snapshot=True,
                )
            if self.finale_2_credits_committed:
                response = {
                    "ok": True,
                    "outcome": "already_committed",
                    "finale": self._finale_dict(),
                    "state_rev": self.state_rev,
                    "state_hash": self.state_hash(),
                }
                self._store_cached_request(player, "finale", op, request_id, response)
                return response
            self.finale_2_credits_committed = True
            door = self.world_objects["door_finale_closing"]
            door["open"] = True
            door["revision"] += 1
            if "FINALE-2" not in self.completed_boundaries:
                self.completed_boundaries.append("FINALE-2")
            self.phase = "completed"
            self.checkpoint = "FINALE-2:complete"
            self.epoch += 1
            for p in self.players.values():
                p.input_locked = False
                p.camera_mode = "gameplay"
                p.audio_state = "normal"
                self._clear_player_water(p, reason="finale_2_completed")
            self._record_mutation(
                kind="finale_2_completed",
                actor_id=player_id,
                payload={"finale": self._finale_dict(), "epoch": self.epoch},
            )

        else:
            raise SyncError(400, "invalid_action", f"Unsupported finale op: {op}.")

        response = {
            "ok": True,
            "finale": self._finale_dict(),
            "state_rev": self.state_rev,
            "state_hash": self.state_hash(),
        }
        self._store_cached_request(player, "finale", op, request_id, response)
        return response
