"""Cross-player snapshot and trace diffing tool for Kaffeins Patches.

Compares a host snapshot or trace against one or more guest snapshots/traces
(including UE4SS ``[KaffeinsRetailProbe][JSONL]`` logs) to pinpoint the exact
first diverging event, subsystem hash, and player-to-player mismatch class
(e.g., Red Key visible to one player and invisible to another, desynced doors,
water wobble leaks, cutscene barrier drift, cart mismatch, ability/locker/catch
desync, and Neighbor modifier mismatch).
"""

from __future__ import annotations

import argparse
from collections import Counter
from dataclasses import asdict, dataclass, field
import json
import math
from pathlib import Path
import re
from typing import Any, Mapping, Sequence

RETAIL_TRACE_MARKER = "[KaffeinsRetailProbe][JSONL]"
SYNC_TRACE_MARKER = "[SYNC]"
TRACE_BYTE_LIMIT = 4 * 1024 * 1024

SUBSYSTEM_HASH_KEYS = ("items", "world", "cart", "cutscene", "players")

MISMATCH_SEVERITY = {
    "item_visibility_split_brain": "critical",
    "cutscene_barrier_desync": "critical",
    "checkpoint_or_act_drift": "critical",
    "catch_or_recovery_desync": "high",
    "world_object_state_mismatch": "high",
    "cart_state_mismatch": "high",
    "locker_occupancy_desync": "high",
    "water_effect_leak": "medium",
    "ability_state_mismatch": "medium",
    "neighbor_modifier_mismatch": "medium",
    "subsystem_hash_mismatch": "high",
    "event_stream_divergence": "high",
    "capture_incomplete": "medium",
}

_STEAM_ID_RE = re.compile(r"\b7656\d{13}\b")
_IPV4_RE = re.compile(r"\b(?:\d{1,3}\.){3}\d{1,3}\b")
_SECRET_KV_RE = re.compile(
    r"(?i)\b([a-z0-9_]*(?:password|passwd|token|secret|resume)[a-z0-9_]*)\s*([:=])\s*[^\s,;\"']+"
)


def _scrub(value: Any) -> Any:
    if isinstance(value, str):
        text = _SECRET_KV_RE.sub(lambda m: f"{m.group(1)}{m.group(2)}[REDACTED]", value)
        text = _STEAM_ID_RE.sub("[STEAM_ID]", text)
        text = _IPV4_RE.sub("[IP]", text)
        return text
    if isinstance(value, dict):
        out: dict[str, Any] = {}
        for k, v in value.items():
            ks = str(k)
            if any(part in ks.lower() for part in ("password", "passwd", "token", "secret", "resume")):
                out[ks] = "[REDACTED]"
            else:
                out[ks] = _scrub(v)
        return out
    if isinstance(value, list):
        return [_scrub(item) for item in value]
    return value


@dataclass
class Mismatch:
    category: str
    severity: str
    peer: str
    target: str
    summary: str
    host_value: Any = None
    guest_value: Any = None
    state_rev_host: int | None = None
    state_rev_guest: int | None = None

    def to_dict(self) -> dict[str, Any]:
        return _scrub(asdict(self))


@dataclass
class FirstDivergence:
    peer: str
    key: dict[str, Any]
    reason: str
    host_event: dict[str, Any] | None = None
    guest_event: dict[str, Any] | None = None

    def to_dict(self) -> dict[str, Any]:
        return _scrub(asdict(self))


