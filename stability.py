"""Read-only stability diagnostics for the original Windows Steam Hello Neighbor."""

import argparse
from collections import Counter
from collections.abc import Callable, Mapping
from datetime import datetime, timezone
import json
import math
import os
from pathlib import Path
import re
import socket
import subprocess
import xml.etree.ElementTree as ET


STEAM_APP_ID = 521890
OPENSSL_CAPABILITY_VARIABLE = "OPENSSL_ia32cap"
OPENSSL_STARTUP_WORKAROUND = ":~0x20000000"
GAME_DIRECTORY = "Hello Neighbor"
GAME_EXECUTABLE = Path("HelloNeighbor/Binaries/Win64/HelloNeighbor-Win64-Shipping.exe")
MOD_PAK = Path("HelloNeighbor/Content/Paks/z_HelloNeighborMultiplayer_p.pak")
LOCAL_DXGI = GAME_EXECUTABLE.with_name("dxgi.dll")
READ_LIMIT = 1024 * 1024
SUBPROCESS_TIMEOUT_SECONDS = 5

PER_APP_FIREWALL_GUIDANCE = (
    "Any firewall exception must be an explicit, per-app user choice for "
    "HelloNeighbor-Win64-Shipping.exe in Windows Defender Firewall. "
    "These diagnostics never modify firewall rules or disable protection."
)

_REPORT_LABELS = {
    "startup_openssl_cpu_cap": "startup OpenSSL/CPU-cap compatibility crash",
    "render_thread_timeout": "render-thread timeout",
    "graphics_device_error": "graphics-device error",
    "network_connection_error": "network/Steam/firewall connection failure",
    "mod_asset_mismatch": "mod/PAK/Blueprint load mismatch",
    "out_of_memory": "out-of-memory error",
    "access_violation": "access violation",
    "null_pointer": "null-pointer error",
    "assertion": "assertion failure",
    "unclassified": "unclassified",
    "unreadable": "unreadable or invalid",
}

REMEDIATION_HINTS = {
    "startup_openssl_cpu_cap": (
        "Try the opt-in OPENSSL_ia32cap=:~0x20000000 per-game launch option "
        "(keep the leading colon) via Steam startup patch setup, then test a clean Steam launch."
    ),
    "render_thread_timeout": (
        "The underlying cause of the render-thread timeout is unknown. "
        "Record the map and trigger, compare clean vs modded launches at identical graphics settings, "
        "and run Steam file integrity checks before attributing the stall to multiplayer."
    ),
    "graphics_device_error": (
        "Update GPU drivers, close overlays, test windowed or lower settings on a clean Steam launch, "
        "and verify no local dxgi.dll proxy interferes with Direct3D."
    ),
    "network_connection_error": (
        "Confirm Steam is running and online, test host/join reachability separately from startup, "
        "and review per-app Windows Defender Firewall settings for HelloNeighbor-Win64-Shipping.exe."
    ),
    "mod_asset_mismatch": (
        "Verify all players use matching game build and mod PAK versions, test a clean launch without "
        "mod PAKs, and check Steam integrity if base assets fail to load."
    ),
    "out_of_memory": (
        "Close memory-heavy background apps, confirm adequate Windows pagefile space, "
        "and check whether the crash reproduces on a clean launch."
    ),
    "access_violation": (
        "Compare clean vs modded launches to isolate whether a mod hook, local dxgi.dll, "
        "or base-game defect triggers the fault."
    ),
    "null_pointer": (
        "Capture the active act, boundary, and whether a player disconnected or entered a transition "
        "when the null reference occurred."
    ),
    "assertion": (
        "Reproduce with steps logged (act, boundary, solo vs co-op) to determine if a clean build "
        "hits the same Unreal assertion."
    ),
    "unclassified": (
        "Inspect the crash timestamp alongside your session trace to correlate act, boundary, "
        "and network state; avoid sharing raw crash XML dumps."
    ),
    "unreadable": (
        "One or more crash XML files were malformed, oversized, or contained disallowed DTD/entity markup "
        "and were skipped safely."
    ),
}

_ALLOWED_INHERITED_STATUSES = frozenset({"unset", "matches_workaround", "different"})
_RENDER_TIMEOUT_SECONDS_RE = re.compile(
    r"timed\s+out\s+waiting\s+for\s+render(?:ing)?\s*thread\s+after\s+([0-9]+(?:\.[0-9]+)?)\s*s",
    re.IGNORECASE,
)
_IS_TRUE_VALUES = frozenset({"true", "1"})
_ALLOWED_FIREWALL_STATES = frozenset({"enabled", "disabled", "unknown", "unavailable", "not_queried"})
_ALLOWED_APP_FIREWALL_STATUSES = frozenset({
    "allowed",
    "blocked",
    "mixed",
    "no_explicit_rule",
    "game_not_found",
    "unavailable",
    "not_queried",
})

