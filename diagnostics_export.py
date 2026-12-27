"""Privacy-scrubbed diagnostic bundle generator for Kaffeins Patches."""

import argparse
from collections import Counter
from collections.abc import Iterable, Mapping
from datetime import datetime, timezone
import hashlib
import json
import math
import os
from pathlib import Path
import re
import tempfile
import traceback

from patch_install import summarize_options_status
import stability
from sync_engine import install_exception_hooks, log_event


SCHEMA_VERSION = "1.0"
TRACE_BYTE_LIMIT = 4 * 1024 * 1024
RETAIL_TRACE_MARKER = "[KaffeinsRetailProbe][JSONL]"
MAX_EVENTS = 2000
MAX_STRING_LENGTH = 200
MAX_SAMPLE_REFS = 5

_SENSITIVE_KEY_PARTS = (
    "password",
    "passwd",
    "token",
    "secret",
    "auth",
    "cookie",
    "credential",
    "login",
    "machine",
    "email",
    "path",
    "dir",
    "dump",
    "stack",
    "env",
    "address",
    "host_addr",
    "raw",
    "xml",
    "header",
    "apikey",
    "api_key",
    "resume",
)

_ALLOWED_EVENT_KEYS = frozenset({
    "event_id",
    "seq",
    "state_rev",
    "client_rev",
    "server_rev",
    "epoch",
    "session_id",
    "lobby_id",
    "act",
    "boundary_id",
    "boundary_state",
    "transition_id",
    "event_type",
    "type",
    "category",
    "kind",
    "source",
    "source_layer",
    "role",
    "actor",
    "player_id",
    "target_id",
    "item_id",
    "door_id",
    "outcome",
    "reason",
    "error_code",
    "code",
    "status",
    "state",
    "state_hash",
    "expected_hash",
    "actual_hash",
    "visibility",
    "expected_visibility",
    "actual_visibility",
    "visible",
    "in_water",
    "water_wobble",
    "locked",
    "input_locked",
    "camera_mode",
    "audio_state",
    "timestamp",
    "elapsed_ms",
    "count",
    "ready",
    "ack",
    "skipped",
    "deferred",
    "reconnected",
    "late_join_queued",
    "cart_count",
    "expected_cart_count",
    "neighbor_count",
    "story_neighbor_only",
    "second_neighbor_suspended",
    "owner_gen",
    "member_gen",
    "request_id",
})

_IDENTITY_ALIAS_KEYS = frozenset({"player_id", "actor", "target_id", "session_id", "lobby_id"})

_PUBLIC_ROLE_IDS = frozenset({
    "host",
    "guest",
    "server",
    "client",
    "system",
    "neighbor",
    "story_neighbor",
    "second_neighbor",
})
_SYNTHETIC_PLAYER_RE = re.compile(r"^(?:p|player[_-]?)[0-9]{1,2}$", re.IGNORECASE)
_STEAM_ID64_RE = re.compile(r"\b7656119[0-9]{10}\b")
_GUID_RE = re.compile(
    r"\b[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}\b"
)
_EMAIL_RE = re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")
_WIN_PATH_RE = re.compile(
    r"[A-Za-z]:[\\/](?:[^\r\n\"'<>|,;\\/:]+[\\/])+[^\s\"'<>|,;]+|[A-Za-z]:[\\/][^\s\"'<>|,;]+"
)
_UNC_PATH_RE = re.compile(
    r"\\\\(?:[^\r\n\"'<>|,;\\/:]+[\\/])+[^\s\"'<>|,;]+|\\\\[^\s\"'<>|,;]+"
)
_POSIX_PATH_RE = re.compile(
    r"/(?:home|Users|var|tmp|mnt|Volumes|opt|etc)(?:/[^\r\n\"'<>|,;/:]+)+/[^\s\"'<>|,;]+"
    r"|/(?:home|Users|var|tmp|mnt|Volumes|opt|etc)/[^\s\"'<>|,;]+"
)
_IPV4_RE = re.compile(r"\b(?:[0-9]{1,3}\.){3}[0-9]{1,3}(?::[0-9]{1,5})?\b")
_IPV6_RE = re.compile(r"\b(?:[0-9a-fA-F]{0,4}:){2,7}[0-9a-fA-F]{0,4}\b")
_SECRET_KV_RE = re.compile(
    r"(?i)([A-Za-z0-9_]*?(?:password|passwd|secret|token|auth|bearer|api[_-]?key|login[_-]?id|machine[_-]?id|openssl_ia32cap)[A-Za-z0-9_]*)"
    r"(\s*[:=]\s*)([^\s,;\"']+)"
)
_BEARER_RE = re.compile(r"(?i)\bBearer\s+[A-Za-z0-9._~+/=-]+")
_CRASH_DIR_RE = re.compile(r"(?i)\bUE4CC-[A-Za-z0-9_-]+\b")