@dataclass
class DiffReport:
    host_label: str
    guest_labels: list[str]
    same_revision: bool
    host_rev: int | None
    guest_revs: dict[str, int | None]
    mismatches: list[Mismatch] = field(default_factory=list)
    first_divergences: list[FirstDivergence] = field(default_factory=list)
    sync_coverage: dict[str, dict[str, Any]] = field(default_factory=dict)

    @property
    def ok(self) -> bool:
        return not self.mismatches and not self.first_divergences

    def counts_by_category(self) -> dict[str, int]:
        counts = Counter(m.category for m in self.mismatches)
        for fd in self.first_divergences:
            counts["event_stream_divergence"] += 1
        return dict(sorted(counts.items()))

    def to_dict(self) -> dict[str, Any]:
        return _scrub({
            "ok": self.ok,
            "host_label": self.host_label,
            "guest_labels": list(self.guest_labels),
            "same_revision": self.same_revision,
            "host_rev": self.host_rev,
            "guest_revs": dict(self.guest_revs),
            "mismatch_counts": self.counts_by_category(),
            "total_mismatches": len(self.mismatches) + len(self.first_divergences),
            "first_divergences": [fd.to_dict() for fd in self.first_divergences],
            "mismatches": [m.to_dict() for m in self.mismatches],
            "sync_coverage": self.sync_coverage,
        })


def _add(
    out: list[Mismatch],
    category: str,
    peer: str,
    target: str,
    summary: str,
    host_value: Any = None,
    guest_value: Any = None,
    host_rev: int | None = None,
    guest_rev: int | None = None,
) -> None:
    out.append(
        Mismatch(
            category=category,
            severity=MISMATCH_SEVERITY.get(category, "medium"),
            peer=peer,
            target=target,
            summary=summary,
            host_value=host_value,
            guest_value=guest_value,
            state_rev_host=host_rev,
            state_rev_guest=guest_rev,
        )
    )


def _as_int(value: Any) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    return None


def _compare_items(
    host_items: Mapping[str, Any],
    guest_items: Mapping[str, Any],
    peer: str,
    host_rev: int | None,
    guest_rev: int | None,
    out: list[Mismatch],
) -> None:
    all_ids = sorted(set(host_items.keys()) | set(guest_items.keys()))
    for item_id in all_ids:
        hi = host_items.get(item_id)
        gi = guest_items.get(item_id)
        if hi is None or gi is None:
            _add(
                out,
                "item_visibility_split_brain",
                peer,
                item_id,
                f"Item '{item_id}' present on one client only (missing on {'host' if hi is None else peer}).",
                hi is not None,
                gi is not None,
                host_rev,
                guest_rev,
            )
            continue
        if not isinstance(hi, Mapping) or not isinstance(gi, Mapping):
            if hi != gi:
                _add(out, "item_visibility_split_brain", peer, item_id, f"Item '{item_id}' record mismatch.", hi, gi, host_rev, guest_rev)
            continue

        # Check visibility split-brain first (e.g., Act 1 Red Key on floor for one player only)
        h_vis = hi.get("visible_in_world")
        g_vis = gi.get("visible_in_world")
        if h_vis != g_vis:
            _add(
                out,
                "item_visibility_split_brain",
                peer,
                item_id,
                f"Item '{item_id}' world visibility split-brain: host visible_in_world={h_vis} vs {peer} visible_in_world={g_vis}.",
                {"visible_in_world": h_vis, "state": hi.get("state"), "owner": hi.get("owner_player_id")},
                {"visible_in_world": g_vis, "state": gi.get("state"), "owner": gi.get("owner_player_id")},
                host_rev,
                guest_rev,
            )
            continue

        for field_name in ("visible", "state", "owner_player_id", "owner_gen", "render_mode", "placed_target", "revision", "checksum"):
            if hi.get(field_name) != gi.get(field_name):
                _add(
                    out,
                    "item_visibility_split_brain",
                    peer,
                    f"{item_id}.{field_name}",
                    f"Item '{item_id}' field '{field_name}' diverges: host={hi.get(field_name)!r} vs {peer}={gi.get(field_name)!r}.",
                    hi.get(field_name),
                    gi.get(field_name),
                    host_rev,
                    guest_rev,
                )
                break