_DTD_OR_ENTITY_RE = re.compile(rb"<!\s*(?:DOCTYPE|ENTITY)\b", re.IGNORECASE)

_OPENSSL_INDICATOR_RE = re.compile(
    r"\b(?:"
    r"openssl(?:_ia32cap)?"
    r"|lib(?:crypto|ssl|eay|ssleay)[0-9_x-]*"
    r"|sha(?:1|256|512)?_?(?:block|ni|ext|transform)[a-z0-9_]*"
    r"|openssl_sha"
    r")\b",
    re.IGNORECASE,
)

_ILLEGAL_INST_RE = re.compile(r"\b(?:exception_illegal_instruction|0xc000001d)\b", re.IGNORECASE)

_RENDER_TIMEOUT_RE = re.compile(
    r"gamethread\s+timed\s+out\s+waiting\s+for\s+renderthread"
    r"|timed\s+out\s+waiting\s+for\s+render(?:ing)?\s*thread"
    r"|render(?:ing)?\s*thread\s+(?:exception|hung|timed?\s*out)"
    r"|hung\s+thread.{0,40}render"
    r"|rhi\s*thread.{0,40}timed?\s*out",
    re.IGNORECASE,
)

_GRAPHICS_DEVICE_RE = re.compile(
    r"\bdxgi_error_device_(?:removed|reset|hung|internal_error)\b"
    r"|\bd3d\s*device\s+(?:being\s+)?(?:lost|removed|hung|reset)\b"
    r"|\bd3d1[12]\b.{0,50}\b(?:fail|error|lost|removed|hung|crash)\b"
    r"|\b(?:gpu|video\s+driver)\s+(?:crash(?:ed)?|hung|reset|lost)\b"
    r"|\bout\s+of\s+video\s+memory\b"
    r"|\b(?:nvlddmkm|amdkmdag|igdkmd\w*)\b"
    r"|\brhi\b.{0,40}\b(?:lost|removed|device\s+error)\b",
    re.IGNORECASE,
)

_NETWORK_ERROR_RE = re.compile(
    r"\bwinsock\b"
    r"|\bwsae[a-z]{3,}\b"
    r"|\bsocket\s*(?:error|exception|timeout|refused|reset|closed|failed|unreachable|blocked)\b"
    r"|\bsocketsubsystem\b.{0,50}\b(?:fail|error|missing|unavailable|init)\b"
    r"|\b(?:ipnetdriver|steamnetdriver)\b.{0,60}\b(?:fail|error|timeout|lost|disconnect|init)\b"
    r"|\bnetdriver\b.{0,50}\b(?:fail|error|timeout|lost|disconnect|init)\b"
    r"|\bfirewall\b"
    r"|\bconnection\s+(?:timed?\s*out|refused|reset|lost|failed|closed|aborted)\b"
    r"|\bsteam(?:api|works|networking|sockets)\b.{0,60}\b(?:fail|error|timeout|init|unavailable|not\s+running|disconnected)\b"
    r"|\bnetwork\s+(?:failure|error|unreachable|timeout)\b"
    r"|\bhost\s+unreachable\b"
    r"|\bjoin(?:ing)?\s+(?:session|lobby|game)\s+fail"
    r"|\bcurl\s+error\b",
    re.IGNORECASE,
)

_MOD_ASSET_RE = re.compile(
    r"\b(?:failed\s+to\s+load|could\s+not\s+load|missing|corrupt(?:ed)?|invalid|incompatible|mismatch)\b"
    r".{0,60}\b(?:\.pak|\.uasset|\.uexp|\.umap|blueprint|mod|pakchunk\w*|hn1mp|z_helloneighbormultiplayer\w*)\b"
    r"|\b(?:\.pak|pak\s+file|pakchunk\w*|hn1mp|z_helloneighbormultiplayer\w*|helloneighbormultiplayer|hellomultiplayer)\b"
    r".{0,60}\b(?:fail|error|corrupt|mismatch|incompatible|invalid|missing|mount|version|magic|signature|decrypt)\b"
    r"|\b(?:blueprint|class|package|asset)\b.{0,50}\b(?:version\s+mismatch|serialization\s+error|"
    r"unexpected\s+end\s+of\s+file|bad\s+export\s+index|failed\s+to\s+find\s+object|missing\s+property|"
    r"compile\s+error|incompatible)\b"
    r"|\b(?:failed\s+to\s+find\s+object|serial\s+size\s+mismatch|bad\s+name\s+index|linkerload|unversioned\s+properties)\b"
    r"|\bloadpackage.{0,40}fail",
    re.IGNORECASE,
)