_DIVERGENCE_META = {
    "item_visibility_mismatch": (
        "warning",
        "Item visibility or ownership mismatch (e.g., Red Key visible to one client only).",
        "Compare server item state (owner_player_id, owner_gen, state, visible) with each client's "
        "snapshot rev/hash and force a full-snapshot resync on mismatch.",
    ),
    "state_hash_or_rev_mismatch": (
        "warning",
        "State hash mismatch, revision gap, or out-of-order stale snapshot observed.",
        "Confirm clients apply only strictly increasing state_rev values and trigger full-snapshot "
        "resync whenever state_hash diverges from the host.",
    ),
    "cutscene_barrier_issue": (
        "warning",
        "Cutscene or transition barrier timed out, clipped early, queued late join, or left input/camera locked.",
        "Check per-player barrier ACKs, host-owned transition_id/epoch gating, timeout fallback, "
        "and input/camera/audio restoration after the sequence finishes.",
    ),
    "water_effect_leak": (
        "warning",
        "Underwater wobble/effect leaked across players or persisted after exit/respawn/transition.",
        "Verify in_water/water_wobble updates are strictly scoped to the affected player_id and "
        "cleared on exit, catch, Force Death, respawn, act travel, and disconnect.",
    ),
    "supermarket_cart_mismatch": (
        "warning",
        "Fear Supermarket cart contents or checkout outcome diverged between host and client.",
        "Compare canonical cart slots and required set before/after checkout, capture/reset, "
        "and reconnect with a partial cart.",
    ),
    "force_death_failure": (
        "warning",
        "Force Death recovery request failed, timed out, repeated, or remained deferred.",
        "Confirm Force Death uses monotonic request_id per (player_id, member_gen), clears held items "
        "and local locks for the requester only, and handles unavailable Neighbor AI gracefully.",
    ),
    "late_join_or_reconnect_issue": (
        "warning",
        "Late-join, Act 2 entry, reconnect, lease expiry, or build compatibility issue occurred.",
        "Verify matching build/protocol versions and confirm late joiners receive full authoritative "
        "objectives, doors, items, and safe spawn state (or queued entry during cutscenes).",
    ),
    "connection_or_firewall_issue": (
        "critical",
        "Connection timeout, refusal, host disconnect, or firewall-blocked traffic occurred.",
        "Test lobby connectivity separately from startup crashes, verify Steam is running, and review "
        "per-app Windows Defender Firewall settings as an explicit user choice.",
    ),
    "second_neighbor_issue": (
        "warning",
        "Second Neighbor remained active during a story-only boundary or triggered a double catch.",
        "Suspend the extra Neighbor during scripted cutscenes/puzzles/minigames and deduplicate "
        "simultaneous dual-Neighbor catches into one personal respawn.",
    ),
}


def scrub_text(value: str, *, max_length: int = MAX_STRING_LENGTH) -> tuple[str, list[str]]:
    """Scrub paths, IPs, SteamIDs, GUIDs, emails, crash IDs, and secret tokens from text."""
    redactions: list[str] = []

    def apply(pattern: re.Pattern[str], replacement: str, label: str, text: str) -> str:
        updated, count = pattern.subn(replacement, text)
        if count:
            redactions.append(label)
        return updated

    text = value
    text = apply(_WIN_PATH_RE, "<path>", "path", text)
    text = apply(_UNC_PATH_RE, "<path>", "path", text)
    text = apply(_POSIX_PATH_RE, "<path>", "path", text)
    text = apply(_BEARER_RE, "Bearer <redacted>", "secret", text)
    text = apply(_SECRET_KV_RE, r"\1\2<redacted>", "secret", text)
    text = apply(_STEAM_ID64_RE, "<steam-id>", "steam_id", text)
    text = apply(_GUID_RE, "<guid>", "guid", text)
    text = apply(_EMAIL_RE, "<email>", "email", text)
    text = apply(_CRASH_DIR_RE, "<crash-id>", "crash_id", text)
    text = apply(_IPV4_RE, "<ip>", "ip", text)
    text = apply(_IPV6_RE, "<ip>", "ip", text)
    if len(text) > max_length:
        text = text[:max_length] + "..."
        redactions.append("truncated")
    return text, redactions