def _compare_world_objects(
    host_world: Mapping[str, Any],
    guest_world: Mapping[str, Any],
    peer: str,
    host_rev: int | None,
    guest_rev: int | None,
    out: list[Mismatch],
) -> None:
    all_ids = sorted(set(host_world.keys()) | set(guest_world.keys()))
    for obj_id in all_ids:
        ho = host_world.get(obj_id)
        go = guest_world.get(obj_id)
        if ho != go:
            _add(
                out,
                "world_object_state_mismatch",
                peer,
                obj_id,
                f"World object '{obj_id}' state diverges between host and {peer}.",
                ho,
                go,
                host_rev,
                guest_rev,
            )


def _compare_players(
    host_players: Mapping[str, Any],
    guest_players: Mapping[str, Any],
    peer: str,
    host_rev: int | None,
    guest_rev: int | None,
    out: list[Mismatch],
) -> None:
    all_ids = sorted(set(host_players.keys()) | set(guest_players.keys()))
    for pid in all_ids:
        hp = host_players.get(pid)
        gp = guest_players.get(pid)
        if hp is None or gp is None:
            _add(
                out,
                "checkpoint_or_act_drift",
                peer,
                f"player:{pid}",
                f"Player '{pid}' roster mismatch (missing on {'host' if hp is None else peer}).",
                hp is not None,
                gp is not None,
                host_rev,
                guest_rev,
            )
            continue
        if not isinstance(hp, Mapping) or not isinstance(gp, Mapping):
            continue

        # Water wobble leak check (both internal invariant and cross-peer mismatch)
        for label, pdata in (("host", hp), (peer, gp)):
            if not pdata.get("in_water") and (pdata.get("water_wobble") or pdata.get("audio_state") == "underwater"):
                _add(
                    out,
                    "water_effect_leak",
                    peer,
                    f"{pid}@{label}",
                    f"Water effect leak on {label} for '{pid}': water_wobble/audio_state active while in_water=False.",
                    {"in_water": hp.get("in_water"), "water_wobble": hp.get("water_wobble"), "audio_state": hp.get("audio_state")},
                    {"in_water": gp.get("in_water"), "water_wobble": gp.get("water_wobble"), "audio_state": gp.get("audio_state")},
                    host_rev,
                    guest_rev,
                )
        if (
            hp.get("in_water") != gp.get("in_water")
            or hp.get("water_wobble") != gp.get("water_wobble")
            or hp.get("water_zone") != gp.get("water_zone")
        ):
            _add(
                out,
                "water_effect_leak",
                peer,
                f"player:{pid}",
                f"Player '{pid}' water state differs between host and {peer}.",
                {"in_water": hp.get("in_water"), "water_wobble": hp.get("water_wobble"), "water_zone": hp.get("water_zone")},
                {"in_water": gp.get("in_water"), "water_wobble": gp.get("water_wobble"), "water_zone": gp.get("water_zone")},
                host_rev,
                guest_rev,
            )

        # Locker occupancy desync (Fear School hiding spots)
        if hp.get("locker_id") != gp.get("locker_id"):
            _add(
                out,
                "locker_occupancy_desync",
                peer,
                f"player:{pid}",
                f"Player '{pid}' locker occupancy diverges: host={hp.get('locker_id')!r} vs {peer}={gp.get('locker_id')!r}.",
                hp.get("locker_id"),
                gp.get("locker_id"),
                host_rev,
                guest_rev,
            )

        # Catch / Force Death / input-lock desync
        for field_name in ("caught", "respawning", "input_locked", "camera_mode"):
            if hp.get(field_name) != gp.get(field_name):
                _add(
                    out,
                    "catch_or_recovery_desync",
                    peer,
                    f"{pid}.{field_name}",
                    f"Player '{pid}' recovery/lock field '{field_name}' diverges: host={hp.get(field_name)!r} vs {peer}={gp.get(field_name)!r}.",
                    hp.get(field_name),
                    gp.get(field_name),
                    host_rev,
                    guest_rev,
                )
                break

        # Ability mismatch
        h_ab = sorted(hp.get("abilities") or []) if isinstance(hp.get("abilities"), (list, tuple, set)) else hp.get("abilities")
        g_ab = sorted(gp.get("abilities") or []) if isinstance(gp.get("abilities"), (list, tuple, set)) else gp.get("abilities")
        if h_ab != g_ab:
            _add(
                out,
                "ability_state_mismatch",
                peer,
                f"player:{pid}",
                f"Player '{pid}' abilities diverge between host and {peer}.",
                h_ab,
                g_ab,
                host_rev,
                guest_rev,
            )