_OOM_RE = re.compile(
    r"\bran\s+out\s+of\s+memory\b"
    r"|\bout\s+of\s+memory\b"
    r"|\boutofmemory\b"
    r"|\boom\b"
    r"|\bfailed\s+to\s+allocate\b"
    r"|\bcould\s+not\s+allocate\b"
    r"|\bmemory\s+allocation\s+failed\b"
    r"|\bvirtual\s+memory\b.{0,40}\b(?:low|exhaust|fail)\b"
    r"|\bpagefile\b.{0,40}\b(?:small|full|exhaust|fail)\b",
    re.IGNORECASE,
)

_ACCESS_VIOLATION_RE = re.compile(
    r"\b(?:exception_access_violation|0xc0000005|access\s+violation|sigsegv)\b",
    re.IGNORECASE,
)

_NULL_POINTER_RE = re.compile(
    r"\b(?:null\s+pointer|nullptr|nullreferenceexception|accessed\s+none|dereferenc\w*\s+null)\b",
    re.IGNORECASE,
)

_ASSERT_TEXT_RE = re.compile(
    r"\b(?:assertion\s+failed|ensure\s*\(|check\s*\(|verify\s*\(|checkf\s*\(|ensuremsgf\s*\()",
    re.IGNORECASE,
)


def _is_strict_int(value) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _env_value(environment: Mapping[str, str], name: str) -> str | None:
    matching_name = name.casefold()
    return next(
        (value for key, value in environment.items() if key.casefold() == matching_name),
        None,
    )


def compatibility_environment(
    base: Mapping[str, str] | None = None, *, enabled: bool = False
) -> dict[str, str]:
    """Copy the environment and add the workaround when enabled and unset."""
    environment = dict(os.environ if base is None else base)
    if enabled and _env_value(environment, OPENSSL_CAPABILITY_VARIABLE) is None:
        environment[OPENSSL_CAPABILITY_VARIABLE] = OPENSSL_STARTUP_WORKAROUND
    return environment


def _read_small_file(path: Path) -> bytes | None:
    try:
        with path.open("rb") as stream:
            data = stream.read(READ_LIMIT + 1)
    except OSError:
        return None
    return data if len(data) <= READ_LIMIT else None


def _steam_manifest(game: Path) -> Path:
    return game.parent.parent / f"appmanifest_{STEAM_APP_ID}.acf"


def _unescape_vdf(value: str) -> str:
    return value.replace("\\\\", "\\").replace('\\"', '"')


def _discover_game(environment: Mapping[str, str]) -> Path | None:
    program_files = _env_value(environment, "ProgramFiles(x86)")
    if not program_files:
        if os.name != "nt":
            return None
        program_files = r"C:\Program Files (x86)"

    steam = Path(program_files) / "Steam"
    default = steam / "steamapps" / "common" / GAME_DIRECTORY
    if (default / GAME_EXECUTABLE).is_file():
        return default

    library_data = _read_small_file(steam / "steamapps" / "libraryfolders.vdf")
    if library_data is not None:
        text = library_data.decode("utf-8-sig", errors="replace")
        libraries = re.findall(r'(?im)^\s*"path"\s+"((?:[^"\\]|\\.)+)"\s*$', text)
        libraries.extend(re.findall(r'(?im)^\s*"[0-9]+"\s+"((?:[^"\\]|\\.)+)"\s*$', text))
        seen: set[str] = set()
        for raw_library in libraries:
            decoded = _unescape_vdf(raw_library)
            key = decoded.casefold()
            if key in seen:
                continue
            seen.add(key)
            candidate = Path(decoded) / "steamapps" / "common" / GAME_DIRECTORY
            if (candidate / GAME_EXECUTABLE).is_file():
                return candidate
    return None


def _steam_build(game: Path) -> str | None:
    manifest = _read_small_file(_steam_manifest(game))
    if manifest is None:
        return None
    match = re.search(rb'"buildid"\s+"([0-9]{1,20})"', manifest, re.IGNORECASE)
    return match.group(1).decode("ascii") if match else None