def _is_strict_int(value) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _alias_identity(value: str, key: str, alias_map: dict[str, str], redaction_counts: Counter[str]) -> str:
    # Only explicit known public role tokens and synthetic p1/player_1 labels bypass aliasing.
    folded = value.casefold()
    if key in ("player_id", "actor", "target_id") and (
        folded in _PUBLIC_ROLE_IDS or _SYNTHETIC_PLAYER_RE.fullmatch(value)
    ):
        return value
    scrubbed, reasons = scrub_text(value)
    if reasons:
        redaction_counts.update(reasons)
    digest = hashlib.sha256(f"{key}:{value}".encode("utf-8", errors="replace")).hexdigest()[:8]
    prefix = "id"
    if key in ("player_id", "actor", "target_id"):
        prefix = "player"
    elif key == "session_id":
        prefix = "session"
    elif key == "lobby_id":
        prefix = "lobby"
    cache_key = f"{prefix}:{digest}"
    if cache_key not in alias_map:
        alias_map[cache_key] = f"{prefix}-{len([k for k in alias_map if k.startswith(prefix + ':')]) + 1}"
    redaction_counts["identity_aliased"] += 1
    return alias_map[cache_key]


def _is_sensitive_key(key: str) -> bool:
    folded = key.casefold()
    return any(part in folded for part in _SENSITIVE_KEY_PARTS)


def scrub_event(
    event: Mapping,
    *,
    default_source: str = "combined",
    alias_map: dict[str, str] | None = None,
    redaction_counts: Counter[str] | None = None,
) -> dict:
    """Keep only allowlisted, privacy-scrubbed trace event fields."""
    aliases = {} if alias_map is None else alias_map
    counts = Counter() if redaction_counts is None else redaction_counts
    cleaned: dict = {}

    for raw_key, raw_value in event.items():
        if not isinstance(raw_key, str):
            continue
        key = raw_key.strip()
        if _is_sensitive_key(key):
            counts["sensitive_field_dropped"] += 1
            continue
        if key not in _ALLOWED_EVENT_KEYS:
            counts["unknown_field_dropped"] += 1
            continue
        if raw_value is None or isinstance(raw_value, bool):
            cleaned[key] = raw_value
        elif isinstance(raw_value, int):
            cleaned[key] = raw_value
        elif isinstance(raw_value, float):
            if math.isfinite(raw_value):
                cleaned[key] = raw_value
            else:
                counts["non_finite_number_dropped"] += 1
        elif isinstance(raw_value, str):
            if key in _IDENTITY_ALIAS_KEYS:
                cleaned[key] = _alias_identity(raw_value, key, aliases, counts)
            else:
                text, reasons = scrub_text(raw_value)
                cleaned[key] = text
                counts.update(reasons)
        else:
            counts["complex_field_dropped"] += 1

    if "source" not in cleaned:
        source_text, reasons = scrub_text(default_source, max_length=40)
        cleaned["source"] = source_text
        counts.update(reasons)
    return cleaned


def _extract_event_list(parsed) -> list[Mapping] | None:
    if isinstance(parsed, list):
        return [item for item in parsed if isinstance(item, Mapping)]
    if isinstance(parsed, Mapping):
        for key in ("events", "traces", "trace", "items"):
            candidate = parsed.get(key)
            if isinstance(candidate, list):
                return [item for item in candidate if isinstance(item, Mapping)]
        return [parsed]
    return None


def parse_trace_text(text: str) -> tuple[list[dict], dict]:
    """Read JSON, JSONL, or trace records embedded in a UE4SS log."""
    stripped = text.strip()
    if not stripped:
        return [], {"malformed_lines": 0, "total_seen": 0, "truncated": False}

    raw_events: list[Mapping] = []
    malformed = 0

    try:
        parsed = json.loads(stripped)
        extracted = _extract_event_list(parsed)
        if extracted is not None:
            raw_events = extracted
        else:
            malformed = 1
    except (ValueError, RecursionError):
        lines = stripped.splitlines()
        # UE4SS may prepend timestamps or a logger name to probe output.
        # In a mixed log, skip unrelated engine messages and parse tagged records.
        retail_records = []
        for line in lines:
            prefix, marker, payload = line.partition(RETAIL_TRACE_MARKER)
            if marker and not prefix.lstrip().startswith("{"):
                retail_records.append(payload)
        for line in retail_records or lines:
            item_text = line.strip()
            if retail_records and not item_text:
                malformed += 1
                continue
            if not item_text:
                continue
            try:
                parsed_line = json.loads(item_text)
            except (ValueError, RecursionError):
                malformed += 1
                continue
            if isinstance(parsed_line, Mapping):
                raw_events.append(parsed_line)
            else:
                malformed += 1

    total_seen = len(raw_events)
    truncated = total_seen > MAX_EVENTS
    if truncated:
        raw_events = raw_events[-MAX_EVENTS:]
    return [dict(item) for item in raw_events], {
        "malformed_lines": malformed,
        "total_seen": total_seen,
        "truncated": truncated,
    }