def diff_snapshots(
    host_snapshot: Mapping[str, Any],
    guest_snapshot: Mapping[str, Any],
    *,
    host_label: str = "host",
    guest_label: str = "guest",
) -> DiffReport:
    """Compare one host snapshot against one guest snapshot."""
    host_rev = _as_int(host_snapshot.get("state_rev"))
    guest_rev = _as_int(guest_snapshot.get("state_rev"))
    mismatches: list[Mismatch] = []

    # 1. Composite & per-subsystem hashes
    if host_snapshot.get("state_hash") != guest_snapshot.get("state_hash"):
        _add(
            mismatches,
            "subsystem_hash_mismatch",
            guest_label,
            "state_hash",
            f"Composite state_hash diverges: host={host_snapshot.get('state_hash')} vs {guest_label}={guest_snapshot.get('state_hash')}.",
            host_snapshot.get("state_hash"),
            guest_snapshot.get("state_hash"),
            host_rev,
            guest_rev,
        )
    h_hashes = host_snapshot.get("hashes") if isinstance(host_snapshot.get("hashes"), Mapping) else {}
    g_hashes = guest_snapshot.get("hashes") if isinstance(guest_snapshot.get("hashes"), Mapping) else {}
    for sub in SUBSYSTEM_HASH_KEYS:
        if (h_hashes or g_hashes) and h_hashes.get(sub) != g_hashes.get(sub):
            _add(
                mismatches,
                "subsystem_hash_mismatch",
                guest_label,
                f"hashes.{sub}",
                f"Subsystem '{sub}' hash diverges: host={h_hashes.get(sub)} vs {guest_label}={g_hashes.get(sub)}.",
                h_hashes.get(sub),
                g_hashes.get(sub),
                host_rev,
                guest_rev,
            )

    # 2. Act / checkpoint / boundary / routes
    for key in ("act", "checkpoint", "current_boundary"):
        if host_snapshot.get(key) != guest_snapshot.get(key):
            _add(
                mismatches,
                "checkpoint_or_act_drift",
                guest_label,
                key,
                f"Campaign field '{key}' diverges: host={host_snapshot.get(key)!r} vs {guest_label}={guest_snapshot.get(key)!r}.",
                host_snapshot.get(key),
                guest_snapshot.get(key),
                host_rev,
                guest_rev,
            )
    if host_snapshot.get("routes") != guest_snapshot.get("routes"):
        _add(
            mismatches,
            "checkpoint_or_act_drift",
            guest_label,
            "routes",
            f"Act 2 routes state diverges between host and {guest_label}.",
            host_snapshot.get("routes"),
            guest_snapshot.get("routes"),
            host_rev,
            guest_rev,
        )

    # 3. Cutscene / transition barrier
    if host_snapshot.get("epoch") != guest_snapshot.get("epoch") or host_snapshot.get("cutscene") != guest_snapshot.get("cutscene"):
        _add(
            mismatches,
            "cutscene_barrier_desync",
            guest_label,
            "cutscene",
            f"Cutscene/transition barrier state diverges between host and {guest_label}.",
            {"epoch": host_snapshot.get("epoch"), "cutscene": host_snapshot.get("cutscene")},
            {"epoch": guest_snapshot.get("epoch"), "cutscene": guest_snapshot.get("cutscene")},
            host_rev,
            guest_rev,
        )

    # 4. Items (incl. Red Key visibility split-brain)
    if isinstance(host_snapshot.get("items"), Mapping) or isinstance(guest_snapshot.get("items"), Mapping):
        _compare_items(
            host_snapshot.get("items") or {},
            guest_snapshot.get("items") or {},
            guest_label,
            host_rev,
            guest_rev,
            mismatches,
        )

    # 5. World objects (doors, locks, valves, boards, switches, ladders)
    if isinstance(host_snapshot.get("world_objects"), Mapping) or isinstance(guest_snapshot.get("world_objects"), Mapping):
        _compare_world_objects(
            host_snapshot.get("world_objects") or {},
            guest_snapshot.get("world_objects") or {},
            guest_label,
            host_rev,
            guest_rev,
            mismatches,
        )

    # 6. Fear Supermarket cart
    if host_snapshot.get("cart") != guest_snapshot.get("cart"):
        _add(
            mismatches,
            "cart_state_mismatch",
            guest_label,
            "cart",
            f"Fear Supermarket cart diverges between host and {guest_label}.",
            host_snapshot.get("cart"),
            guest_snapshot.get("cart"),
            host_rev,
            guest_rev,
        )

    # 7. Neighbor modifiers & Second Neighbor suspension
    if host_snapshot.get("modifiers") != guest_snapshot.get("modifiers") or host_snapshot.get("neighbors") != guest_snapshot.get("neighbors"):
        _add(
            mismatches,
            "neighbor_modifier_mismatch",
            guest_label,
            "modifiers/neighbors",
            f"Neighbor modifiers or Second Neighbor suspension state diverges between host and {guest_label}.",
            {"modifiers": host_snapshot.get("modifiers"), "neighbors": host_snapshot.get("neighbors")},
            {"modifiers": guest_snapshot.get("modifiers"), "neighbors": guest_snapshot.get("neighbors")},
            host_rev,
            guest_rev,
        )

    # 8. Team abilities
    h_team = sorted(host_snapshot.get("team_abilities") or []) if isinstance(host_snapshot.get("team_abilities"), (list, tuple, set)) else host_snapshot.get("team_abilities")
    g_team = sorted(guest_snapshot.get("team_abilities") or []) if isinstance(guest_snapshot.get("team_abilities"), (list, tuple, set)) else guest_snapshot.get("team_abilities")
    if h_team != g_team:
        _add(
            mismatches,
            "ability_state_mismatch",
            guest_label,
            "team_abilities",
            f"Team abilities diverge between host and {guest_label}.",
            h_team,
            g_team,
            host_rev,
            guest_rev,
        )

    # 9. Players (water wobble leak, locker occupancy, catch/lock, per-player abilities)
    if isinstance(host_snapshot.get("players"), Mapping) or isinstance(guest_snapshot.get("players"), Mapping):
        _compare_players(
            host_snapshot.get("players") or {},
            guest_snapshot.get("players") or {},
            guest_label,
            host_rev,
            guest_rev,
            mismatches,
        )

    return DiffReport(
        host_label=host_label,
        guest_labels=[guest_label],
        same_revision=(host_rev == guest_rev),
        host_rev=host_rev,
        guest_revs={guest_label: guest_rev},
        mismatches=mismatches,
    )