def _crash_kind(properties: ET.Element) -> str:
    """Classify a UE crash context strictly in memory without returning raw text."""
    error = (properties.findtext("ErrorMessage") or "").strip()
    crash_type = (properties.findtext("CrashType") or "").strip().casefold()
    is_assert = (properties.findtext("IsAssert") or "").strip().casefold() in _IS_TRUE_VALUES
    is_oom = (
        (properties.findtext("IsOOM") or "").strip().casefold() in _IS_TRUE_VALUES
        or (properties.findtext("bIsOOM") or "").strip().casefold() in _IS_TRUE_VALUES
    )
    callstack = "\n".join(
        part
        for part in (
            properties.findtext("PCallStack") or "",
            properties.findtext("CallStack") or "",
        )
        if part
    )
    modules = properties.findtext("Modules") or ""
    # Only scan callstack/modules for OpenSSL signatures so unrelated text cannot skew other rules.
    openssl_context = "\n".join((error, callstack))

    if _RENDER_TIMEOUT_RE.search(error):
        return "render_thread_timeout"
    if _GRAPHICS_DEVICE_RE.search(error):
        return "graphics_device_error"
    if _OPENSSL_INDICATOR_RE.search(error) or (
        _OPENSSL_INDICATOR_RE.search(openssl_context)
        and not is_assert
        and crash_type not in ("assert", "ensure")
        and (
            _ACCESS_VIOLATION_RE.search(error)
            or _ILLEGAL_INST_RE.search(error)
            or crash_type == "startup"
            or (crash_type == "crash" and _OPENSSL_INDICATOR_RE.search(modules))
        )
    ):
        return "startup_openssl_cpu_cap"
    if _NETWORK_ERROR_RE.search(error):
        return "network_connection_error"
    if _MOD_ASSET_RE.search(error):
        return "mod_asset_mismatch"
    if is_oom or crash_type == "outofmemory" or _OOM_RE.search(error):
        return "out_of_memory"
    if _ACCESS_VIOLATION_RE.search(error):
        return "access_violation"
    if is_assert or crash_type in ("assert", "ensure") or _ASSERT_TEXT_RE.search(error):
        return "assertion"
    if _NULL_POINTER_RE.search(error):
        return "null_pointer"
    return "unclassified"


def _crash_context_signals(properties: ET.Element, kind: str) -> list[str]:
    """Derive anonymous aggregate signals from UE4.20 crash metadata without leaking raw strings."""
    signals: list[str] = []
    game_state = (properties.findtext("GameStateName") or "").strip()
    if game_state == "BP_GameState_C":
        signals.append("modded_gamestate_crashes")
    elif game_state in ("GameState", "GameStateBase"):
        signals.append("base_gamestate_crashes")

    if kind == "render_thread_timeout":
        error = properties.findtext("ErrorMessage") or ""
        timeout_match = _RENDER_TIMEOUT_SECONDS_RE.search(error)
        uptime_text = (properties.findtext("SecondsSinceStart") or "").strip()
        if timeout_match and uptime_text:
            try:
                timeout_val = float(timeout_match.group(1))
                uptime_val = float(uptime_text)
                if math.isfinite(timeout_val) and math.isfinite(uptime_val) and timeout_val > uptime_val:
                    signals.append("render_timeout_exceeds_uptime")
            except ValueError:
                pass
    return signals