def load_trace_events(source: Path | str | Iterable[Mapping]) -> tuple[list[dict], dict]:
    """Load raw trace event dicts from a JSON/JSONL file path or in-memory iterable."""
    if isinstance(source, (Path, str)):
        path = Path(source)
        try:
            with path.open("rb") as stream:
                data = stream.read(TRACE_BYTE_LIMIT + 1)
        except OSError as exc:
            log_event(
                "ERROR",
                "diagnostics",
                f"Failed to read trace file: {type(exc).__name__}",
                traceback=traceback.format_exc(),
            )
            return [], {"malformed_lines": 0, "total_seen": 0, "truncated": False, "unreadable": True}
        if len(data) > TRACE_BYTE_LIMIT:
            log_event(
                "WARN",
                "diagnostics",
                f"Trace file exceeded byte limit ({TRACE_BYTE_LIMIT} bytes)",
                byte_limit=TRACE_BYTE_LIMIT,
            )
            return [], {"malformed_lines": 0, "total_seen": 0, "truncated": True, "unreadable": True}
        text = data.decode("utf-8-sig", errors="replace")
        return parse_trace_text(text)

    collected = [dict(item) for item in source if isinstance(item, Mapping)]
    total_seen = len(collected)
    truncated = total_seen > MAX_EVENTS
    if truncated:
        collected = collected[-MAX_EVENTS:]
    return collected, {"malformed_lines": 0, "total_seen": total_seen, "truncated": truncated}


def _event_blob(event: Mapping) -> str:
    parts = [
        str(event.get(field, ""))
        for field in (
            "event_type",
            "type",
            "category",
            "kind",
            "outcome",
            "reason",
            "error_code",
            "code",
            "status",
            "state",
            "boundary_state",
        )
        if event.get(field) is not None
    ]
    return " ".join(parts).casefold()


def _classify_event_divergences(event: Mapping) -> list[str]:
    found: list[str] = []
    blob = _event_blob(event)

    # Item visibility / ownership mismatches (e.g., Act 1 Red Key).
    expected_vis = event.get("expected_visibility")
    actual_vis = event.get("actual_visibility")
    if (
        (expected_vis is not None and actual_vis is not None and expected_vis != actual_vis)
        or "visibility_mismatch" in blob
        or "item_visibility" in blob
        or "conflict_item_taken" in blob
        or "item_desync" in blob
        or (
            event.get("event_type") != "red_key_audit"
            and ("red_key" in blob or bool(event.get("item_id")))
            and any(t in blob for t in ("mismatch", "missing", "hidden", "conflict", "desync", "lost"))
        )
    ):
        found.append("item_visibility_mismatch")

    # State hash or revision mismatches / gaps.
    expected_hash = event.get("expected_hash")
    actual_hash = event.get("actual_hash")
    client_rev = event.get("client_rev")
    server_rev = event.get("server_rev")
    if (
        (expected_hash is not None and actual_hash is not None and expected_hash != actual_hash)
        or (
            _is_strict_int(client_rev)
            and _is_strict_int(server_rev)
            and abs(server_rev - client_rev) > 1
        )
        or "hash_mismatch" in blob
        or "state_hash" in blob and ("mismatch" in blob or "resync" in blob or "diverg" in blob)
        or "rev_gap" in blob
        or "stale_snapshot" in blob
    ):
        found.append("state_hash_or_rev_mismatch")

    # Cutscene / transition barrier issues.
    if (
        event.get("late_join_queued") is True
        or (
            ("cutscene" in blob or "transition" in blob or "barrier" in blob)
            and any(
                term in blob
                for term in (
                    "timeout",
                    "timed_out",
                    "stuck",
                    "cutoff",
                    "cut_off",
                    "premature",
                    "invalid_epoch",
                    "stale_epoch",
                    "duplicate_ack",
                    "input_locked",
                    "lock_stuck",
                    "queued",
                    "mismatch",
                    "error",
                )
            )
        )
        or (event.get("input_locked") is True and ("complete" in blob or "ended" in blob or "restored" in blob))
    ):
        found.append("cutscene_barrier_issue")

    # Underwater wobble/effect leaks.
    if (
        "water_leak" in blob
        or ("water" in blob and any(term in blob for term in ("leak", "global", "stuck", "persist", "mismatch", "not_cleared")))
        or (event.get("water_wobble") is True and event.get("in_water") is False)
    ):
        found.append("water_effect_leak")

    # Fear Supermarket cart mismatches.
    cart_count = event.get("cart_count")
    expected_cart = event.get("expected_cart_count")
    if (
        (
            _is_strict_int(cart_count)
            and _is_strict_int(expected_cart)
            and cart_count != expected_cart
        )
        or (
            ("cart" in blob or "market" in blob or "checkout" in blob)
            and any(term in blob for term in ("mismatch", "diverg", "desync", "wrong", "partial", "fail"))
        )
    ):
        found.append("supermarket_cart_mismatch")

    # Force Death failures / stuck deferrals.
    if (
        ("force_death" in blob or "recovery" in blob)
        and any(
            term in blob
            for term in (
                "fail",
                "error",
                "timeout",
                "timed_out",
                "reject",
                "defer",
                "stuck",
                "unavailable",
                "missing_neighbor",
                "duplicate",
            )
        )
    ):
        found.append("force_death_failure")

    # Late-join / reconnect / build incompatibility issues.
    if any(
        term in blob
        for term in (
            "late_join_fail",
            "late_join_error",
            "late_join_blocked",
            "reconnect_fail",
            "membership_expired",
            "lease_expired",
            "build_mismatch",
            "incompatible_build",
            "protocol_mismatch",
            "missing_prerequisite",
        )
    ):
        found.append("late_join_or_reconnect_issue")

    # Connection / firewall / transport issues.
    if any(
        term in blob
        for term in (
            "firewall",
            "connection_timeout",
            "connection_refused",
            "connection_reset",
            "connection_lost",
            "host_disconnect",
            "host_closed",
            "network_error",
            "packet_loss",
            "unreachable",
            "wsae",
        )
    ):
        found.append("connection_or_firewall_issue")

    # Second Neighbor story-boundary or double-catch issues.
    if (
        (event.get("story_neighbor_only") is True and _is_strict_int(event.get("neighbor_count")) and event["neighbor_count"] > 1)
        or (
            ("second_neighbor" in blob or "dual_neighbor" in blob or "neighbor" in blob)
            and any(term in blob for term in ("double_catch", "not_suspended", "story_violation", "duplicate_catch"))
        )
    ):
        found.append("second_neighbor_issue")

    return found