def _event_align_key(event: Mapping[str, Any]) -> tuple[str, int, str, str]:
    return (
        str(event.get("session_id") or ""),
        _as_int(event.get("state_rev")) or 0,
        str(event.get("transition_id") or ""),
        str(event.get("event_id") or ""),
    )


def _event_signature(event: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "kind": event.get("kind") or event.get("event_type") or event.get("type"),
        "outcome": event.get("outcome") or event.get("status"),
        "act": event.get("act"),
        "boundary_id": event.get("boundary_id"),
        "epoch": event.get("epoch"),
        "state_hash": event.get("state_hash") or event.get("actual_hash"),
        "code": event.get("code") or event.get("error_code"),
    }


def diff_event_traces(
    host_events: Sequence[Mapping[str, Any]],
    guest_events: Sequence[Mapping[str, Any]],
    *,
    peer: str = "guest",
) -> FirstDivergence | None:
    """Align two event streams by (session_id, state_rev, transition_id, event_id)
    and return the first diverging event, or None if aligned."""
    host_map = {_event_align_key(ev): ev for ev in host_events if isinstance(ev, Mapping)}
    guest_map = {_event_align_key(ev): ev for ev in guest_events if isinstance(ev, Mapping)}

    for key in sorted(set(host_map.keys()) | set(guest_map.keys())):
        he = host_map.get(key)
        ge = guest_map.get(key)
        key_dict = {
            "session_id": key[0] or None,
            "state_rev": key[1],
            "transition_id": key[2] or None,
            "event_id": key[3] or None,
        }
        if he is None:
            return FirstDivergence(peer=peer, key=key_dict, reason="missing_on_host", host_event=None, guest_event=dict(ge))
        if ge is None:
            return FirstDivergence(peer=peer, key=key_dict, reason="missing_on_guest", host_event=dict(he), guest_event=None)
        if _event_signature(he) != _event_signature(ge):
            return FirstDivergence(peer=peer, key=key_dict, reason="event_payload_mismatch", host_event=dict(he), guest_event=dict(ge))
    return None