def _crash_details(properties: ET.Element, kind: str, version: str | None, modified_ns: int) -> dict:
    def number(value: str | None) -> float | None:
        try:
            result = float(value)
        except (TypeError, ValueError):
            return None
        return result if math.isfinite(result) and 0 <= result <= 1e12 else None

    raw_type = (properties.findtext("CrashType") or "").strip().casefold()
    raw_state = (properties.findtext("GameStateName") or "").strip()
    match = _RENDER_TIMEOUT_SECONDS_RE.search(properties.findtext("ErrorMessage") or "")
    return {
        "category": kind,
        "reported_at_utc": datetime.fromtimestamp(modified_ns // 1_000_000_000, timezone.utc).isoformat()
        if modified_ns else None,
        "type": raw_type if raw_type in {"crash", "assert", "ensure", "gpucrash", "outofmemory", "startup"} else None,
        "engine_version": version,
        "assertion": (properties.findtext("IsAssert") or "").casefold().strip() in _IS_TRUE_VALUES,
        "ensure": (properties.findtext("IsEnsure") or "").casefold().strip() in _IS_TRUE_VALUES,
        "game_state": raw_state if raw_state in {"GameState", "GameStateBase", "BP_GameState_C"} else None,
        "uptime_seconds": number(properties.findtext("SecondsSinceStart")),
        "render_wait_seconds": number(match.group(1)) if match else None,
    }


def _crash_summary_and_signals(
    saved: Path | None, *, details: list[dict] | None = None,
) -> tuple[dict, dict[str, int]]:
    paths: list[Path] = []
    if saved is not None:
        try:
            crashes_dir = saved / "Crashes"
            if crashes_dir.is_dir():
                paths = sorted(
                    path for path in crashes_dir.glob("*/CrashContext.runtime-xml") if path.is_file()
                )
        except OSError:
            paths = []

    counts: Counter[str] = Counter()
    signal_counts: Counter[str] = Counter()
    versions: set[str] = set()
    recent = {}
    if details is not None:
        def modified(path):
            try:
                return path.stat().st_mtime_ns
            except OSError:
                return 0
        modified_times = {path: modified(path) for path in paths}
        paths.sort(key=modified_times.__getitem__, reverse=True)
        recent.update((path, modified_times[path]) for path in paths[:10])

    for path in paths:
        data = _read_small_file(path)
        # Standard UE crash contexts do not need a document type or entity declarations.
        if data is None or _DTD_OR_ENTITY_RE.search(data.replace(b"\0", b"")):
            counts["unreadable"] += 1
            if path in recent:
                details.append({"category": "unreadable"})
            continue
        try:
            properties = ET.fromstring(data).find("RuntimeProperties")
        except (ET.ParseError, LookupError, ValueError):
            properties = None
        if properties is None:
            counts["unreadable"] += 1
            if path in recent:
                details.append({"category": "unreadable"})
            continue
        kind = _crash_kind(properties)
        counts[kind] += 1
        signal_counts.update(_crash_context_signals(properties, kind))
        version = re.match(
            r"[0-9]+\.[0-9]+\.[0-9]+",
            (properties.findtext("EngineVersion") or "").strip(),
        )
        if version:
            versions.add(version.group())
        if path in recent:
            details.append(_crash_details(properties, kind, version.group() if version else None, recent[path]))
    return (
        {"total": len(paths), "categories": dict(counts), "engine_versions": sorted(versions)},
        {
            "modded_gamestate_crashes": signal_counts.get("modded_gamestate_crashes", 0),
            "base_gamestate_crashes": signal_counts.get("base_gamestate_crashes", 0),
            "render_timeout_exceeds_uptime": signal_counts.get("render_timeout_exceeds_uptime", 0),
        },
    )


def _crash_summary(saved: Path | None) -> dict:
    summary, _ = _crash_summary_and_signals(saved)
    return summary


def _empty_network_readiness(*, queried: bool = False) -> dict:
    state = "unavailable" if queried else "not_queried"
    return {
        "queried": queried,
        "loopback_ready": None,
        "steam_running": None,
        "firewall_state": state,
        "app_firewall_status": state,
        "rule_counts": None,
        "per_app_guidance": PER_APP_FIREWALL_GUIDANCE,
    }


def _run_readonly_command(argv: list[str], *, env: Mapping[str, str] | None = None) -> str | None:
    kwargs: dict = {
        "capture_output": True,
        "text": True,
        "timeout": SUBPROCESS_TIMEOUT_SECONDS,
        "check": False,
    }
    if os.name == "nt":
        kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    if env is not None:
        kwargs["env"] = dict(env)
    try:
        result = subprocess.run(argv, **kwargs)
    except (OSError, subprocess.SubprocessError):
        return None
    if result.returncode != 0:
        return None
    return result.stdout


def _probe_loopback_ready() -> bool:
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
            probe.bind(("127.0.0.1", 0))
            return True
    except OSError:
        return False


def _parse_firewall_profile_state(output: str | None) -> str:
    if not output:
        return "unavailable"
    match = re.search(r"(?im)^\s*State\s+(ON|OFF)\s*$", output)
    if not match:
        return "unknown"
    return "enabled" if match.group(1).upper() == "ON" else "disabled"


def _summarize_rule_counts(counts: Mapping[str, int]) -> str:
    inbound_allow = counts.get("inbound_allow", 0)
    inbound_block = counts.get("inbound_block", 0)
    outbound_allow = counts.get("outbound_allow", 0)
    outbound_block = counts.get("outbound_block", 0)
    total_allow = inbound_allow + outbound_allow
    total_block = inbound_block + outbound_block
    if total_block and total_allow:
        return "mixed"
    if total_block:
        return "blocked"
    if total_allow:
        return "allowed"
    return "no_explicit_rule"


def _probe_windows_app_firewall(exe_path: Path) -> tuple[str, dict[str, int] | None]:
    # Pass path via environment variable to avoid PowerShell quoting/injection issues.
    script = (
        "$target = $env:HN_CHECK_EXE; "
        "$filters = Get-NetFirewallApplicationFilter -ErrorAction Stop | "
        "Where-Object { $_.Program -and [System.Environment]::ExpandEnvironmentVariables($_.Program).Equals($target, [System.StringComparison]::OrdinalIgnoreCase) }; "
        "$c = @{ inbound_allow = 0; inbound_block = 0; outbound_allow = 0; outbound_block = 0 }; "
        "foreach ($f in $filters) { "
        "  $r = Get-NetFirewallRule -AssociatedNetFirewallApplicationFilter $f -ErrorAction SilentlyContinue; "
        "  foreach ($rule in $r) { "
        "    if ($rule.Enabled -ne 'True') { continue }; "
        "    if ($rule.Direction -eq 'Inbound' -and $rule.Action -eq 'Allow') { $c.inbound_allow++ } "
        "    elseif ($rule.Direction -eq 'Inbound' -and $rule.Action -eq 'Block') { $c.inbound_block++ } "
        "    elseif ($rule.Direction -eq 'Outbound' -and $rule.Action -eq 'Allow') { $c.outbound_allow++ } "
        "    elseif ($rule.Direction -eq 'Outbound' -and $rule.Action -eq 'Block') { $c.outbound_block++ } "
        "  } "
        "}; "
        "$c | ConvertTo-Json -Compress"
    )
    env = dict(os.environ)
    env["HN_CHECK_EXE"] = str(exe_path)
    output = _run_readonly_command(
        ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", script],
        env=env,
    )
    if not output:
        return "unavailable", None
    try:
        parsed = json.loads(output.strip())
    except ValueError:
        return "unavailable", None
    if not isinstance(parsed, dict):
        return "unavailable", None
    counts: dict[str, int] = {}
    for key in ("inbound_allow", "inbound_block", "outbound_allow", "outbound_block"):
        raw_val = parsed.get(key, 0)
        if isinstance(raw_val, bool):
            return "unavailable", None
        try:
            numeric = int(raw_val)
        except (ValueError, TypeError):
            return "unavailable", None
        counts[key] = max(0, numeric)
    return _summarize_rule_counts(counts), counts


def _probe_steam_running() -> bool | None:
    if os.name != "nt":
        return None
    output = _run_readonly_command(["tasklist", "/FI", "IMAGENAME eq steam.exe", "/NH"])
    if output is None:
        return None
    return "steam.exe" in output.casefold()


def probe_network_readiness(
    game: Path | None = None, *, environment: Mapping[str, str] | None = None
) -> dict:
    """Run non-destructive, read-only multiplayer/firewall readiness checks."""
    result = _empty_network_readiness(queried=True)
    result["loopback_ready"] = _probe_loopback_ready()
    if os.name != "nt":
        return result

    result["steam_running"] = _probe_steam_running()
    result["firewall_state"] = _parse_firewall_profile_state(
        _run_readonly_command(["netsh", "advfirewall", "show", "currentprofile", "state"])
    )
    if game is None and environment is not None:
        game = _discover_game(environment)
    exe_path = game / GAME_EXECUTABLE if game is not None else None
    if exe_path is not None and exe_path.is_file():
        status, counts = _probe_windows_app_firewall(exe_path)
        result["app_firewall_status"] = status
        result["rule_counts"] = counts
    else:
        result["app_firewall_status"] = "game_not_found"
    return result


def collect(
    game: Path | None = None,
    *,
    saved: Path | None = None,
    environment: Mapping[str, str] | None = None,
    check_network: bool = False,
    verbose: bool = False,
    network_probe: Callable[[Path | None, Mapping[str, str]], Mapping] | None = None,
) -> dict:
    """Collect shareable fields without reporting local paths or raw crash contents."""
    environment = os.environ if environment is None else environment
    if game is None:
        game = _discover_game(environment)
    if saved is None:
        local_appdata = _env_value(environment, "LOCALAPPDATA")
        if local_appdata:
            saved = Path(local_appdata) / "HelloNeighbor" / "Saved"

    value = _env_value(environment, OPENSSL_CAPABILITY_VARIABLE)
    if value is None:
        inherited_status = "unset"
    elif value == OPENSSL_STARTUP_WORKAROUND:
        inherited_status = "matches_workaround"
    else:
        inherited_status = "different"

    if check_network:
        if network_probe is not None:
            raw_network = network_probe(game, environment)
            network_readiness = _sanitize_network_readiness(raw_network)
        else:
            network_readiness = probe_network_readiness(game, environment=environment)
    else:
        network_readiness = _empty_network_readiness(queried=False)

    details = [] if verbose else None
    crash_summary, crash_signals = _crash_summary_and_signals(saved, details=details)
    return {
        **({"recent_crashes": details} if verbose else {}),
        "steam": {
            "app_id": STEAM_APP_ID,
            "build_id": _steam_build(game) if game else None,
            "executable_present": game is not None and (game / GAME_EXECUTABLE).is_file(),
            "hn1mp_pak_present": game is not None and (game / MOD_PAK).is_file(),
            "local_dxgi_present": game is not None and (game / LOCAL_DXGI).is_file(),
        },
        "startup_compatibility": {
            "variable": OPENSSL_CAPABILITY_VARIABLE,
            "verified_workaround_value": OPENSSL_STARTUP_WORKAROUND,
            "inherited_status": inherited_status,
        },
        "crash_reports": crash_summary,
        "crash_context_signals": crash_signals,
        "network_readiness": network_readiness,
    }


def _sanitize_network_readiness(raw: Mapping | None) -> dict:
    if not isinstance(raw, Mapping):
        return _empty_network_readiness(queried=False)
    queried = bool(raw.get("queried", False))
    firewall_state = str(raw.get("firewall_state", "not_queried" if not queried else "unavailable"))
    if firewall_state not in _ALLOWED_FIREWALL_STATES:
        firewall_state = "unavailable"
    app_status = str(raw.get("app_firewall_status", "not_queried" if not queried else "unavailable"))
    if app_status not in _ALLOWED_APP_FIREWALL_STATUSES:
        app_status = "unavailable"
    rule_counts = None
    raw_counts = raw.get("rule_counts")
    if isinstance(raw_counts, Mapping):
        rule_counts = {
            key: max(0, int(raw_counts.get(key, 0)))
            for key in ("inbound_allow", "inbound_block", "outbound_allow", "outbound_block")
            if _is_strict_int(raw_counts.get(key, 0))
        }
    loopback = raw.get("loopback_ready")
    steam_running = raw.get("steam_running")
    return {
        "queried": queried,
        "loopback_ready": loopback if isinstance(loopback, bool) else None,
        "steam_running": steam_running if isinstance(steam_running, bool) else None,
        "firewall_state": firewall_state,
        "app_firewall_status": app_status,
        "rule_counts": rule_counts,
        "per_app_guidance": PER_APP_FIREWALL_GUIDANCE,
    }


def sanitize_report(report: Mapping) -> dict:
    """Re-build a report through a strict allowlist so no private values can leak."""
    raw_steam = report.get("steam") if isinstance(report.get("steam"), Mapping) else {}
    raw_startup = (
        report.get("startup_compatibility")
        if isinstance(report.get("startup_compatibility"), Mapping)
        else {}
    )
    raw_crashes = (
        report.get("crash_reports") if isinstance(report.get("crash_reports"), Mapping) else {}
    )

    build_raw = raw_steam.get("build_id")
    build_id = (
        build_raw
        if isinstance(build_raw, str) and re.fullmatch(r"[0-9]{1,20}", build_raw)
        else None
    )
    inherited_raw = raw_startup.get("inherited_status")
    inherited_status = inherited_raw if inherited_raw in _ALLOWED_INHERITED_STATUSES else "unset"

    categories: dict[str, int] = {}
    raw_categories = raw_crashes.get("categories")
    if isinstance(raw_categories, Mapping):
        for kind in _REPORT_LABELS:
            value = raw_categories.get(kind, 0)
            if isinstance(value, int) and not isinstance(value, bool) and value > 0:
                categories[kind] = value

    versions: list[str] = []
    raw_versions = raw_crashes.get("engine_versions")
    if isinstance(raw_versions, (list, tuple, set)):
        versions = sorted({
            entry
            for entry in raw_versions
            if isinstance(entry, str) and re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", entry)
        })

    total_raw = raw_crashes.get("total", 0)
    total = total_raw if isinstance(total_raw, int) and not isinstance(total_raw, bool) and total_raw >= 0 else 0

    raw_signals = (
        report.get("crash_context_signals")
        if isinstance(report.get("crash_context_signals"), Mapping)
        else {}
    )
    signals = {}
    for sig_key in (
        "modded_gamestate_crashes",
        "base_gamestate_crashes",
        "render_timeout_exceeds_uptime",
    ):
        sig_val = raw_signals.get(sig_key, 0)
        signals[sig_key] = (
            sig_val if isinstance(sig_val, int) and not isinstance(sig_val, bool) and sig_val >= 0 else 0
        )

    return {
        "steam": {
            "app_id": STEAM_APP_ID,
            "build_id": build_id,
            "executable_present": bool(raw_steam.get("executable_present", False)),
            "hn1mp_pak_present": bool(raw_steam.get("hn1mp_pak_present", False)),
            "local_dxgi_present": bool(raw_steam.get("local_dxgi_present", False)),
        },
        "startup_compatibility": {
            "variable": OPENSSL_CAPABILITY_VARIABLE,
            "verified_workaround_value": OPENSSL_STARTUP_WORKAROUND,
            "inherited_status": inherited_status,
        },
        "crash_reports": {
            "total": total,
            "categories": categories,
            "engine_versions": versions,
        },
        "crash_context_signals": signals,
        "network_readiness": _sanitize_network_readiness(report.get("network_readiness")),
    }


def _recent_crash_lines(rows: list) -> list[str]:
    lines = ["Recent crash reports (newest first, up to 10):"]
    for row in rows[:10]:
        category = row.get("category") if isinstance(row, Mapping) else None
        if not isinstance(category, str) or category not in _REPORT_LABELS:
            continue
        values = [category]
        for key, label, pattern in (
            ("reported_at_utc", "report UTC", r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}\+00:00"),
            ("type", "type", r"crash|assert|ensure|gpucrash|outofmemory|startup"),
            ("engine_version", "UE", r"[0-9]{1,5}\.[0-9]{1,5}\.[0-9]{1,5}"),
            ("game_state", "GameState", r"GameState|GameStateBase|BP_GameState_C"),
        ):
            value = row.get(key)
            if isinstance(value, str) and re.fullmatch(pattern, value):
                values.append(f"{label}={value}")
        for key, label in (("uptime_seconds", "uptime seconds"), ("render_wait_seconds", "render wait seconds")):
            value = row.get(key)
            if type(value) in (float, int) and 0 <= value <= 1e12:
                values.append(f"{label}={value}")
        if row.get("assertion") is True:
            values.append("assertion")
        if row.get("ensure") is True:
            values.append("ensure")
        lines.append(f"  {len(lines)}. " + ", ".join(values))
    if len(lines) == 1:
        lines.append("  No saved crash details.")
    return lines


def format_report(report: dict) -> str:
    """Format the safe report for the CLI or desktop diagnostics view."""
    safe = sanitize_report(report)
    steam = safe["steam"]
    startup = safe["startup_compatibility"]
    crashes = safe["crash_reports"]
    network = safe["network_readiness"]
    inherited = {
        "unset": "is unset",
        "matches_workaround": "matches the vendor's startup workaround",
        "different": "has a different value",
    }[startup["inherited_status"]]
    executable = "found" if steam["executable_present"] else "not found"
    mod_pak = "found" if steam["hn1mp_pak_present"] else "not found"
    local_dxgi = "found" if steam["local_dxgi_present"] else "not found"
    lines = [
        f"Steam app {steam['app_id']}, build {steam['build_id'] or 'unknown'}",
        f"Retail executable {executable}. HN1MP PAK {mod_pak}. Local dxgi.dll {local_dxgi}.",
        f"Inherited {startup['variable']} {inherited}.",
        f"Startup workaround value is {startup['verified_workaround_value']}. Game launch is untested.",
        f"Found {crashes['total']} saved crash report(s).",
    ]
    present_kinds: list[str] = []
    for kind, label in _REPORT_LABELS.items():
        count = crashes["categories"].get(kind, 0)
        if count:
            lines.append(f"  {count} {label}")
            present_kinds.append(kind)
    if crashes["engine_versions"]:
        lines.append("Unreal versions in reports: " + ", ".join(crashes["engine_versions"]) + ".")
    signals = safe["crash_context_signals"]
    if signals["modded_gamestate_crashes"] or signals["base_gamestate_crashes"]:
        lines.append(
            f"Crash GameState context: {signals['modded_gamestate_crashes']} modded (BP_GameState_C), "
            f"{signals['base_gamestate_crashes']} base engine (GameState)."
        )
    if signals["render_timeout_exceeds_uptime"]:
        lines.append(
            f"Note: {signals['render_timeout_exceeds_uptime']} render-thread timeout(s) reported a wait "
            "exceeding SecondsSinceStart (consistent with possible OS sleep/standby clock jump; unverified)."
        )
    for kind in present_kinds:
        hint = REMEDIATION_HINTS.get(kind)
        if hint:
            lines.append(f"Hint ({_REPORT_LABELS[kind]}): {hint}")
    if isinstance(report.get("recent_crashes"), list):
        lines.extend(_recent_crash_lines(report["recent_crashes"]))
    lines.append("Test a clean Steam launch and modded host/join separately.")
    if not network["queried"]:
        lines.append("Firewall state was not queried.")
    else:
        loopback_text = {True: "ready", False: "failed", None: "not checked"}[network["loopback_ready"]]
        steam_text = {True: "running", False: "not running", None: "unknown"}[network["steam_running"]]
        lines.append(
            f"Network readiness (read-only): loopback {loopback_text}, Steam client {steam_text}, "
            f"firewall profile {network['firewall_state']}, per-app status {network['app_firewall_status']}."
        )
        counts = network["rule_counts"]
        if counts:
            lines.append(
                f"  Matching enabled rules: inbound allow={counts.get('inbound_allow', 0)}, "
                f"inbound block={counts.get('inbound_block', 0)}, "
                f"outbound allow={counts.get('outbound_allow', 0)}, "
                f"outbound block={counts.get('outbound_block', 0)}."
            )
        lines.append(network["per_app_guidance"])
    return "\n".join(lines)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--game", type=Path, help="Steam game's installation directory")
    parser.add_argument("--saved", type=Path, help="override the HelloNeighbor/Saved directory")
    parser.add_argument(
        "--check-network",
        action="store_true",
        help="run read-only loopback, Steam process, and Windows Firewall checks",
    )
    parser.add_argument("--verbose", action="store_true", help="show safe per-crash details for the newest reports")
    parser.add_argument("--json", action="store_true", help="print the safe machine-readable report")
    args = parser.parse_args()
    report = collect(args.game, saved=args.saved, check_network=args.check_network, verbose=args.verbose)
    print(json.dumps(report, indent=2) if args.json else format_report(report))


if __name__ == "__main__":
    main()