def _event_ref(event: Mapping) -> dict:
    ref: dict = {}
    for key in ("event_id", "seq", "state_rev", "epoch", "act", "boundary_id", "transition_id", "source", "outcome"):
        if key in event and event[key] is not None:
            ref[key] = event[key]
    return ref


def analyze_divergences(events: Iterable[Mapping]) -> dict:
    """Summarize client-server divergences across scrubbed trace events."""
    event_list = list(events)
    grouped: dict[str, dict] = {}
    acts: set[str] = set()
    boundaries: set[str] = set()
    sources: set[str] = set()
    sessions: set[str] = set()

    for event in event_list:
        if isinstance(event.get("act"), str) or _is_strict_int(event.get("act")):
            acts.add(str(event["act"]))
        if isinstance(event.get("boundary_id"), str) and event["boundary_id"]:
            boundaries.add(event["boundary_id"])
        if isinstance(event.get("source"), str) and event["source"]:
            sources.add(event["source"])
        if isinstance(event.get("session_id"), str) and event["session_id"]:
            sessions.add(event["session_id"])

        for kind in _classify_event_divergences(event):
            entry = grouped.setdefault(
                kind,
                {
                    "count": 0,
                    "severity": _DIVERGENCE_META[kind][0],
                    "acts": set(),
                    "boundaries": set(),
                    "event_refs": [],
                },
            )
            entry["count"] += 1
            if isinstance(event.get("act"), str) or _is_strict_int(event.get("act")):
                entry["acts"].add(str(event["act"]))
            if isinstance(event.get("boundary_id"), str) and event["boundary_id"]:
                entry["boundaries"].add(event["boundary_id"])
            if len(entry["event_refs"]) < MAX_SAMPLE_REFS:
                entry["event_refs"].append(_event_ref(event))

    findings: dict[str, dict] = {}
    highest = "none"
    rank = {"none": 0, "info": 1, "warning": 2, "critical": 3}
    for kind, entry in grouped.items():
        if rank[entry["severity"]] > rank[highest]:
            highest = entry["severity"]
        findings[kind] = {
            "count": entry["count"],
            "severity": entry["severity"],
            "acts": sorted(entry["acts"]),
            "boundaries": sorted(entry["boundaries"]),
            "event_refs": entry["event_refs"],
        }

    return {
        "total_events": len(event_list),
        "observed_acts": sorted(acts),
        "observed_boundaries": sorted(boundaries),
        "observed_sources": sorted(sources),
        "session_ids": sorted(sessions),
        "has_divergences": bool(findings),
        "severity": highest,
        "findings": findings,
    }