def load_capture(path: Path) -> tuple[dict[str, Any] | None, list[dict[str, Any]]]:
    """Load a snapshot JSON, diagnostics JSON, JSONL trace, or raw UE4SS log."""
    with path.open("rb") as source:
        raw = source.read(TRACE_BYTE_LIMIT + 1)
    if len(raw) > TRACE_BYTE_LIMIT:
        raise ValueError(f"{path.name} exceeds {TRACE_BYTE_LIMIT} byte limit.")
    text = raw.decode("utf-8", errors="replace").strip()
    if not text:
        return None, []

    # Try single JSON object/array first
    if text.startswith("{") or text.startswith("["):
        try:
            data = json.loads(text)
            if isinstance(data, dict):
                if isinstance(data.get("snapshot"), dict):
                    events = data.get("events") if isinstance(data.get("events"), list) else []
                    return data["snapshot"], [e for e in events if isinstance(e, dict)]
                if "items" in data or "state_hash" in data or "world_objects" in data:
                    events = data.get("events") if isinstance(data.get("events"), list) else []
                    return data, [e for e in events if isinstance(e, dict)]
                if isinstance(data.get("events"), list):
                    return None, [e for e in data["events"] if isinstance(e, dict)]
                return None, [data]
            if isinstance(data, list):
                return None, [e for e in data if isinstance(e, dict)]
        except json.JSONDecodeError:
            pass

    # Fallback: line-delimited JSON, UE4SS [KaffeinsRetailProbe][JSONL], or [PY]/[LUA] lines with JSON payloads
    decoder = json.JSONDecoder()
    events: list[dict[str, Any]] = []
    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue
        marker = SYNC_TRACE_MARKER if SYNC_TRACE_MARKER in line else RETAIL_TRACE_MARKER
        if marker in line:
            payload = line.split(marker, 1)[1].strip()
            try:
                rec = json.loads(payload)
                if isinstance(rec, dict):
                    if marker == SYNC_TRACE_MARKER:
                        rec.setdefault("sync_schema", 0)
                    events.append(rec)
            except json.JSONDecodeError:
                continue
        elif "[PY]" in line or "[LUA]" in line:
            brace_idx = line.find("{")
            if brace_idx == -1:
                continue
            try:
                rec, _ = decoder.raw_decode(line, brace_idx)
                if isinstance(rec, dict):
                    events.append(rec)
            except json.JSONDecodeError:
                continue
        elif line.startswith("{"):
            try:
                rec = json.loads(line)
                if isinstance(rec, dict):
                    events.append(rec)
            except json.JSONDecodeError:
                continue
        else:
            continue
    return None, events