def _build_remediation_hints(
    safe_stability: dict,
    divergences: dict,
    launch_status: dict | None,
) -> list[dict]:
    hints: list[dict] = []

    categories = safe_stability["crash_reports"]["categories"]
    for kind, count in categories.items():
        if count and kind in stability.REMEDIATION_HINTS:
            priority = "high" if kind in (
                "startup_openssl_cpu_cap",
                "render_thread_timeout",
                "graphics_device_error",
                "network_connection_error",
                "mod_asset_mismatch",
            ) else "medium"
            hints.append({
                "code": f"crash_{kind}",
                "priority": priority,
                "scope": "stability",
                "summary": f"{count} crash report(s) classified as {kind}.",
                "action": stability.REMEDIATION_HINTS[kind],
            })

    network = safe_stability["network_readiness"]
    if network["queried"]:
        if network["loopback_ready"] is False:
            hints.append({
                "code": "network_loopback_failed",
                "priority": "high",
                "scope": "network",
                "summary": "Local loopback socket bind check failed.",
                "action": "Check local Winsock/antivirus/security software before testing host/join.",
            })
        if network["steam_running"] is False:
            hints.append({
                "code": "steam_not_running",
                "priority": "medium",
                "scope": "network",
                "summary": "Steam client process was not detected running.",
                "action": "Launch Steam before testing retail lobbies, invitations, or P2P connections.",
            })
        if network["app_firewall_status"] in ("blocked", "mixed", "no_explicit_rule"):
            hints.append({
                "code": f"firewall_{network['app_firewall_status']}",
                "priority": "high" if network["app_firewall_status"] == "blocked" else "medium",
                "scope": "network",
                "summary": f"Per-app firewall status reported '{network['app_firewall_status']}'.",
                "action": stability.PER_APP_FIREWALL_GUIDANCE,
            })

    if launch_status:
        kind = launch_status.get("kind")
        if kind == "legacy_wrapper":
            hints.append({
                "code": "launch_options_upgrade",
                "priority": "medium",
                "scope": "setup",
                "summary": "Legacy Steam startup wrapper detected.",
                "action": "Upgrade to the canonical /d /v:off /s /c wrapper using patch_install.py or Stability tools.",
            })
        elif kind == "missing_colon_openssl":
            hints.append({
                "code": "launch_options_missing_colon",
                "priority": "high",
                "scope": "setup",
                "summary": "OPENSSL_ia32cap value is missing the leading colon.",
                "action": "Use ':~0x20000000' including the leading colon.",
            })
        elif kind in ("duplicate_wrapper", "malformed_wrapper", "conflicting_openssl", "unsafe_user_args"):
            hints.append({
                "code": f"launch_options_{kind}",
                "priority": "high",
                "scope": "setup",
                "summary": f"Steam launch options conflict detected ({kind}).",
                "action": "Inspect and clean up Launch Options manually in Steam before applying the patch.",
            })

    for kind, details in divergences["findings"].items():
        severity, summary, action = _DIVERGENCE_META[kind]
        hints.append({
            "code": f"trace_{kind}",
            "priority": "high" if severity == "critical" else "medium",
            "scope": "multiplayer_sync",
            "summary": f"{details['count']} event(s): {summary}",
            "action": action,
        })

    if not hints:
        hints.append({
            "code": "no_issues_detected",
            "priority": "info",
            "scope": "general",
            "summary": "No crash categories or trace divergences detected in the supplied inputs.",
            "action": "Keep standalone prototype tests and retail Steam playtests separated when recording results.",
        })

    return hints