def _readback_differences(expected: Mapping[str, Any], observed: Mapping[str, Any]) -> list[str]:
    differences = []
    for field, value in expected.items():
        actual = observed.get(field)
        if (field == "cart_pos" and type(value) in (int, float) and type(actual) in (int, float)
                and abs(value) <= 500000 and abs(actual) <= 500000):
            agrees = math.isclose(actual, value, rel_tol=0, abs_tol=0.051)
        else:
            agrees = type(value) is type(actual) and value == actual
        if not agrees:
            differences.append(field)
    return differences


def _diff_sync_records(host_events, guest_events, label, session, mismatches):
    def sessions(events):
        return [r["trace_id"] for r in events if r.get("sync_schema") == 1
                and isinstance(r.get("trace_id"), str) and re.fullmatch(r"[a-f0-9]{24}", r["trace_id"])]

    host_ids, guest_ids = sessions(host_events), sessions(guest_events)
    chosen = session or (host_ids[-1] if host_ids else "")
    if chosen not in host_ids or chosen not in guest_ids or (not session and chosen != guest_ids[-1]):
        _add(mismatches, "capture_incomplete", label, "trace_id",
             "Provide both logs from the same playtest session, or select a shared ID with --sync-session.")
        return {}

    host = [r for r in host_events if r.get("trace_id") == chosen]
    guest = [r for r in guest_events if r.get("trace_id") == chosen]
    authority = {}
    for rec in host:
        extra = rec.get("extra")
        if rec.get("side") != "py" or not isinstance(extra, dict):
            continue
        epoch, obj, rev = rec.get("epoch"), rec.get("obj_id"), extra.get("object_rev")
        if type(epoch) is int and isinstance(obj, str) and obj and type(rev) is int and isinstance(extra.get("expected"), dict):
            authority[epoch, obj, rev] = extra["expected"]

    paired = set()
    checked = 0
    for records, role in ((host, "host"), (guest, "guest")):
        latest_readback = {}
        for rec in records:
            epoch, obj, rev = rec.get("epoch"), rec.get("obj_id"), rec.get("rev")
            if (rec.get("event") != "actor_readback" or type(epoch) is not int
                    or not isinstance(obj, str) or not obj or type(rev) is not int):
                continue
            latest_readback[epoch, obj] = rec
            key = epoch, obj, rev
            actual = rec.get("after")
            if rec.get("outcome") != "applied" or not isinstance(actual, dict):
                continue
            expected = authority.get(key)
            if expected is not None and role == "guest":
                paired.add(key)
            if expected is None:
                expected = rec.get("expected")
            if not isinstance(expected, dict) or not expected:
                continue
            checked += 1
            differences = _readback_differences(expected, actual)
            if differences:
                _add(mismatches, "world_object_state_mismatch", label, obj,
                     f"{role} epoch {epoch} object revision {rev} differs in {', '.join(differences)}.",
                     expected, actual, rev, rev)
        for (epoch, obj), rec in latest_readback.items():
            if rec.get("outcome") == "readback_exhausted":
                _add(mismatches, "world_object_state_mismatch", label, obj,
                     f"{role} epoch {epoch} object revision {rec['rev']} exhausted readback retries.",
                     rec.get("expected"), rec.get("after"), rec["rev"], rec["rev"])

    if not paired:
        _add(mismatches, "capture_incomplete", label, "actor_readback",
             "No guest readback matched an authoritative host object revision in these logs.")
    return {"trace_id": chosen, "host_records": len(host), "guest_records": len(guest),
            "paired_object_revisions": len(paired), "total_applied_readbacks": checked}