def build_diagnostic_bundle(
    stability_report: Mapping | None = None,
    *,
    trace_events: Path | str | Iterable[Mapping] | None = None,
    client_trace_events: Path | str | Iterable[Mapping] | None = None,
    server_trace_events: Path | str | Iterable[Mapping] | None = None,
    launch_options_status: str | Mapping | None = None,
    notes: str | None = None,
    check_network: bool = False,
) -> dict:
    """Build a privacy-scrubbed diagnostic bundle for standalone or retail playtests."""
    if stability_report is None:
        stability_report = stability.collect(check_network=check_network)
    safe_stability = stability.sanitize_report(stability_report)

    alias_map: dict[str, str] = {}
    redaction_counts: Counter[str] = Counter()
    combined_events: list[dict] = []
    malformed_lines = 0
    truncated = False
    unreadable_sources = 0

    for source_label, raw_source in (
        ("server", server_trace_events),
        ("client", client_trace_events),
        ("combined", trace_events),
    ):
        if raw_source is None:
            continue
        loaded, meta = load_trace_events(raw_source)
        malformed_lines += int(meta.get("malformed_lines", 0))
        truncated = truncated or bool(meta.get("truncated", False))
        if meta.get("unreadable"):
            unreadable_sources += 1
        for event in loaded:
            combined_events.append(
                scrub_event(
                    event,
                    default_source=source_label,
                    alias_map=alias_map,
                    redaction_counts=redaction_counts,
                )
            )

    if len(combined_events) > MAX_EVENTS:
        combined_events = combined_events[-MAX_EVENTS:]
        truncated = True

    divergences = analyze_divergences(combined_events)
    divergences["malformed_lines"] = malformed_lines
    divergences["truncated"] = truncated
    divergences["unreadable_sources"] = unreadable_sources

    launch_summary = None
    if launch_options_status is not None:
        launch_summary = summarize_options_status(launch_options_status)
        if isinstance(launch_options_status, str) and launch_options_status:
            redaction_counts["launch_options_raw_omitted"] += 1

    safe_notes = None
    if isinstance(notes, str) and notes.strip():
        scrubbed_notes, reasons = scrub_text(notes.strip(), max_length=500)
        redaction_counts.update(reasons)
        safe_notes = scrubbed_notes

    hints = _build_remediation_hints(safe_stability, divergences, launch_summary)

    return {
        "schema_version": SCHEMA_VERSION,
        "generated_at_utc": datetime.now(timezone.utc).isoformat(),
        "stability": safe_stability,
        "launch_options": launch_summary,
        "trace_summary": divergences,
        "trace_events": combined_events,
        "remediation_hints": hints,
        "notes": safe_notes,
        "privacy": {
            "redacted": True,
            "redaction_counts": dict(sorted(redaction_counts.items())),
            "omitted_fields": [
                "absolute_paths",
                "crash_directory_ids",
                "raw_crash_xml_or_dumps",
                "custom_env_values",
                "passwords_and_tokens",
                "ip_addresses",
                "steam_ids_and_guids",
            ],
        },
    }


def format_diagnostic_bundle(bundle: Mapping) -> str:
    """Format a privacy-scrubbed diagnostic bundle as readable plain text."""
    lines = [
        f"Kaffeins Patches diagnostic bundle (schema {bundle.get('schema_version', SCHEMA_VERSION)})",
        f"Generated: {bundle.get('generated_at_utc', 'unknown')}",
        "",
        stability.format_report(bundle.get("stability", {})),
    ]

    launch = bundle.get("launch_options")
    if isinstance(launch, Mapping):
        lines.extend([
            "",
            f"Launch options status: {launch.get('state', 'unknown')} ({launch.get('kind', 'unknown')})",
        ])
        for warning in launch.get("warnings", ()):
            lines.append(f"  Warning: {warning}")

    summary = bundle.get("trace_summary")
    if isinstance(summary, Mapping):
        lines.extend([
            "",
            f"Trace events: {summary.get('total_events', 0)} "
            f"(malformed lines: {summary.get('malformed_lines', 0)}, "
            f"truncated: {'yes' if summary.get('truncated') else 'no'}, "
            f"severity: {summary.get('severity', 'none')})",
        ])
        if summary.get("observed_boundaries"):
            lines.append("  Boundaries: " + ", ".join(summary["observed_boundaries"]))
        findings = summary.get("findings", {})
        if isinstance(findings, Mapping) and findings:
            for kind, info in findings.items():
                bounds = ", ".join(info.get("boundaries", ())) or "unspecified"
                lines.append(f"  {kind}: {info.get('count', 0)} event(s) [boundaries: {bounds}]")

    hints = bundle.get("remediation_hints", ())
    if hints:
        lines.extend(["", "Remediation hints:"])
        for hint in hints:
            lines.append(f"  [{hint.get('priority', 'info')}] {hint.get('summary', '')} {hint.get('action', '')}")

    if bundle.get("notes"):
        lines.extend(["", f"Notes: {bundle['notes']}"])
    return "\n".join(lines)