def compare_captures(
    host_path: Path,
    guest_paths: Sequence[Path],
    *,
    sync_session: str | None = None,
) -> DiffReport:
    host_snap, host_events = load_capture(host_path)
    guest_labels = [p.stem for p in guest_paths]
    all_mismatches: list[Mismatch] = []
    first_divs: list[FirstDivergence] = []
    guest_revs: dict[str, int | None] = {}
    host_rev = _as_int(host_snap.get("state_rev")) if host_snap else None
    same_rev = True
    sync_coverage = {}

    for gp in guest_paths:
        label = gp.stem
        guest_snap, guest_events = load_capture(gp)
        if sync_session or any("sync_schema" in r for r in host_events + guest_events):
            sync_coverage[label] = _diff_sync_records(host_events, guest_events, label, sync_session, all_mismatches)
            continue
        if (host_snap is None and not host_events) or (guest_snap is None and not guest_events):
            _add(all_mismatches, "capture_incomplete", label, "capture",
                 "At least one capture contains no supported snapshots or trace records.")
            continue
        g_rev = _as_int(guest_snap.get("state_rev")) if guest_snap else None
        guest_revs[label] = g_rev
        if host_rev != g_rev:
            same_rev = False
        if host_snap is not None and guest_snap is not None:
            rep = diff_snapshots(host_snap, guest_snap, host_label=host_path.stem, guest_label=label)
            all_mismatches.extend(rep.mismatches)
        if host_events or guest_events:
            fd = diff_event_traces(host_events, guest_events, peer=label)
            if fd is not None:
                first_divs.append(fd)

    return DiffReport(
        host_label=host_path.stem,
        guest_labels=guest_labels,
        same_revision=same_rev,
        host_rev=host_rev,
        guest_revs=guest_revs,
        mismatches=all_mismatches,
        first_divergences=first_divs,
        sync_coverage=sync_coverage,
    )


def format_report_text(report: DiffReport) -> str:
    data = report.to_dict()
    if report.ok:
        status = "OK (no mismatches)"
    elif set(data["mismatch_counts"]) == {"capture_incomplete"}:
        status = "INCONCLUSIVE (capture incomplete)"
    else:
        status = "MISMATCHES DETECTED"
    lines = [
        f"Trace Diff Report — host={data['host_label']} vs guests={', '.join(data['guest_labels'])}",
        f"Status: {status}",
    ]
    if data["host_rev"] is not None or any(rev is not None for rev in data["guest_revs"].values()):
        lines.append(f"Host rev: {data['host_rev']} | Guest revs: {data['guest_revs']}")
    if data["mismatch_counts"]:
        lines.append("Categories: " + ", ".join(f"{k}={v}" for k, v in data["mismatch_counts"].items()))
    for peer, coverage in data["sync_coverage"].items():
        if coverage:
            lines.append(f"[SYNC] peer={peer} trace_id={coverage['trace_id']} "
                         f"host_records={coverage['host_records']} guest_records={coverage['guest_records']} "
                         f"paired_object_revisions={coverage['paired_object_revisions']} "
                         f"total_applied_readbacks={coverage['total_applied_readbacks']}")
    for fd in data["first_divergences"]:
        lines.append(
            f"[FIRST DIVERGENCE] peer={fd['peer']} reason={fd['reason']} "
            f"rev={fd['key']['state_rev']} event={fd['key']['event_id']} transition={fd['key']['transition_id']}"
        )
    for m in data["mismatches"]:
        lines.append(f"[{m['severity'].upper()}] {m['category']} ({m['peer']} / {m['target']}): {m['summary']}")
    return "\n".join(lines)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Diff host and guest Kaffeins Patches snapshots or traces.")
    parser.add_argument("--host", required=True, type=Path, help="Host snapshot/trace JSON or UE4SS log.")
    parser.add_argument("--guest", required=True, action="append", type=Path, help="Guest snapshot/trace JSON or UE4SS log (repeatable).")
    parser.add_argument("--json", action="store_true", help="Output structured JSON.")
    parser.add_argument("--text", action="store_true", help="Output human-readable text (default).")
    parser.add_argument("--sync-session", help="Compare a specific 24-character [SYNC] trace ID.")
    args = parser.parse_args(argv)

    report = compare_captures(args.host, args.guest, sync_session=args.sync_session)
    if args.json:
        print(json.dumps(report.to_dict(), indent=2, allow_nan=False))
    else:
        print(format_report_text(report))
    return 0 if report.ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