def _sanitize_bundle(bundle: Mapping) -> dict:
    """Re-sanitize a caller-supplied bundle dict before export to guarantee privacy redaction."""
    safe_stability = stability.sanitize_report(
        bundle.get("stability") if isinstance(bundle.get("stability"), Mapping) else {}
    )
    raw_launch = bundle.get("launch_options")
    launch_summary = (
        summarize_options_status(raw_launch)
        if isinstance(raw_launch, (str, Mapping))
        else None
    )
    alias_map: dict[str, str] = {}
    redaction_counts: Counter[str] = Counter()
    raw_events = bundle.get("trace_events")
    cleaned_events: list[dict] = []
    if isinstance(raw_events, list):
        for event in raw_events[-MAX_EVENTS:]:
            if isinstance(event, Mapping):
                cleaned_events.append(
                    scrub_event(event, alias_map=alias_map, redaction_counts=redaction_counts)
                )
    raw_summary = bundle.get("trace_summary") if isinstance(bundle.get("trace_summary"), Mapping) else {}
    divergences = analyze_divergences(cleaned_events)
    divergences["malformed_lines"] = (
        raw_summary["malformed_lines"]
        if _is_strict_int(raw_summary.get("malformed_lines")) and raw_summary["malformed_lines"] >= 0
        else 0
    )
    divergences["truncated"] = bool(raw_summary.get("truncated", False)) or (
        isinstance(raw_events, list) and len(raw_events) > MAX_EVENTS
    )
    divergences["unreadable_sources"] = (
        raw_summary["unreadable_sources"]
        if _is_strict_int(raw_summary.get("unreadable_sources")) and raw_summary["unreadable_sources"] >= 0
        else 0
    )
    safe_notes = None
    if isinstance(bundle.get("notes"), str) and bundle["notes"].strip():
        safe_notes, reasons = scrub_text(bundle["notes"].strip(), max_length=500)
        redaction_counts.update(reasons)
    raw_privacy = bundle.get("privacy") if isinstance(bundle.get("privacy"), Mapping) else {}
    prior_counts = raw_privacy.get("redaction_counts")
    if isinstance(prior_counts, Mapping):
        for k, v in prior_counts.items():
            if isinstance(k, str) and _is_strict_int(v) and v >= 0:
                redaction_counts[k] = max(redaction_counts[k], v)
    generated = bundle.get("generated_at_utc")
    generated_utc = (
        generated
        if isinstance(generated, str) and re.fullmatch(r"[0-9T:.+-]+Z?", generated)
        else datetime.now(timezone.utc).isoformat()
    )
    return {
        "schema_version": SCHEMA_VERSION,
        "generated_at_utc": generated_utc,
        "stability": safe_stability,
        "launch_options": launch_summary,
        "trace_summary": divergences,
        "trace_events": cleaned_events,
        "remediation_hints": _build_remediation_hints(safe_stability, divergences, launch_summary),
        "notes": safe_notes,
        "privacy": {
            "redacted": True,
            "redaction_counts": dict(sorted(redaction_counts.items())),
            "omitted_fields": [
                "absolute_paths",
                "crash_directory_ids",
                "raw_crash_xml_or_dumps",
                "custom_env_values",
                "passwords_and_tokens",
                "ip_addresses",
                "steam_ids_and_guids",
            ],
        },
    }


def export_diagnostic_bundle(
    output_path: Path | str,
    bundle: Mapping | None = None,
    **kwargs,
) -> Path:
    """Atomically write a privacy-scrubbed diagnostic bundle as UTF-8 JSON."""
    payload = build_diagnostic_bundle(**kwargs) if bundle is None else _sanitize_bundle(bundle)
    destination = Path(output_path)
    destination.parent.mkdir(parents=True, exist_ok=True)
    encoded = json.dumps(payload, indent=2, allow_nan=False) + "\n"
    fd, tmp_name = tempfile.mkstemp(prefix=".diag-", suffix=".tmp", dir=destination.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(encoded)
        os.replace(tmp_name, destination)
    except Exception as exc:
        log_event(
            "ERROR",
            "diagnostics",
            f"Failed to export diagnostic bundle: {type(exc).__name__}",
            traceback=traceback.format_exc(),
        )
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise
    return destination


def main() -> None:
    install_exception_hooks(component="diagnostics")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--game", type=Path, help="Steam game's installation directory")
    parser.add_argument("--saved", type=Path, help="override the HelloNeighbor/Saved directory")
    parser.add_argument("--trace", type=Path, help="combined JSON, JSONL, or tagged UE4SS log")
    parser.add_argument("--client-trace", type=Path, help="client JSON, JSONL, or tagged UE4SS log")
    parser.add_argument("--server-trace", type=Path, help="server JSON, JSONL, or tagged UE4SS log")
    parser.add_argument("--check-network", action="store_true", help="include read-only network/firewall checks")
    parser.add_argument("--notes", type=str, help="optional short scrubbed playtest note")
    parser.add_argument("--out", type=Path, help="write the JSON bundle atomically to this file")
    parser.add_argument("--text", action="store_true", help="print readable text summary instead of JSON")
    args = parser.parse_args()

    report = stability.collect(args.game, saved=args.saved, check_network=args.check_network)
    bundle = build_diagnostic_bundle(
        report,
        trace_events=args.trace,
        client_trace_events=args.client_trace,
        server_trace_events=args.server_trace,
        notes=args.notes,
    )
    if args.out is not None:
        saved_path = export_diagnostic_bundle(args.out, bundle)
        print(f"Wrote privacy-scrubbed diagnostic bundle to {saved_path}")
    elif args.text:
        print(format_diagnostic_bundle(bundle))
    else:
        print(json.dumps(bundle, indent=2))


if __name__ == "__main__":
    main()
