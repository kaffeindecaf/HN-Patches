"""Headless local bridge connecting the in-game Hello Neighbor UE4SS menu to Kaffeins Patches."""

from __future__ import annotations

import argparse
import csv
import ctypes
from dataclasses import dataclass
from datetime import datetime, timezone
import faulthandler
import getpass
import json
import logging
import os
from pathlib import Path
import re
import socket
import subprocess
import sys
import threading
import time
import traceback
from typing import Any
from urllib import error as urlerror, request as urlrequest

SCRIPT_DIR = Path(__file__).resolve().parent
REPO_ROOT = SCRIPT_DIR if (SCRIPT_DIR / "server.py").is_file() else SCRIPT_DIR.parents[1]
for _p in (str(SCRIPT_DIR), str(REPO_ROOT)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import campaign_data
import diagnostics_export
import patch_install
import server as lobby_server
import stability
import coop_sync
from steam_packets import SteamPackets
from steam_matchmaking import FRIENDS, OPEN, PASSWORD, valid_lobby
from steam_password import MAX_PASSWORD, PasswordGate, PasswordRejected, client_context, new_server_context


ROOT_LOGGER = logging.getLogger("kaffeins")
LOGGER = logging.getLogger("kaffeins.native_bridge")
LOGGER.addHandler(logging.NullHandler())

LOG_FILENAME = "kaffeins-patches.log"
MISMATCH_LEVEL = 35
CRASH_LEVEL = logging.CRITICAL
logging.addLevelName(MISMATCH_LEVEL, "MISMATCH")
logging.addLevelName(CRASH_LEVEL, "CRASH")

_LOG_WRITE_LOCK = threading.Lock()
_ACTIVE_LOG_PATH: Path | None = None
_FAULT_LOG_HANDLE: Any = None
_HOOKS_INSTALLED = False

_SECRET_FIELD_NAMES = frozenset({
    "password", "passwd", "pwd", "secret", "token", "auth_token", "session_token",
    "credential", "credentials", "private_key", "api_key", "kp_tls", "cert", "pem",
    "authorization",
})
_SECRET_INLINE_RE = re.compile(
    r"(?i)\b(password|passwd|pwd|secret|token|auth_token|session_token|credential|api_key|private_key|authorization)"
    r"(\s*[=:]\s*)(\"[^\"]*\"|'[^']*'|[^\s,;}\]]+)"
)

LOGGED_ACTIONS = {
    "copy_steam_id", "cycle_host_option", "export_diagnostics", "gather_clear", "gather_enter", "gather_leave",
    "host_lobby", "install_startup_patch", "join_lobby", "leave_lobby", "paste_steam_id", "play_shotgun_sound",
    "refresh_lobbies", "shotgun_hit",
    "remove_startup_patch", "reset_defaults", "run_diagnostics", "set_host_text", "set_slider",
    "start_match", "toggle_feature", "toggle_modifier", "toggle_ready",
    "steam_host", "steam_join", "steam_failed", "coop_host", "coop_join", "coop_stop", "coop_title",
    "steam_match_open", "steam_match_refresh", "steam_match_host", "steam_match_join",
    "steam_match_leave", "steam_match_friends", "steam_match_invite", "steam_match_play",
    "steam_match_access", "steam_match_password", "steam_match_invite_received",
    "coop_kick", "coop_force_death", "coop_team_reset", "coop_gather", "coop_clear_notice",
}


_STEAM_ID_RE = re.compile(r"\b7656119\d{10}\b")


def _scrub_log_ids(text: str) -> str:
    return _STEAM_ID_RE.sub("<steam_id>", _scrub_text(text))


def _scrub_text(text: str) -> str:
    return _SECRET_INLINE_RE.sub(lambda m: f"{m.group(1)}{m.group(2)}<redacted>", text)


def _format_kv(fields: dict[str, Any]) -> str:
    parts: list[str] = []
    for k, v in fields.items():
        name = str(k)
        if name.lower() in _SECRET_FIELD_NAMES:
            parts.append(f"{name}=<redacted>")
        else:
            raw = str(v).replace("\r", "").replace("\n", "\\n")
            parts.append(f"{name}={_scrub_text(raw)}")
    return " ".join(parts)


def _iso_utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"


def _component_from_logger(logger_name: str) -> str:
    if logger_name.startswith("kaffeins."):
        name = logger_name.split(".", 1)[1]
        if name == "native_bridge":
            return "bridge"
        return name
    return logger_name or "bridge"


def _severity_from_record(record: logging.LogRecord) -> str:
    explicit = getattr(record, "severity", None)
    if isinstance(explicit, str) and explicit in {"INFO", "WARN", "ERROR", "CRASH", "MISMATCH"}:
        return explicit
    if record.levelno >= logging.CRITICAL:
        return "CRASH"
    if record.levelno >= logging.ERROR:
        return "ERROR"
    if record.levelno == MISMATCH_LEVEL:
        return "MISMATCH"
    if record.levelno >= logging.WARNING:
        return "WARN"
    return "INFO"


class KaffeinsLogFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        ts = datetime.fromtimestamp(record.created, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"
        severity = _severity_from_record(record)
        component = getattr(record, "component", None) or _component_from_logger(record.name)
        msg = _scrub_text(record.getMessage()).replace("\r", "")
        line = f"{ts} [PY] [{severity}] [{component}] {msg}"
        if record.exc_info:
            tb = self.formatException(record.exc_info)
            if tb:
                line = f"{line}\n{_scrub_text(tb)}"
        return line


class KaffeinsAppendFileHandler(logging.Handler):
    """Append+flush+close per emit so Python and Lua never hold conflicting locks on Windows."""

    def __init__(self, path: Path) -> None:
        super().__init__()
        self.path = path

    def emit(self, record: logging.LogRecord) -> None:
        try:
            line = self.format(record)
            with _LOG_WRITE_LOCK:
                self.path.parent.mkdir(parents=True, exist_ok=True)
                with self.path.open("a", encoding="utf-8", errors="replace") as fh:
                    fh.write(line + "\n")
                    fh.flush()
        except Exception:
            self.handleError(record)


def _fallback_log_path() -> Path:
    base = os.environ.get("LOCALAPPDATA")
    root = Path(base) if base else (Path.home() / "AppData" / "Local")
    return root / "KaffeinsPatches" / LOG_FILENAME


def _is_writable_log(candidate: Path) -> bool:
    try:
        candidate.parent.mkdir(parents=True, exist_ok=True)
        with candidate.open("a", encoding="utf-8"):
            pass
        return True
    except OSError:
        return False


def resolve_log_path(runtime_dir: Path | None = None, mods_dir: Path | None = None) -> Path:
    candidates: list[Path] = []
    env_override = os.environ.get("KAFFEINS_LOG_PATH", "").strip()
    if env_override:
        candidates.append(Path(env_override))

    if mods_dir is not None:
        mod_dir = mods_dir / "KaffeinsTitleMenu"
        if mod_dir.is_dir():
            candidates.append(mod_dir / LOG_FILENAME)

    if runtime_dir is not None:
        rt = runtime_dir.resolve()
        # Installed layout: <UE4SS>/Mods/KaffeinsTitleMenu/bridge/runtime
        if len(rt.parents) >= 2 and rt.parent.name.lower() == "bridge" and rt.parents[1].name.lower() == "kaffeinstitlemenu":
            candidates.append(rt.parents[1] / LOG_FILENAME)

    # Installed script layout: <UE4SS>/Mods/KaffeinsTitleMenu/bridge/native_menu_bridge.py
    if SCRIPT_DIR.name.lower() == "bridge" and SCRIPT_DIR.parent.name.lower() == "kaffeinstitlemenu":
        candidates.append(SCRIPT_DIR.parent / LOG_FILENAME)

    # Repo checkout: prefer installed KaffeinsTitleMenu mod folder if present, else runtime_dir
    detected_mods = find_ue4ss_mods_dir(mods_dir)
    if detected_mods is not None:
        mod_dir = detected_mods / "KaffeinsTitleMenu"
        if mod_dir.is_dir():
            candidates.append(mod_dir / LOG_FILENAME)

    if runtime_dir is not None:
        candidates.append(runtime_dir.resolve() / LOG_FILENAME)

    candidates.append(_fallback_log_path())

    seen: set[str] = set()
    for candidate in candidates:
        key = str(candidate).lower()
        if key in seen:
            continue
        seen.add(key)
        if _is_writable_log(candidate):
            return candidate
    return _fallback_log_path()


def _write_raw_crash_line(component: str, message: str, tb_text: str = "") -> None:
    path = _ACTIVE_LOG_PATH or resolve_log_path()
    ts = _iso_utc_now()
    line = f"{ts} [PY] [CRASH] [{component}] {_scrub_text(message)}"
    if tb_text:
        line = f"{line}\n{_scrub_text(tb_text.rstrip())}"
    try:
        with _LOG_WRITE_LOCK:
            path.parent.mkdir(parents=True, exist_ok=True)
            with path.open("a", encoding="utf-8", errors="replace") as fh:
                fh.write(line + "\n")
                fh.flush()
    except OSError:
        pass


def install_crash_hooks(log_path: Path) -> None:
    global _FAULT_LOG_HANDLE, _HOOKS_INSTALLED
    if _FAULT_LOG_HANDLE is None:
        try:
            log_path.parent.mkdir(parents=True, exist_ok=True)
            _FAULT_LOG_HANDLE = log_path.open("a", encoding="utf-8", buffering=1, errors="replace")
            faulthandler.enable(file=_FAULT_LOG_HANDLE, all_threads=True)
        except Exception:
            _FAULT_LOG_HANDLE = None

    if _HOOKS_INSTALLED:
        return
    _HOOKS_INSTALLED = True
    prev_sys_hook = sys.excepthook
    prev_thread_hook = threading.excepthook

    def _sys_excepthook(exc_type: type[BaseException], exc_value: BaseException, exc_tb: Any) -> None:
        tb_text = "".join(traceback.format_exception(exc_type, exc_value, exc_tb))
        thread = threading.current_thread()
        _write_raw_crash_line(
            "excepthook",
            f"Unhandled exception thread={thread.name} ident={thread.ident} type={exc_type.__name__} msg={exc_value}",
            tb_text,
        )
        try:
            prev_sys_hook(exc_type, exc_value, exc_tb)
        except Exception:
            pass

    def _threading_excepthook(args: threading.ExceptHookArgs) -> None:
        tb_text = "".join(traceback.format_exception(args.exc_type, args.exc_value, args.exc_traceback))
        tname = args.thread.name if args.thread else "unknown"
        tident = args.thread.ident if args.thread else None
        _write_raw_crash_line(
            "thread_excepthook",
            f"Unhandled thread exception thread={tname} ident={tident} type={args.exc_type.__name__} msg={args.exc_value}",
            tb_text,
        )
        try:
            prev_thread_hook(args)
        except Exception:
            pass

    sys.excepthook = _sys_excepthook
    threading.excepthook = _threading_excepthook


def close_fault_log() -> None:
    global _FAULT_LOG_HANDLE
    if _FAULT_LOG_HANDLE is not None:
        try:
            faulthandler.disable()
        except Exception:
            pass
        try:
            _FAULT_LOG_HANDLE.close()
        except OSError:
            pass
        _FAULT_LOG_HANDLE = None


def log_failure(operation: str, error: BaseException, *, severity: str = "ERROR", **context: Any) -> None:
    tb_text = "".join(traceback.format_exception(type(error), error, error.__traceback__))
    frames = " > ".join(f"{frame.name}:{frame.lineno}" for frame in traceback.extract_tb(error.__traceback__)[-8:])
    fields: dict[str, Any] = {
        "op": operation,
        "type": type(error).__name__,
        "errno": getattr(error, "errno", None),
        "msg": str(error),
        "thread": threading.current_thread().name,
        "frames": frames or "unavailable",
    }
    fields.update(context)
    level = logging.CRITICAL if severity == "CRASH" else (MISMATCH_LEVEL if severity == "MISMATCH" else logging.ERROR)
    LOGGER.log(
        level,
        "%s failed %s\n%s",
        operation,
        _format_kv(fields),
        _scrub_text(tb_text.rstrip()),
        extra={"severity": severity, "component": "bridge"},
    )


def enable_runtime_log(runtime_dir: Path, *, mods_dir: Path | None = None) -> Path:
    global _ACTIVE_LOG_PATH
    log_path = resolve_log_path(runtime_dir=runtime_dir, mods_dir=mods_dir)
    _ACTIVE_LOG_PATH = log_path
    formatter = KaffeinsLogFormatter()

    existing = [h for h in ROOT_LOGGER.handlers if isinstance(h, KaffeinsAppendFileHandler)]
    if not any(h.path.resolve() == log_path.resolve() for h in existing):
        for h in existing:
            ROOT_LOGGER.removeHandler(h)
        handler = KaffeinsAppendFileHandler(log_path)
        handler.setFormatter(formatter)
        ROOT_LOGGER.addHandler(handler)
    ROOT_LOGGER.setLevel(logging.INFO)
    ROOT_LOGGER.propagate = False

    install_crash_hooks(log_path)
    print(f"[KaffeinsPatches] Log file: {log_path}", flush=True)
    return log_path

ACT_TO_INT = {
    "Act 1": 1,
    "Act 1 Basement": 1,
    "Act 2": 2,
    "Act 3": 3,
}
INT_TO_ACT = {
    1: "Act 1",
    2: "Act 2",
    3: "Act 3",
}
ACT_TO_MAP = {
    "Act 1": "Act1_Main",
    "Act 1 Basement": "Act1_Basement_Main",
    "Act 2": "Act2_Main",
    "Act 3 Intro": "Act3_Intro",
    "Apartments": "Apartments",
    "Act 3": "Main_Level",
    "Act 3 Basement": "Act3_Basement",
    "Fear Supermarket": "Fear_Supermarket",
    "Fear School": "Fear_School",
    "Fear Darkness": "Fear_Darkness",
    "Fear Factory": "Fear_Factory",
    "Finale Main": "FinaleMain",
    "Final": "Final",
    "Final Battle": "FinalBattle_Scene",
    "Final Thing": "Final_Thing",
}
ACT_TO_START_BOUNDARY = {
    "Act 1": "A1-INTRO",
    "Act 1 Basement": "A1-BASE",
    "Act 2": "A2-INTRO",
    "Act 3": "A3-INTRO",
}

ACTS_ORDER = ["Act 1", "Act 1 Basement", "Act 2", "Act 3"]

STEAM_MAPS = {
    "Act 1": "/Game/Maps/Act1/Act1_Main",
    "Act 1 Basement": "/Game/Maps/Act1_Basement/Act1_Basement_Main",
    "Act 2": "/Game/Maps/Act2/Act2_Main",
    "Act 3 Intro": "/Game/Maps/Act3/Act3_Intro",
    "Apartments": "/Game/Maps/Apartments",
    "Act 3": "/Game/Maps/Main_Level",
    "Act 3 Basement": "/Game/Maps/Act3_Basement/Act3_Basement",
    "Fear Supermarket": "/Game/Maps/Fear_Supermarket",
    "Fear School": "/Game/Maps/Fear_School",
    "Fear Darkness": "/Game/Maps/Fear_Darkness",
    "Fear Factory": "/Game/Maps/Fear_Factory",
    "Finale Main": "/Game/Maps/Act3/Finale/FinaleMain",
    "Final": "/Game/Maps/Final",
    "Final Battle": "/Game/Maps/FinalBattle_Scene",
    "Final Thing": "/Game/Maps/Final_Thing",
}
STEAM_INDIVIDUAL = 76561197960265728


def active_steam_id() -> str:
    """Local routing hint only. The client registry cannot authenticate a peer."""
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Valve\Steam\ActiveProcess") as key:
            account, kind = winreg.QueryValueEx(key, "ActiveUser")
            if kind == winreg.REG_DWORD and 0 < account < 2**32:
                return str(STEAM_INDIVIDUAL + account)
    except (ImportError, OSError):
        pass
    return ""


def valid_steam_id(value: str) -> bool:
    return (len(value) == 17 and value.isascii() and value.isdecimal()
            and STEAM_INDIVIDUAL < int(value) < STEAM_INDIVIDUAL + 2**32)


class _WinTimerResolution:
    """Enable 1 ms Windows timer resolution only while a co-op session is active."""

    def __init__(self, period_ms: int = 1) -> None:
        self._period_ms = period_ms
        self._active = False

    def set_active(self, active: bool) -> None:
        want = bool(active)
        if want == self._active or os.name != "nt":
            return
        try:
            winmm = ctypes.windll.winmm
            if want:
                if winmm.timeBeginPeriod(self._period_ms) == 0:
                    self._active = True
            else:
                winmm.timeEndPeriod(self._period_ms)
                self._active = False
        except Exception:
            if not want:
                self._active = False

    def release(self) -> None:
        self.set_active(False)


def _open_clipboard_with_retry(user32: Any, attempts: int = 5) -> bool:
    for _ in range(attempts):
        if user32.OpenClipboard(None):
            return True
        time.sleep(0.02)
    return False


def copy_text_to_clipboard(text: str) -> tuple[bool, str]:
    """Copy UTF-16 text to the Windows clipboard using stdlib ctypes."""
    if os.name != "nt":
        return False, "Clipboard is only supported on Windows."
    CF_UNICODETEXT = 13
    GMEM_MOVEABLE = 0x0002
    try:
        user32 = ctypes.windll.user32
        kernel32 = ctypes.windll.kernel32
        user32.OpenClipboard.argtypes = [ctypes.c_void_p]
        user32.OpenClipboard.restype = ctypes.c_bool
        user32.CloseClipboard.argtypes = []
        user32.CloseClipboard.restype = ctypes.c_bool
        user32.EmptyClipboard.argtypes = []
        user32.EmptyClipboard.restype = ctypes.c_bool
        user32.SetClipboardData.argtypes = [ctypes.c_uint, ctypes.c_void_p]
        user32.SetClipboardData.restype = ctypes.c_void_p
        kernel32.GlobalAlloc.argtypes = [ctypes.c_uint, ctypes.c_size_t]
        kernel32.GlobalAlloc.restype = ctypes.c_void_p
        kernel32.GlobalLock.argtypes = [ctypes.c_void_p]
        kernel32.GlobalLock.restype = ctypes.c_void_p
        kernel32.GlobalUnlock.argtypes = [ctypes.c_void_p]
        kernel32.GlobalUnlock.restype = ctypes.c_bool
        kernel32.GlobalFree.argtypes = [ctypes.c_void_p]
        kernel32.GlobalFree.restype = ctypes.c_void_p

        encoded = (text + "\0").encode("utf-16-le")
        if not _open_clipboard_with_retry(user32):
            return False, "Could not open Windows clipboard (another app may hold it)."
        hmem = None
        try:
            if not user32.EmptyClipboard():
                return False, "Could not clear Windows clipboard."
            hmem = kernel32.GlobalAlloc(GMEM_MOVEABLE, len(encoded))
            if not hmem:
                return False, "Could not allocate clipboard memory."
            locked = kernel32.GlobalLock(hmem)
            if not locked:
                return False, "Could not lock clipboard memory."
            try:
                ctypes.memmove(locked, encoded, len(encoded))
            finally:
                kernel32.GlobalUnlock(hmem)
            if not user32.SetClipboardData(CF_UNICODETEXT, hmem):
                return False, "Could not write text to Windows clipboard."
            hmem = None  # Owned by Windows after SetClipboardData succeeds.
            return True, ""
        finally:
            if hmem:
                kernel32.GlobalFree(hmem)
            user32.CloseClipboard()
    except Exception as exc:
        return False, f"Clipboard error: {type(exc).__name__}: {exc}"


def read_text_from_clipboard() -> tuple[bool, str]:
    """Read UTF-16 text from the Windows clipboard using stdlib ctypes."""
    if os.name != "nt":
        return False, "Clipboard is only supported on Windows."
    CF_UNICODETEXT = 13
    try:
        user32 = ctypes.windll.user32
        kernel32 = ctypes.windll.kernel32
        user32.OpenClipboard.argtypes = [ctypes.c_void_p]
        user32.OpenClipboard.restype = ctypes.c_bool
        user32.CloseClipboard.argtypes = []
        user32.CloseClipboard.restype = ctypes.c_bool
        user32.GetClipboardData.argtypes = [ctypes.c_uint]
        user32.GetClipboardData.restype = ctypes.c_void_p
        kernel32.GlobalLock.argtypes = [ctypes.c_void_p]
        kernel32.GlobalLock.restype = ctypes.c_void_p
        kernel32.GlobalUnlock.argtypes = [ctypes.c_void_p]
        kernel32.GlobalUnlock.restype = ctypes.c_bool

        if not _open_clipboard_with_retry(user32):
            return False, "Could not open Windows clipboard (another app may hold it)."
        try:
            handle = user32.GetClipboardData(CF_UNICODETEXT)
            if not handle:
                return False, "Clipboard is empty or does not contain text."
            locked = kernel32.GlobalLock(handle)
            if not locked:
                return False, "Could not lock clipboard text."
            try:
                value = ctypes.wstring_at(locked)
            finally:
                kernel32.GlobalUnlock(handle)
            return True, value
        finally:
            user32.CloseClipboard()
    except Exception as exc:
        return False, f"Clipboard error: {type(exc).__name__}: {exc}"


def lobby_act_label(lobby: dict[str, Any] | None, fallback: str = "Act 1") -> str:
    if not isinstance(lobby, dict):
        return fallback
    boundary = lobby.get("current_boundary")
    if boundary in ("A1-BASE", "A1-EXIT"):
        return "Act 1 Basement"
    raw_act = lobby.get("act")
    if isinstance(raw_act, int) and raw_act in INT_TO_ACT:
        return INT_TO_ACT[raw_act]
    return fallback
CAPACITIES_ORDER = [2, 3, 4, 6, 8]
ACCESS_MODES_ORDER = ["open", "password", "friends_only"]
SPEED_PRESETS = [
    {"id": "slow", "label": "Slow (0.75x)", "multiplier": 0.75},
    {"id": "normal", "label": "Default (1.0x)", "multiplier": 1.0},
    {"id": "fast", "label": "Fast (1.25x)", "multiplier": 1.25},
    {"id": "very_fast", "label": "Very Fast (1.5x)", "multiplier": 1.5},
]
DETECTION_PRESETS = [
    {"id": "relaxed", "label": "Relaxed (0.75x)", "multiplier": 0.75},
    {"id": "normal", "label": "Default (1.0x)", "multiplier": 1.0},
    {"id": "sharp", "label": "Sharp (1.25x)", "multiplier": 1.25},
]

DEFAULT_CONFIG: dict[str, Any] = {
    "player_name": getpass.getuser() or "Player",
    "server_address": "127.0.0.1:8765",
    "features": {
        "multiplayer": True,
        "stability_fixes": True,
        "emote_wheel": False,
        "force_death": True,
    },
    "modifiers": {
        "neighbor_speed": "normal",
        "second_neighbor": False,
        "detection_range": "normal",
    },
    "host": {
        "act": "Act 1",
        "capacity": 4,
        "access_mode": "open",
        "password": "hello",
        "lobby_name": "Kaffeins Co-op",
    },
}


def detect_lan_ip() -> str:
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
            sock.connect(("8.8.8.8", 80))
            ip = sock.getsockname()[0]
            if ip and not ip.startswith("127."):
                return ip
    except OSError:
        pass
    return "127.0.0.1"


def to_lua(value: Any, indent: int = 0) -> str:
    """Serialize a Python primitive/list/dict structure into a safe Lua literal."""
    if value is None:
        return "nil"
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return str(value)
    if isinstance(value, str):
        escaped = (
            value.replace("\\", "\\\\")
            .replace('"', '\\"')
            .replace("\r", "")
            .replace("\n", "\\n")
            .replace("\t", "\\t")
        )
        return f'"{escaped}"'
    pad = "  " * indent
    inner_pad = "  " * (indent + 1)
    if isinstance(value, (list, tuple)):
        if not value:
            return "{}"
        items = [f"{inner_pad}{to_lua(item, indent + 1)}" for item in value]
        return "{\n" + ",\n".join(items) + f"\n{pad}}}"
    if isinstance(value, dict):
        if not value:
            return "{}"
        entries = []
        for k in sorted(value.keys(), key=str):
            key_str = str(k)
            if key_str.isidentifier() and key_str not in {
                "and", "break", "do", "else", "elseif", "end", "false", "for",
                "function", "goto", "if", "in", "local", "nil", "not", "or",
                "repeat", "return", "then", "true", "until", "while",
            }:
                lua_key = key_str
            else:
                lua_key = f"[{to_lua(key_str)}]"
            entries.append(f"{inner_pad}{lua_key} = {to_lua(value[k], indent + 1)}")
        return "{\n" + ",\n".join(entries) + f"\n{pad}}}"
    return to_lua(str(value))


def atomic_write(path: Path, text: str, *, attempts: int = 5) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    for attempt in range(attempts):
        try:
            os.replace(tmp, path)
            break
        except PermissionError:
            # The UE4SS reader can briefly hold the file open on Windows.
            if attempt == attempts - 1:
                raise
            time.sleep(0.01)


def publish_coop_frame(path: Path, text: str) -> None:
    # Lua can briefly hold the prior mailbox open. Retry on the next poll.
    atomic_write(path, text, attempts=1)


def read_json_with_meta(
    path: Path,
    *,
    fallback_bak: bool = True,
    max_bytes: int = 262144,
    min_mtime_ns: int | None = None,
    stats: dict[str, int] | None = None,
) -> tuple[dict[str, Any] | None, Path | None, int]:
    """Read a JSON object with optional .bak fallback for Lua's rotation swap.

    Tracks read drops, backup fallbacks, and stale mtime rejections in ``stats``
    when provided.
    """
    candidates = [path]
    if fallback_bak:
        candidates.append(Path(str(path) + ".bak"))
    saw_any_candidate = False
    for idx, candidate in enumerate(candidates):
        try:
            stat = candidate.stat()
        except FileNotFoundError:
            continue
        except OSError:
            saw_any_candidate = True
            if stats is not None:
                stats["read_drops"] = stats.get("read_drops", 0) + 1
            continue
        saw_any_candidate = True
        if not 1 <= stat.st_size <= max_bytes:
            if stats is not None:
                stats["read_drops"] = stats.get("read_drops", 0) + 1
            continue
        if min_mtime_ns is not None and stat.st_mtime_ns < min_mtime_ns:
            if stats is not None:
                stats["stale_reads"] = stats.get("stale_reads", 0) + 1
            continue
        try:
            raw = candidate.read_text(encoding="utf-8")
            parsed = json.loads(raw)
        except (OSError, ValueError):
            if stats is not None:
                stats["read_drops"] = stats.get("read_drops", 0) + 1
            continue
        if not isinstance(parsed, dict):
            if stats is not None:
                stats["read_drops"] = stats.get("read_drops", 0) + 1
            continue
        if idx > 0 and stats is not None:
            stats["bak_fallbacks"] = stats.get("bak_fallbacks", 0) + 1
            LOGGER.warning("IPC read fell back to backup file=%s", candidate.name)
        return parsed, candidate, stat.st_mtime_ns
    if not saw_any_candidate:
        return None, None, 0
    return None, None, 0


def read_json(
    path: Path,
    *,
    fallback_bak: bool = True,
    max_bytes: int = 262144,
    stats: dict[str, int] | None = None,
) -> dict[str, Any] | None:
    """Read a JSON object from ``path``, tolerating ``.bak`` rotation swaps."""
    parsed, _, _ = read_json_with_meta(path, fallback_bak=fallback_bak, max_bytes=max_bytes, stats=stats)
    return parsed


def _detect_steam_root() -> Path | None:
    try:
        import winreg
        for hive, subkey, valname in (
            (winreg.HKEY_CURRENT_USER, r"Software\Valve\Steam", "SteamPath"),
            (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\WOW6432Node\Valve\Steam", "InstallPath"),
            (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Valve\Steam", "InstallPath"),
        ):
            try:
                with winreg.OpenKey(hive, subkey) as key:
                    val, _ = winreg.QueryValueEx(key, valname)
                    if isinstance(val, str) and val.strip():
                        p = Path(val.strip())
                        if p.is_dir():
                            return p
            except OSError:
                continue
    except ImportError:
        pass
    default = Path(r"C:\Program Files (x86)\Steam")
    return default if default.is_dir() else None


def find_ue4ss_mods_dir(override: Path | None = None) -> Path | None:
    if override and override.is_dir():
        return override
    # 1. Self-contained installed layout: <UE4SS>\Mods\KaffeinsTitleMenu\bridge\native_menu_bridge.py
    if len(SCRIPT_DIR.parents) >= 2 and SCRIPT_DIR.parents[1].name.lower() == "mods":
        return SCRIPT_DIR.parents[1]

    candidates: list[Path] = []
    steam_root = _detect_steam_root()
    if steam_root:
        candidates.append(steam_root / "steamapps" / "common" / "Hello Neighbor" / "HelloNeighbor" / "Binaries" / "Win64" / "ue4ss" / "Mods")
        vdf = steam_root / "steamapps" / "libraryfolders.vdf"
        if vdf.is_file():
            try:
                import re
                text = vdf.read_text(encoding="utf-8", errors="ignore")
                for m in re.finditer(r'"path"\s*"([^"]+)"', text):
                    lib = Path(m.group(1).replace("\\\\", "\\"))
                    candidates.append(lib / "steamapps" / "common" / "Hello Neighbor" / "HelloNeighbor" / "Binaries" / "Win64" / "ue4ss" / "Mods")
            except OSError:
                pass
    candidates.append(Path(r"C:\Program Files (x86)\Steam\steamapps\common\Hello Neighbor\HelloNeighbor\Binaries\Win64\ue4ss\Mods"))
    for candidate in candidates:
        if candidate.is_dir():
            return candidate
    return None


def find_steam_localconfig_vdf() -> Path | None:
    steam_root = _detect_steam_root()
    userdata = (steam_root / "userdata") if steam_root else Path(r"C:\Program Files (x86)\Steam\userdata")
    if not userdata.is_dir():
        return None
    best: Path | None = None
    best_mtime = -1.0
    for child in userdata.iterdir():
        cfg = child / "config" / "localconfig.vdf"
        if cfg.is_file():
            mtime = cfg.stat().st_mtime
            if mtime > best_mtime:
                best = cfg
                best_mtime = mtime
    return best


def read_steam_launch_options(vdf_path: Path | None) -> tuple[str, bool]:
    """Read App 521890 LaunchOptions from localconfig.vdf if present. Returns (options, found)."""
    if not vdf_path or not vdf_path.is_file():
        return "", False
    try:
        text = vdf_path.read_text(encoding="utf-8", errors="ignore")
    except OSError:
        return "", False
    import re
    app_match = re.search(r'"521890"\s*\{([^{}]*(?:\{[^{}]*\}[^{}]*)*)\}', text)
    if not app_match:
        return "", True
    block = app_match.group(1)
    opt_match = re.search(r'"LaunchOptions"\s*"((?:\\.|[^"\\])*)"', block)
    if not opt_match:
        return "", True
    raw = opt_match.group(1).replace('\\"', '"').replace("\\\\", "\\")
    return raw, True


def write_steam_launch_options(vdf_path: Path, new_options: str) -> tuple[bool, str]:
    """Safely update App 521890 LaunchOptions in localconfig.vdf with a .kaffeins.bak backup."""
    if not vdf_path.is_file():
        return False, "Steam localconfig.vdf not found."
    try:
        text = vdf_path.read_text(encoding="utf-8")
    except OSError as exc:
        return False, f"Could not read localconfig.vdf: {exc}"

    backup = vdf_path.with_suffix(".vdf.kaffeins.bak")
    if not backup.exists():
        try:
            backup.write_text(text, encoding="utf-8")
        except OSError as exc:
            return False, f"Could not write backup: {exc}"

    import re
    escaped = new_options.replace("\\", "\\\\").replace('"', '\\"')
    app_match = re.search(r'("521890"\s*\{)([^{}]*(?:\{[^{}]*\}[^{}]*)*)(\})', text)
    if not app_match:
        return False, "App 521890 section not found in localconfig.vdf. Paste the prepared line in Steam Properties."

    block = app_match.group(2)
    if re.search(r'"LaunchOptions"\s*"(?:\\.|[^"\\])*"', block):
        new_block = re.sub(
            r'("LaunchOptions"\s*)"(?:\\.|[^"\\])*"',
            lambda m: f'{m.group(1)}"{escaped}"',
            block,
            count=1,
        )
    else:
        new_block = f'\n\t\t\t\t\t\t"LaunchOptions"\t\t"{escaped}"' + block

    updated = text[: app_match.start(2)] + new_block + text[app_match.end(2) :]
    try:
        atomic_write(vdf_path, updated)
    except OSError as exc:
        return False, f"Could not write localconfig.vdf: {exc}"
    return True, "Updated Steam LaunchOptions (backup saved)."


def http_json(method: str, url: str, payload: dict[str, Any] | None = None, timeout: float = 2.5) -> tuple[int, dict[str, Any]]:
    data = None
    headers = {"Accept": "application/json"}
    if payload is not None:
        data = json.dumps(payload).encode("utf-8")
        headers["Content-Type"] = "application/json"
    req = urlrequest.Request(url, data=data, headers=headers, method=method)
    try:
        with urlrequest.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
            return resp.status, json.loads(raw) if raw else {}
    except urlerror.HTTPError as exc:
        LOGGER.warning("Lobby request failed method=%s status=%s", method, exc.code)
        raw = exc.read().decode("utf-8", errors="replace")
        try:
            parsed = json.loads(raw)
        except ValueError:
            parsed = {"error": raw or str(exc)}
        return exc.code, parsed
    except Exception as exc:
        log_failure(f"lobby request {method}", exc)
        return 0, {"error": str(exc)}


@dataclass
class ActiveSession:
    server_url: str
    lobby_id: str
    token: str
    player_name: str
    role: str  # "host" or "guest"
    ready: bool = False
    lobby_data: dict[str, Any] | None = None
    launched: bool = False


class EmoteAudio:
    """Local or nearest dancer wins. Never open a path supplied by a peer."""
    tracks = ("", "billy_bounce.wav", "she_buggin.wav")

    def __init__(self, runtime, play=None, volume=None):
        self.path = runtime / "emote.txt"
        self.play = play or self._play
        self.volume = volume or self._volume
        self.current = self.gain = 0
        self.started = time.time()
        self.next_poll = 0

    @staticmethod
    def _command(command):
        if ctypes.windll.winmm.mciSendStringW(command, None, 0, None):
            raise OSError("Emote playback failed")

    def _volume(self, gain):
        self._command(f"setaudio kpemote volume to {gain * 10}")

    def _play(self, track):
        if self.current:
            self._command("close kpemote")
        if track:
            path = Path(__file__).parent / "emotes" / track
            self._command(f'open "{path.resolve()}" type mpegvideo alias kpemote')
            self.volume(self.gain)
            self._command("play kpemote repeat")

    def select(self, slot, gain=100):
        try:
            if self.current != slot:
                self.gain = gain
                self.play(self.tracks[slot])
                self.current = slot
            elif slot and gain != self.gain:
                self.volume(gain)
                self.gain = gain
        except (ImportError, RuntimeError, OSError, AttributeError):
            if sys.platform == "win32":
                ctypes.windll.winmm.mciSendStringW("close kpemote", None, 0, None)
            self.current = 0
            self.next_poll = time.monotonic() + 5
            LOGGER.warning("Emote audio unavailable")

    def poll(self, now):
        if now < self.next_poll:
            return
        self.next_poll = now + 0.1
        slot, gain = 0, 100
        try:
            with self.path.open("rb") as stream:
                stat = os.fstat(stream.fileno())
                if stat.st_mtime >= self.started and time.time() - stat.st_mtime < 1.5:
                    data = stream.read(6)
                    if not data:
                        return  # Lua is replacing the heartbeat.
                    key, sep, level = data.partition(b":")
                    gain = int(level) if sep and level.isdigit() else (0 if sep else 100)
                    if 0 < gain <= 100:
                        slot = {b"1": 1, b"2": 2}.get(key, 0)
        except OSError:
            pass
        self.select(slot, gain)


class CampaignSlots:
    """Keep campaign autosaves out of a disposable co-op world.

    Existing slots are opened read-only, with no sharing. Only brand-new
    placeholders get delete-on-close. Windows releases both on process exit.
    """
    def __init__(self, directory: Path):
        self.directory = directory
        self.handles = []
        self.token = ""

    def protect(self, token: str) -> None:
        if self.handles:
            self.token = token
            return
        from ctypes import wintypes as wt
        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        create = kernel.CreateFileW
        create.argtypes = [wt.LPCWSTR, wt.DWORD, wt.DWORD, wt.LPVOID, wt.DWORD, wt.DWORD, wt.HANDLE]
        create.restype = wt.HANDLE
        self._close = kernel.CloseHandle
        self._close.argtypes = [wt.HANDLE]
        self._close.restype = wt.BOOL
        self.directory.mkdir(parents=True, exist_ok=True)
        invalid = ctypes.c_void_p(-1).value
        try:
            for index in (1, 2, 3):
                path = str(self.directory / f"slot{index}.sav")
                handle = create(path, 0x80000000, 0, None, 3, 0x80, None)  # OPEN_EXISTING
                if handle == invalid and ctypes.get_last_error() == 2:
                    # CREATE_NEW cannot replace a save created in the meantime.
                    handle = create(path, 0x80010000, 0, None, 1, 0x04000100, None)
                if handle == invalid:
                    raise ctypes.WinError(ctypes.get_last_error())
                self.handles.append(handle)
            self.token = token
            LOGGER.info("Co-op campaign slots protected")
        except OSError:
            self.release()
            raise

    def release(self) -> None:
        if self.handles:
            while self.handles:
                self._close(self.handles.pop())
            self.token = ""
            LOGGER.info("Campaign slots released")


class NativeMenuBridge:
    def __init__(
        self,
        runtime_dir: Path,
        *,
        mods_dir: Path | None = None,
        vdf_path: Path | None = None,
        port: int = lobby_server.DEFAULT_PORT,
    ) -> None:
        self.runtime_dir = runtime_dir
        self.campaign_slots = None
        self.emote_audio = EmoteAudio(runtime_dir)
        self.runtime_dir.mkdir(parents=True, exist_ok=True)
        for stale in self.runtime_dir.glob("steam-password-*-*.tmp"):
            try:
                token = stale.stem.removeprefix("steam-password-").split("-")
                if len(token) == 2 and all(part.isascii() and part.isdecimal() for part in token):
                    if time.time() - stale.stat().st_mtime > 300:
                        stale.unlink(missing_ok=True)
            except OSError:
                pass
        self.config_path = self.runtime_dir / "kaffeins_config.json"
        self.command_path = self.runtime_dir / "command.json"
        self.state_json_path = self.runtime_dir / "state.json"
        self.state_lua_path = self.runtime_dir / "state.lua"

        self.mods_dir = find_ue4ss_mods_dir(mods_dir)
        self.vdf_path = vdf_path if vdf_path is not None else find_steam_localconfig_vdf()
        self.port = port
        self.lan_ip = detect_lan_ip()

        self.config = self._load_config()
        self.last_command_id = 0
        self.started_ns = time.time_ns()
        self.status_message = "Ready."
        self.diagnostics_summary = "Not run yet. Select Run Diagnostics to scan build and crashes."
        self.last_export_path = ""
        self.lobbies: list[dict[str, Any]] = []
        self.session: ActiveSession | None = None
        self.launch_seq = 0
        self.steam_target = ""
        self.coop = None
        self.steam_link = None
        self.steam_match = None
        self.steam_access = OPEN
        self.steam_password = b""
        self.steam_friends = []
        self.steam_coop = False
        self.coop_disconnect_reason = ""
        self.coop_disconnect_message = ""
        self.coop_disconnect_seq = 0
        self._last_barrier_tp_key: tuple[str, int] | None = None
        self.state_seq = 0
        self.ipc_stats: dict[str, int] = {
            "read_drops": 0,
            "bak_fallbacks": 0,
            "stale_reads": 0,
        }
        self.launch_command: dict[str, Any] | None = None
        self.gather_state: dict[str, Any] | None = None
        self.teleport_seq = 0
        self.teleport_command: dict[str, Any] | None = None

        self._embedded_server: lobby_server.LobbyHttpServer | None = None
        self._server_thread: threading.Thread | None = None
        self._last_poll = 0.0
        self._state_failures = {}

    def _load_config(self) -> dict[str, Any]:
        merged = json.loads(json.dumps(DEFAULT_CONFIG))
        loaded = read_json(self.config_path, fallback_bak=True)
        if isinstance(loaded, dict):
            for key in ("player_name", "server_address"):
                if isinstance(loaded.get(key), str) and loaded[key].strip():
                    merged[key] = loaded[key].strip()
            for section in ("features", "modifiers", "host"):
                if isinstance(loaded.get(section), dict):
                    merged[section].update(loaded[section])
        return merged

    def _save_config(self) -> None:
        atomic_write(self.config_path, json.dumps(self.config, indent=2))

    def _ensure_embedded_server(self) -> tuple[bool, str]:
        if self._embedded_server is not None:
            return True, f"127.0.0.1:{self.port}"
        # Check if a Kaffeins server is already running on this port
        status, body = http_json("GET", f"http://127.0.0.1:{self.port}/api/health", timeout=0.6)
        if status == 200 and body.get("ok"):
            return True, f"127.0.0.1:{self.port}"
        try:
            srv = lobby_server.create_server("0.0.0.0", self.port)
        except OSError as exc:
            return False, f"Could not start local lobby server on port {self.port}: {exc}"
        thread = threading.Thread(target=srv.serve_forever, daemon=True, name="KaffeinsLobbyServer")
        thread.start()
        self._embedded_server = srv
        self._server_thread = thread
        return True, f"127.0.0.1:{self.port}"

    def stop_embedded_server(self) -> None:
        if self._embedded_server is not None:
            try:
                self._embedded_server.shutdown()
                self._embedded_server.server_close()
            except OSError:
                pass
            self._embedded_server = None
            self._server_thread = None

    def scan_ue4ss_mods(self) -> list[dict[str, Any]]:
        mods: list[dict[str, Any]] = []
        if not self.mods_dir or not self.mods_dir.is_dir():
            return mods
        for entry in sorted(self.mods_dir.iterdir(), key=lambda p: p.name.lower()):
            if not entry.is_dir():
                continue
            scripts_dir = entry / "Scripts"
            if not scripts_dir.is_dir():
                continue
            enabled = (entry / "enabled.txt").is_file()
            is_core = entry.name.lower() == "kaffeinstitlemenu"
            mods.append({
                "id": entry.name,
                "name": entry.name,
                "enabled": enabled,
                "core": is_core,
            })
        return mods

    def inspect_startup_patch(self) -> dict[str, Any]:
        env_info = stability.compatibility_environment()
        current_opts, vdf_found = read_steam_launch_options(self.vdf_path)
        info = patch_install.inspect_options(current_opts)
        return {
            "state": info["state"],
            "installed": vdf_found and info["state"] in {"configured", "configured_with_args"},
            "kind": info["kind"],
            "message": info["message"],
            "can_prepare": bool(info["can_prepare"]),
            "can_remove": bool(info["can_remove"]),
            "vdf_found": vdf_found,
            "env_active": bool(env_info.get("matches_recommended")),
            "recommended_option": patch_install.LAUNCH_OPTIONS,
        }

    def _speed_preset(self) -> dict[str, Any]:
        cur = self.config["modifiers"].get("neighbor_speed", "normal")
        for preset in SPEED_PRESETS:
            if preset["id"] == cur:
                return preset
        return SPEED_PRESETS[1]

    def _detection_preset(self) -> dict[str, Any]:
        cur = self.config["modifiers"].get("detection_range", "normal")
        for preset in DETECTION_PRESETS:
            if preset["id"] == cur:
                return preset
        return DETECTION_PRESETS[1]

    def _server_base_url(self) -> str:
        addr = str(self.config.get("server_address") or f"127.0.0.1:{self.port}").strip()
        if not addr.startswith("http://") and not addr.startswith("https://"):
            addr = "http://" + addr
        return addr.rstrip("/")

    def _steam_travel(self, hosting: bool) -> None:
        self.launch_command = None
        local_id = active_steam_id()
        if not self.config["features"].get("multiplayer", True):
            self.status_message = "Enable Multiplayer first."
        elif self.session or self._embedded_server:
            self.status_message = "Leave the LAN lobby and restart the game before Steam play."
        elif not local_id:
            self.status_message = "Sign into Steam and launch Hello Neighbor through Steam."
        elif not hosting and not valid_steam_id(self.steam_target):
            self.status_message = "Enter the host's 17-digit Steam ID."
        elif not hosting and self.steam_target == local_id:
            self.status_message = "Enter another player's Steam ID."
        else:
            act = self.config["host"].get("act")
            if hosting and (not isinstance(act, str) or act not in STEAM_MAPS):
                self.status_message = "Choose a valid starting act."
                return
            self.launch_seq += 1
            self.launch_command = {
                "seq": self.launch_seq, "transport": "steam",
                "role": "host" if hosting else "guest", "expires": int(time.time()) + 8,
            }
            if hosting:
                self.launch_command.update(map=STEAM_MAPS[act], options="listen")
                self.status_message = f"Starting {act} on Steam..."
            else:
                self.launch_command["url"] = f"steam.{self.steam_target}:7777"
                self.status_message = "Connecting via Steam... If returned to title, check the host and retry."

    def _coop_peers_view(self) -> list[dict[str, Any]]:
        session = self.coop
        if session is None:
            return []
        me = getattr(getattr(session, "io", None), "me", "")
        summary_fn = getattr(session, "peers_summary", None)
        if callable(summary_fn):
            try:
                raw_summary = summary_fn()
            except Exception:
                raw_summary = None
            if isinstance(raw_summary, list):
                peers: list[dict[str, Any]] = []
                for idx, entry in enumerate(raw_summary, 1):
                    if not isinstance(entry, dict):
                        continue
                    pid = str(entry.get("id") or "")
                    if not pid or pid == me or entry.get("is_host") is True:
                        continue
                    label = str(entry.get("label") or f"Guest {idx}").strip()[:44] or f"Guest {idx}"
                    peers.append({
                        "id": pid,
                        "label": label,
                        "is_host": False,
                        "rtt_ms": entry.get("rtt_ms"),
                        "cut": bool(entry.get("cut", False)),
                    })
                return peers
        raw_peers = list(getattr(session, "last", {}).keys())
        if not raw_peers:
            world = getattr(session, "world", None)
            players = getattr(world, "players", {}) if world is not None else {}
            if isinstance(players, dict):
                raw_peers = [p for p in players.keys() if p != me]
        peers = []
        label_fn = getattr(getattr(session, "io", None), "peer_label", None)
        for idx, peer in enumerate(sorted(set(raw_peers)), 1):
            if peer == me:
                continue
            label = label_fn(peer) if callable(label_fn) else f"Guest {idx}"
            if not isinstance(label, str) or not label.strip():
                label = f"Guest {idx}"
            peers.append({"id": str(peer), "label": label.strip()[:44], "is_host": False})
        return peers

    def _merged_ipc_stats(self) -> dict[str, Any]:
        stats: dict[str, Any] = dict(self.ipc_stats)
        session = self.coop
        stats_fn = getattr(session, "ipc_stats", None) if session is not None else None
        if callable(stats_fn):
            try:
                coop_stats = stats_fn()
            except Exception:
                coop_stats = None
            if isinstance(coop_stats, dict):
                stats["coop"] = dict(coop_stats)
        return stats

    def _unpack_coop_result(self, result: Any, ok_default: str, fail_default: str) -> tuple[bool, str]:
        if isinstance(result, tuple) and len(result) >= 2:
            ok = bool(result[0])
            msg = str(result[1] or "").strip()
            return ok, msg or (ok_default if ok else fail_default)
        ok = bool(result)
        return ok, ok_default if ok else fail_default

    def _coop_state_view(self) -> dict[str, Any]:
        session = self.coop
        if session is None:
            return {"active": False, "is_host": False, "peers": []}
        is_host = not bool(getattr(session, "host", ""))
        world = getattr(session, "world", None)
        view = getattr(session, "view", None) or {}
        cur_map = (getattr(world, "map", "") if world is not None else "") or str(view.get("map") or "")
        cur_epoch = (getattr(world, "epoch", 0) if world is not None else 0)
        return {
            "active": True,
            "is_host": is_host,
            "peers": self._coop_peers_view(),
            "map": cur_map,
            "epoch": int(cur_epoch) if isinstance(cur_epoch, int) else 0,
        }

    def _clear_coop_notice(self) -> None:
        self.coop_disconnect_reason = ""
        self.coop_disconnect_message = ""
        self._last_barrier_tp_key = None

    def _map_display_label(self, map_name: str, fallback: str = "") -> str:
        for label, path in STEAM_MAPS.items():
            if path.rsplit("/", 1)[-1] == map_name:
                return label
        for label, leaf in ACT_TO_MAP.items():
            if leaf == map_name:
                return label
        if map_name:
            return map_name.replace("_", " ")
        return fallback or "Next Area"

    def _current_coop_barrier(self) -> dict[str, Any] | None:
        session = self.coop
        if session is None:
            return None
        if getattr(session, "host", ""):
            view = getattr(session, "view", None)
            barrier = view.get("barrier") if isinstance(view, dict) else None
        else:
            world = getattr(session, "world", None)
            barrier = getattr(world, "barrier", None) if world is not None else None
        return barrier if isinstance(barrier, dict) else None

    def _project_coop_barrier(self) -> bool:
        session = self.coop
        if session is None:
            return False
        barrier = self._current_coop_barrier()
        if not barrier:
            changed = self.gather_state is not None
            self.gather_state = None
            return changed
        state = str(barrier.get("state") or "")
        target_map = str(barrier.get("target_map") or "")
        boundary_id = str(barrier.get("boundary_id") or "")
        transition_id = str(barrier.get("transition_id") or "")
        epoch = int(barrier.get("epoch") or 0)
        label = self._map_display_label(target_map, boundary_id or "NEXT AREA")
        if state == "waiting":
            participants = barrier.get("participants") if isinstance(barrier.get("participants"), list) else []
            ready = barrier.get("ready") if isinstance(barrier.get("ready"), list) else []
            new_gather = {
                "active": {
                    "zone_id": transition_id or target_map,
                    "label": label,
                    "map_name": target_map,
                    "boundary_id": boundary_id,
                    "present_count": len(ready),
                    "total_required": max(1, len(participants)),
                }
            }
            changed = self.gather_state != new_gather
            self.gather_state = new_gather
            return changed
        changed = self.gather_state is not None
        self.gather_state = None
        if state == "proceeding" and target_map:
            full_map = coop_sync.MAPS.get(target_map, "")
            if not full_map:
                for path in STEAM_MAPS.values():
                    if path.rsplit("/", 1)[-1] == target_map:
                        full_map = path
                        break
            me = getattr(getattr(session, "io", None), "me", "")
            delayed = barrier.get("delayed") if isinstance(barrier.get("delayed"), list) else []
            tp_key = (transition_id or target_map, epoch)
            if full_map and me not in delayed and tp_key != self._last_barrier_tp_key:
                cur_map = (
                    str((getattr(session, "view", None) or {}).get("map") or "")
                    if getattr(session, "host", "")
                    else str(getattr(getattr(session, "world", None), "map", "") or "")
                )
                if cur_map != target_map:
                    self._last_barrier_tp_key = tp_key
                    self.teleport_seq += 1
                    self.teleport_command = {
                        "seq": self.teleport_seq,
                        "zone_id": transition_id,
                        "label": label,
                        "map": full_map,
                        "boundary_id": boundary_id,
                        "role": "local",
                        "host_ip": "",
                    }
                    self.status_message = f"All players ready! Teleporting to {label}..."
                    LOGGER.info("Co-op barrier teleport queued map=%s boundary=%s epoch=%d",
                                target_map, boundary_id, epoch)
                    return True
        return changed

    def stop_coop(self, status, *, reason: str = ""):
        if not reason and self.coop is not None:
            reason = str(getattr(self.coop, "disconnect_reason", "") or getattr(self.coop, "goodbye_reason", "") or "")
        close_reason = reason
        if not close_reason and self.coop is not None and not getattr(self.coop, "host", ""):
            close_reason = "host_left"
        LOGGER.info("Co-op stopping reason=%s status=%s had_coop=%s steam_coop=%s",
                    reason or "manual", status, self.coop is not None, self.steam_coop)
        if self.coop:
            try:
                self.coop.close(reason=close_reason or None)
            except TypeError:
                self.coop.close()
            self.coop = None
        if self.steam_coop:
            self.steam_coop = False
            self.steam_match.leave_current()
            self.steam_match.status = status
        if self.steam_link and self.steam_match:
            self.steam_link.host = ""
            self.steam_link.allow_peer = self.steam_match.admitted
        self.steam_password = b""
        self.launch_command = None
        self.gather_state = None
        self.teleport_command = None
        self._last_barrier_tp_key = None
        self.status_message = status
        if reason:
            self.coop_disconnect_reason = reason
            self.coop_disconnect_message = status
            self.coop_disconnect_seq += 1

    def _steam_dll_path(self):
        if not self.mods_dir or len(self.mods_dir.parents) < 5:
            raise RuntimeError("Steam game installation unavailable")
        return (self.mods_dir.parents[4]
                / "Engine/Binaries/ThirdParty/Steamworks/Steamv139/Win64/steam_api64.dll")

    def _open_steam_match(self):
        if not self.config["features"].get("multiplayer", True):
            self.status_message = "Enable Multiplayer first."
            return None
        if self.steam_match:
            return self.steam_match
        if self.session or self.coop:
            self.status_message = "Leave the current session first."
            return None
        link = None
        try:
            link = SteamPackets(self._steam_dll_path(), "")
            match = link.lobby_api()
            link.allow_peer = match.admitted
        except (OSError, RuntimeError, AttributeError) as exc:
            if link:
                link.close()
            log_failure("steam_match_init", exc)
            self.status_message = "Steam matchmaking unavailable. Launch the game through an online Steam client."
            return None
        self.steam_link, self.steam_match = link, match
        return match

    def _steam_match_command(self, action, payload):
        if action == "steam_match_access":
            modes = (OPEN, PASSWORD, FRIENDS)
            self.steam_access = modes[(modes.index(self.steam_access) + 1) % len(modes)]
            self.steam_password = b""
            LOGGER.info("Steam match access mode changed access=%s", self.steam_access)
            return
        if action == "steam_match_password":
            slot = payload.get("slot")
            if not isinstance(slot, str) or not slot.isascii() or not slot.isdecimal() or len(slot) > 16:
                LOGGER.warning("Steam match password ignored reason=invalid_slot")
                return
            secret_path = self.runtime_dir / f"steam-password-{os.getpid()}-{slot}.tmp"
            try:
                with secret_path.open("rb") as file:
                    secret = file.read(MAX_PASSWORD + 1)
            finally:
                secret_path.unlink(missing_ok=True)
            if len(secret) <= MAX_PASSWORD:
                self.steam_password = secret
                LOGGER.info("Steam match password updated set=%s length=%d", bool(secret), len(secret))
                if self.steam_match:
                    self.steam_match.status = "Password entered." if secret else "Password cleared."
            else:
                LOGGER.warning("Steam match password rejected reason=too_long max_bytes=%d", MAX_PASSWORD)
                if self.steam_match:
                    self.steam_match.status = "Use a password of at most 128 UTF-8 bytes."
            return
        if action == "steam_match_leave":
            if self.steam_coop:
                self.stop_coop("Left the Steam lobby.")
                return
            if self.steam_match:
                self.steam_match.leave_current()
                self.steam_match.status = "Left the Steam lobby."
            self.launch_command = None
            self.steam_password = b""
            return
        match = self._open_steam_match()
        if not match:
            return
        if action == "steam_match_open":
            if not match.lobby and not match.pending:
                match.status = "Choose Host or Find Steam lobbies."
        elif action == "steam_match_invite_received":
            lobby_id = payload.get("id")
            if valid_lobby(lobby_id) and not match.lobby:
                match.invite_request = lobby_id
                match.status = "Steam invitation available."
        elif action == "steam_match_refresh":
            match.begin_search()
        elif action == "steam_match_host":
            host = self.config["host"]
            if self.steam_access == PASSWORD and not self.steam_password:
                match.status = "Enter a lobby password first."
                return
            match.begin_host(str(host.get("lobby_name", "")), host["act"], self.steam_access, host["capacity"])
        elif action == "steam_match_join":
            if not match.lobby and not match.pending:
                self.steam_password = b""
            match.begin_join(payload.get("id"))
        elif action == "steam_match_friends":
            self.steam_friends = list(match.friends())
        elif action == "steam_match_invite":
            match.status = "Steam invite sent." if match.send_invite(payload.get("id")) else "Steam could not invite this friend."
        elif action == "steam_match_play":
            view = match.current()
            if not view:
                match.status = "Join or create a Steam lobby first."
                return
            hosting = view["host"] == match.me
            if not hosting and not view["ready"]:
                match.status = "Wait for the host to load the act."
                return
            if hosting and view["ready"]:
                return
            if view["access"] in (OPEN, FRIENDS, PASSWORD):
                if self.coop:
                    return
                host = "" if hosting else view["host"]
                def guest_accept(peer):
                    return (peer == host and match.lobby
                            and str(match.get_owner(match.lobby)) == host and match.member(host)
                            and (view["access"] != FRIENDS or match.is_friend(host)))
                admit = match.admitted if hosting else guest_accept
                gate = None
                if view["access"] == PASSWORD:
                    if not self.steam_password:
                        match.status = "Enter the lobby password first."
                        return
                    try:
                        if hosting:
                            context, cert = new_server_context()
                            if not match.set_data(match.lobby, b"kp_tls", cert):
                                raise RuntimeError("Could not publish lobby certificate")
                        else:
                            context = client_context(match.get_data(match.lobby, b"kp_tls"))
                        gate = PasswordGate(self.steam_link, context, self.steam_password, host=host)
                    except (ImportError, OSError, RuntimeError, ValueError) as exc:
                        log_failure("steam_password_channel", exc)
                        match.status = "The secure password channel is unavailable."
                        return
                    self.steam_password = b""
                self.steam_link.host = host
                self.steam_link.allow_peer = admit
                self.coop = coop_sync.Session(self.steam_link, host, self.runtime_dir, publish_coop_frame, to_lua,
                                              keep_transport=True, admit=admit, password_gate=gate)
                self.steam_coop = True
                self._clear_coop_notice()
                if hosting:
                    self.launch_seq += 1
                    self.launch_command = dict(seq=self.launch_seq, transport="coop", role="host",
                                               expires=int(time.time()) + 8, token=self.coop.token,
                                               map=STEAM_MAPS[view["act"]])
                    self.coop.sent_map = True
                    match.status = "Loading the selected act..."
                else:
                    match.status = "Waiting for the Steam host to admit you..."
                return
            match.status = "Unsupported Steam lobby mode."

    def start_coop(self, hosting):
        if self.coop or self.steam_match and (self.steam_match.lobby or self.steam_match.pending):
            self.status_message = "Stop the current co-op session first."
            return
        self._steam_travel(hosting)
        if not self.launch_command:
            return
        launch, self.launch_command = self.launch_command, None
        if not self.mods_dir:
            self.status_message = "Co-op requires an installed Steam game."
            return
        host = "" if hosting else self.steam_target
        try:
            packets = self.steam_link or SteamPackets(self._steam_dll_path(), host)
            if packets.me != active_steam_id():
                if packets is not self.steam_link:
                    packets.close()
                raise RuntimeError("Account mismatch")
        except (OSError, RuntimeError, AttributeError) as exc:
            log_failure("coop_start", exc)
            self.status_message = "Steam networking unavailable. Restart through Steam."
            return
        LOGGER.info("Co-op session starting role=%s host=%s me=%s", "host" if hosting else "guest", host or packets.me, packets.me)
        packets.host = host
        packets.allow_peer = lambda peer: peer == host if host else coop_sync.steam_id(peer)
        self.coop = coop_sync.Session(packets, host, self.runtime_dir, publish_coop_frame, to_lua,
                                      keep_transport=packets is self.steam_link)
        self._clear_coop_notice()
        if hosting:
            self.launch_command = dict(launch, transport="coop", token=self.coop.token)
            self.coop.sent_map = True
        else:
            self.status_message = "Waiting for the host's world and intro..."

    def poll_coop(self):
        session = self.coop
        try:
            session.tick()
        except PasswordRejected as exc:
            log_failure("steam_password_rejected", exc)
            self.stop_coop("Steam lobby rejected the password. Rejoin to try again.")
            self.publish_state()
            return
        except (OSError, TimeoutError, ValueError) as exc:
            reason = str(getattr(exc, "reason", "") or getattr(session, "disconnect_reason", "") or getattr(session, "goodbye_reason", "") or "")
            exc_text = str(exc).lower()
            if not reason:
                if "host_left" in exc_text or "host left" in exc_text:
                    reason = "host_left"
                elif "kicked" in exc_text:
                    reason = "kicked"
            if getattr(session, "host", "") and reason == "admit_revoked":
                reason = "host_left"
            if reason in ("host_left", "kicked"):
                LOGGER.info("Co-op ended reason=%s", reason)
            else:
                log_failure("coop_tick", exc)
            if reason == "host_left":
                self.stop_coop("Host left the game. Returned to menu.", reason="host_left")
            elif reason == "kicked":
                self.stop_coop("You were kicked by the host.", reason="kicked")
            else:
                self.stop_coop("Co-op connection lost. Returning to the menu.",
                               reason=reason or ("connection_lost" if getattr(session, "host", "") else ""))
            self.publish_state()
            return
        goodbye_reason = str(getattr(session, "disconnect_reason", "") or getattr(session, "goodbye_reason", "") or "")
        if goodbye_reason in ("host_left", "kicked"):
            msg = "Host left the game. Returned to menu." if goodbye_reason == "host_left" else "You were kicked by the host."
            self.stop_coop(msg, reason=goodbye_reason)
            self.publish_state()
            return
        now = time.monotonic()
        if self.steam_coop and now >= session.next_lobby_check:
            session.next_lobby_check = now + 0.2
            view = self.steam_match.current()
            if not view:
                self.stop_coop("Steam lobby closed.", reason="host_left" if session.host else "")
                self.publish_state()
                return
            if not session.host and session.world.map and not view["ready"] and self.steam_match.set_ready(True):
                self.steam_match.status = "The act is ready for authorized Steam guests."
        if self._project_coop_barrier():
            self.publish_state()
        pop_sfx = getattr(session, "pop_sfx", None)
        if callable(pop_sfx):
            sfx_items = pop_sfx()
            if isinstance(sfx_items, (list, tuple)):
                for sfx_name in sfx_items:
                    self._play_weapon_sfx(str(sfx_name))
        if session.host and session.view and not session.sent_map:
            if session.view["players"][session.host]["cut"]:
                return
            session.sent_map = True
            self.launch_seq += 1
            self.launch_command = dict(seq=self.launch_seq, transport="coop", role="guest",
                                       token=session.token, expires=int(time.time())+8,
                                       map=coop_sync.MAPS[session.view["map"]])
            self.status_message = "Loading the host's act..."
            if self.steam_coop:
                self.steam_match.status = self.status_message
            self.publish_state()

    def _play_weapon_sfx(self, name: str = "pump_shotgun") -> bool:
        if name not in ("pump_shotgun",):
            return False
        wav_path = SCRIPT_DIR / "weapons" / f"{name}.wav"
        if wav_path.is_file() and os.name == "nt":
            try:
                import winsound
                winsound.PlaySound(str(wav_path), winsound.SND_FILENAME | winsound.SND_ASYNC)
                return True
            except Exception as exc:
                LOGGER.warning("Shotgun audio playback failed name=%s error=%s", name, exc)
                return False
        LOGGER.warning("Weapon audio unavailable path=%s", wav_path)
        return False

    def handle_command(self, action: str, payload: dict[str, Any]) -> None:
        if action == "toggle_feature":
            fid = str(payload.get("id", ""))
            if fid in self.config["features"]:
                self.config["features"][fid] = not bool(self.config["features"][fid])
                self._save_config()
                state_txt = "ON" if self.config["features"][fid] else "OFF"
                self.status_message = f"{fid.replace('_', ' ').title()} set to {state_txt}."
            else:
                self.status_message = f"Unknown feature: {fid}"

        elif action == "toggle_modifier":
            mid = str(payload.get("id", ""))
            if mid == "second_neighbor":
                self.config["modifiers"]["second_neighbor"] = not bool(
                    self.config["modifiers"].get("second_neighbor")
                )
                self._save_config()
                on = self.config["modifiers"]["second_neighbor"]
                LOGGER.info("Modifier updated id=second_neighbor enabled=%s", on)
                self.status_message = (
                    "Second Neighbor ON (suspends automatically during story cutscenes)."
                    if on
                    else "Second Neighbor OFF."
                )
            elif mid == "neighbor_speed":
                ids = [p["id"] for p in SPEED_PRESETS]
                cur = self.config["modifiers"].get("neighbor_speed", "normal")
                nxt = ids[(ids.index(cur) + 1) % len(ids)] if cur in ids else "normal"
                self.config["modifiers"]["neighbor_speed"] = nxt
                self._save_config()
                LOGGER.info("Modifier updated id=neighbor_speed value=%s", nxt)
                self.status_message = f"Neighbor Speed: {self._speed_preset()['label']}."
            elif mid == "detection_range":
                ids = [p["id"] for p in DETECTION_PRESETS]
                cur = self.config["modifiers"].get("detection_range", "normal")
                nxt = ids[(ids.index(cur) + 1) % len(ids)] if cur in ids else "normal"
                self.config["modifiers"]["detection_range"] = nxt
                self._save_config()
                LOGGER.info("Modifier updated id=detection_range value=%s", nxt)
                self.status_message = f"Detection Range: {self._detection_preset()['label']}."

        elif action == "reset_defaults":
            self.config["features"] = dict(DEFAULT_CONFIG["features"])
            self.config["modifiers"] = dict(DEFAULT_CONFIG["modifiers"])
            self._save_config()
            self.status_message = "Reset all mod toggles and modifiers to defaults."

        elif action == "toggle_ue4ss_mod":
            mod_id = str(payload.get("id", ""))
            if not self.mods_dir:
                self.status_message = "UE4SS Mods folder not detected."
                return
            if mod_id.lower() == "kaffeinstitlemenu":
                self.status_message = "KaffeinsTitleMenu is the active menu loader and stays enabled."
                return
            mod_dir = self.mods_dir / mod_id
            if not mod_dir.is_dir():
                self.status_message = f"Mod folder not found: {mod_id}"
                return
            flag = mod_dir / "enabled.txt"
            if flag.is_file():
                flag.unlink()
                self.status_message = f"Disabled {mod_id} (applies on next restart)."
            else:
                flag.write_text("", encoding="utf-8")
                self.status_message = f"Enabled {mod_id} (applies on next restart)."

        elif action == "install_startup_patch":
            current_opts, vdf_found = read_steam_launch_options(self.vdf_path)
            try:
                prepared = patch_install.prepare_safe(current_opts)
            except ValueError as exc:
                self.status_message = f"Patch blocked: {exc}"
                return
            if vdf_found and self.vdf_path:
                ok, msg = write_steam_launch_options(self.vdf_path, prepared)
                self.status_message = f"Steam Startup Patch installed. {msg}" if ok else msg
            else:
                self.status_message = f"Prepared launch option (Steam VDF not found): {prepared}"

        elif action == "remove_startup_patch":
            current_opts, vdf_found = read_steam_launch_options(self.vdf_path)
            try:
                restored = patch_install.remove_safe(current_opts)
            except ValueError as exc:
                self.status_message = f"Remove blocked: {exc}"
                return
            if vdf_found and self.vdf_path:
                ok, msg = write_steam_launch_options(self.vdf_path, restored)
                self.status_message = f"Steam Startup Patch removed. {msg}" if ok else msg
            else:
                self.status_message = "Steam localconfig.vdf not found."

        elif action == "run_diagnostics":
            try:
                report = stability.collect(check_network=False, verbose=True)
                build = report["steam"]["build_id"] or "unknown"
                crashes = report["crash_reports"]["total"]
                env_ok = report["startup_compatibility"]["inherited_status"] == "matches_workaround"
                atomic_write(self.state_json_path.parent / "crash-report.txt", stability.format_report(report) + "\n")
                self.diagnostics_summary = (
                    f"Steam Build: {build} | Env Patch Active: {'YES' if env_ok else 'NO'} | "
                    f"Saved Crash Logs: {crashes}"
                )
                self.status_message = "Stability diagnostics complete."
            except Exception as exc:
                log_failure("run_diagnostics", exc)
                self.diagnostics_summary = f"Diagnostics error: {type(exc).__name__}. See kaffeins-patches.log."
                self.status_message = "Stability diagnostics failed."

        elif action == "export_diagnostics":
            try:
                bundle = diagnostics_export.build_diagnostic_bundle(check_network=False)
                out_dir = REPO_ROOT / "work" / "diagnostics"
                out_dir.mkdir(parents=True, exist_ok=True)
                out_file = out_dir / f"kaffeins_diag_{int(time.time())}.json"
                atomic_write(out_file, json.dumps(bundle, indent=2))
                self.last_export_path = str(out_file)
                self.status_message = f"Exported diagnostics to {out_file.name}."
                LOGGER.info("Diagnostics exported file=%s", out_file.name)
            except Exception as exc:
                log_failure("export_diagnostics", exc)
                self.status_message = f"Export failed: {exc}"

        elif action.startswith("steam_match_"):
            self._steam_match_command(action, payload)

        elif action in ("coop_host", "coop_join"):
            self.start_coop(action == "coop_host")

        elif action == "coop_stop":
            self.stop_coop("Co-op stopped.")

        elif action == "coop_title":
            if self.campaign_slots and payload.get("token") == self.campaign_slots.token:
                self.campaign_slots.release()

        elif action == "coop_clear_notice":
            self._clear_coop_notice()

        elif action == "coop_kick":
            session = self.coop
            if not session:
                self.status_message = "No active Steam co-op session."
            elif getattr(session, "host", ""):
                self.status_message = "Only the host can kick players."
            else:
                target = str(payload.get("peer") or payload.get("label") or "").strip()
                kick_fn = getattr(session, "kick_peer", None)
                if not target:
                    self.status_message = "Select a player to kick."
                elif callable(kick_fn):
                    ok, msg = self._unpack_coop_result(
                        kick_fn(target, reason="kicked"),
                        "Kick sent.",
                        "Player already left or not found.",
                    )
                    self.status_message = msg
                    raw_label = str(payload.get("label") or "").strip()
                    safe_label = raw_label if (raw_label and not valid_steam_id(raw_label)) else "peer"
                    LOGGER.info("coop_kick target=%s ok=%s msg=%s", safe_label, ok, _scrub_log_ids(msg))
                else:
                    self.status_message = "Kick is not supported by this co-op session."
                    LOGGER.warning("coop_kick unavailable: Session.kick_peer missing")

        elif action == "coop_force_death":
            session = self.coop
            if not self.config["features"].get("force_death", True):
                self.status_message = "Force Death is disabled in Kaffeins Patches."
            elif not session:
                self.status_message = "No active Steam co-op session."
            else:
                fd_fn = getattr(session, "force_death", None)
                me = getattr(getattr(session, "io", None), "me", "")
                raw_target = payload.get("player_id") or payload.get("target")
                target = None if (not raw_target or raw_target == "self") else str(raw_target)
                if callable(fd_fn):
                    ok, msg = self._unpack_coop_result(
                        fd_fn(target),
                        "Force death recovery requested.",
                        "Recovery unavailable right now.",
                    )
                    self.status_message = msg
                    safe_target = "self" if (target is None or target == me) else ("peer" if valid_steam_id(target) else target)
                    LOGGER.info("coop_force_death target=%s ok=%s msg=%s", safe_target, ok, _scrub_log_ids(msg))
                else:
                    self.status_message = "Force death is not supported by this co-op session."
                    LOGGER.warning("coop_force_death unavailable: Session.force_death missing")

        elif action == "coop_team_reset":
            session = self.coop
            if not session:
                self.status_message = "No active Steam co-op session."
            elif getattr(session, "host", ""):
                self.status_message = "Only the host can trigger a team reset."
            else:
                tr_fn = getattr(session, "team_reset", None)
                if callable(tr_fn):
                    ok, msg = self._unpack_coop_result(
                        tr_fn(),
                        "Team reset requested.",
                        "Team reset unavailable right now.",
                    )
                    self.status_message = msg
                    LOGGER.info("coop_team_reset ok=%s msg=%s", ok, msg)
                else:
                    self.status_message = "Team reset is not supported by this co-op session."
                    LOGGER.warning("coop_team_reset unavailable: Session.team_reset missing")

        elif action == "coop_gather":
            session = self.coop
            if not session:
                self.status_message = "No active Steam co-op session."
            else:
                map_name = str(payload.get("map") or payload.get("map_name") or "").strip()
                label = str(payload.get("label") or map_name or "Zone").strip()[:64]
                zone_id = str(payload.get("zone_id") or "").strip()[:64]
                boundary_id = str(payload.get("boundary_id") or "").strip()[:64]
                if not map_name:
                    self.status_message = "Gather target map missing."
                else:
                    gather_fn = getattr(session, "request_gather", None)
                    if callable(gather_fn):
                        ok, msg = self._unpack_coop_result(
                            gather_fn(map_name, boundary_id=boundary_id, zone_id=zone_id, label=label),
                            f"Gather requested for {label}.",
                            f"Could not gather for {label}.",
                        )
                        self.status_message = msg
                        LOGGER.info("coop_gather map=%s boundary=%s ok=%s msg=%s",
                                    map_name, boundary_id, ok, msg)
                    else:
                        self.status_message = "Gather is not supported by this co-op session."
                        LOGGER.warning("coop_gather unavailable: Session.request_gather missing")

        elif action in ("steam_host", "steam_join", "host_lobby", "join_lobby") and (
            self.coop or self.steam_match and self.steam_match.lobby
        ):
            self.status_message = "Stop co-op first."

        elif action in ("steam_host", "steam_join"):
            self._steam_travel(action == "steam_host")

        elif action == "steam_failed":
            LOGGER.warning("Steam travel failed had_coop=%s had_lobby=%s",
                           bool(self.coop), bool(self.steam_match and self.steam_match.lobby))
            self.launch_command = None
            if self.campaign_slots:
                self.campaign_slots.release()
            if self.coop:
                self.stop_coop("Steam co-op travel failed. Check Steam and retry.")
            if self.steam_match and self.steam_match.lobby:
                self.steam_match.status = "Steam travel failed. Check Steam and retry."
            self.status_message = "Steam travel failed. Check Steam and the mod installation, then retry."

        elif action == "play_shotgun_sound":
            if self._play_weapon_sfx("pump_shotgun"):
                LOGGER.info("Played pump_shotgun.wav shells_left=%s", payload.get("shells_left"))
            if self.coop is not None and hasattr(self.coop, "broadcast_sfx"):
                self.coop.broadcast_sfx("pump_shotgun")

        elif action == "shotgun_hit":
            target_kind = payload.get("target_kind")
            target_id = str(payload.get("target_id") or "").strip()
            LOGGER.info(
                "Shotgun hit target_kind=%s damage=%s has_target_id=%s fx=%s fy=%s",
                target_kind,
                payload.get("damage"),
                bool(target_id),
                payload.get("fx"),
                payload.get("fy"),
            )
            if target_kind == "player" and self.coop is not None and target_id:
                kill_fn = getattr(self.coop, "shotgun_kill", None)
                if callable(kill_fn):
                    ok, msg = self._unpack_coop_result(
                        kill_fn(target_id),
                        "Shotgun elimination applied.",
                        "Shotgun elimination rejected.",
                    )
                    LOGGER.info("shotgun_kill ok=%s msg=%s", ok, _scrub_log_ids(msg))

        elif action == "copy_steam_id":
            sid = active_steam_id()
            if not valid_steam_id(sid):
                self.status_message = "Steam ID unavailable. Launch Hello Neighbor through Steam."
                LOGGER.warning("copy_steam_id failed: active Steam ID unavailable")
            else:
                ok, err = copy_text_to_clipboard(sid)
                if ok:
                    self.status_message = f"Copied your Steam ID ({sid}) to clipboard!"
                    LOGGER.info("Copied Steam ID to clipboard len=%d", len(sid))
                else:
                    self.status_message = f"Copy failed: {err}"
                    LOGGER.error("copy_steam_id failed: %s", err)

        elif action == "paste_steam_id":
            ok, text_or_err = read_text_from_clipboard()
            if not ok:
                self.status_message = f"Paste failed: {text_or_err}"
                LOGGER.warning("paste_steam_id failed: %s", text_or_err)
            else:
                candidate = text_or_err.strip()
                if valid_steam_id(candidate):
                    self.steam_target = candidate
                    self.status_message = f"Host ID pasted: {candidate}"
                    LOGGER.info("Pasted valid Host ID from clipboard steam_target=%s", candidate)
                else:
                    self.status_message = "Clipboard does not contain a valid 17-digit Steam ID."
                    LOGGER.warning("paste_steam_id rejected clipboard len=%d", len(candidate))

        elif action == "set_host_text":
            field_name = str(payload.get("field", ""))
            value = str(payload.get("value", "")).strip()
            if field_name == "steam_target":
                self.steam_target = value if valid_steam_id(value) else ""
                self.status_message = (
                    f"Host ID set: {self.steam_target}" if self.steam_target else "Enter a valid 17-digit Steam ID."
                )
                LOGGER.info("set_host_text field=steam_target valid=%s len=%d", bool(self.steam_target), len(value))
            elif field_name == "server_address" and value:
                self.config["server_address"] = value
                self._save_config()
                self.status_message = f"Server Address set to {value}."
            elif field_name == "lobby_name" and value:
                self.config["host"]["lobby_name"] = value[:48]
                self._save_config()
                self.status_message = f"Lobby Name set to {self.config['host']['lobby_name']}."
            elif field_name == "password" and value:
                self.config["host"]["password"] = value[:32]
                self._save_config()
                self.status_message = "Lobby Password updated."

        elif action == "set_slider":
            sid = str(payload.get("id", ""))
            try:
                val = float(payload.get("value", 0.5))
            except (TypeError, ValueError):
                return
            val = max(0.0, min(1.0, val))
            if sid == "neighbor_speed":
                idx = min(len(SPEED_PRESETS) - 1, int(round(val * (len(SPEED_PRESETS) - 1))))
                self.config["modifiers"]["neighbor_speed"] = SPEED_PRESETS[idx]["id"]
                self._save_config()
                self.status_message = f"Neighbor Speed: {SPEED_PRESETS[idx]['label']}."
            elif sid == "detection_range":
                idx = min(len(DETECTION_PRESETS) - 1, int(round(val * (len(DETECTION_PRESETS) - 1))))
                self.config["modifiers"]["detection_range"] = DETECTION_PRESETS[idx]["id"]
                self._save_config()
                self.status_message = f"Detection Range: {DETECTION_PRESETS[idx]['label']}."
            elif sid == "capacity":
                idx = min(len(CAPACITIES_ORDER) - 1, int(round(val * (len(CAPACITIES_ORDER) - 1))))
                self.config["host"]["capacity"] = CAPACITIES_ORDER[idx]
                self._save_config()
                self.status_message = f"Max Players: {CAPACITIES_ORDER[idx]}."

        elif action == "cycle_host_option":
            opt = str(payload.get("option", ""))
            host_cfg = self.config["host"]
            delta = -1 if payload.get("delta") == -1 else 1
            if opt == "act":
                cur = host_cfg.get("act", "Act 1")
                idx = (ACTS_ORDER.index(cur) + delta) % len(ACTS_ORDER) if cur in ACTS_ORDER else 0
                host_cfg["act"] = ACTS_ORDER[idx]
                self.status_message = f"Starting Act: {host_cfg['act']}"
            elif opt == "capacity":
                cur = int(host_cfg.get("capacity", 4))
                idx = (CAPACITIES_ORDER.index(cur) + delta) % len(CAPACITIES_ORDER) if cur in CAPACITIES_ORDER else 0
                host_cfg["capacity"] = CAPACITIES_ORDER[idx]
                self.status_message = f"Max Players: {host_cfg['capacity']}"
            elif opt == "access_mode":
                cur = host_cfg.get("access_mode", "open")
                idx = (ACCESS_MODES_ORDER.index(cur) + delta) % len(ACCESS_MODES_ORDER) if cur in ACCESS_MODES_ORDER else 0
                host_cfg["access_mode"] = ACCESS_MODES_ORDER[idx]
                self.status_message = f"Access Mode: {host_cfg['access_mode'].upper()}"
            elif opt == "server_address":
                presets = [f"127.0.0.1:{self.port}"]
                if self.lan_ip != "127.0.0.1":
                    presets.append(f"{self.lan_ip}:{self.port}")
                cur = self.config.get("server_address", presets[0])
                if cur not in presets:
                    presets.append(cur)
                nxt = presets[(presets.index(cur) + 1) % len(presets)]
                self.config["server_address"] = nxt
                self.status_message = f"Server Address: {nxt}"
            self._save_config()

        elif action == "host_lobby":
            if not self.config["features"].get("multiplayer", True):
                self.status_message = "Enable the Multiplayer module first."
                return
            ok, addr = self._ensure_embedded_server()
            if not ok:
                self.status_message = addr
                return
            base_url = f"http://{addr}"
            host_cfg = self.config["host"]
            act_label = str(host_cfg.get("act", "Act 1"))
            act_num = ACT_TO_INT.get(act_label, 1)
            start_boundary = ACT_TO_START_BOUNDARY.get(act_label)
            vis = str(host_cfg.get("access_mode", "open"))
            if vis == "friends":
                vis = "friends_only"
            player_name = str(self.config.get("player_name") or "Host")
            body: dict[str, Any] = {
                "name": host_cfg.get("lobby_name") or "Kaffeins Co-op",
                "player": player_name,
                "act": act_num,
                "capacity": int(host_cfg.get("capacity", 4)),
                "visibility": vis,
                "region": campaign_data.DEFAULT_REGION,
                "modifiers": {
                    "neighbor_speed_multiplier": self._speed_preset()["multiplier"],
                    "second_neighbor_enabled": bool(self.config["modifiers"].get("second_neighbor")),
                },
            }
            if start_boundary:
                body["start_boundary"] = start_boundary
            if vis == "password":
                body["password"] = host_cfg.get("password") or "hello"

            code, resp = http_json("POST", f"{base_url}/api/lobbies", body)
            if code in (200, 201) and resp.get("lobby") and resp.get("token"):
                lobby = resp["lobby"]
                self.session = ActiveSession(
                    server_url=base_url,
                    lobby_id=str(lobby["id"]),
                    token=str(resp["token"]),
                    player_name=player_name,
                    role="host",
                    ready=True,
                    lobby_data=lobby,
                )
                self.status_message = (
                    f"Hosting {lobby_act_label(lobby, act_label)} "
                    f"(Room {lobby['id']}) on {self.lan_ip}:{self.port}."
                )
                self._refresh_lobbies()
            else:
                self.status_message = f"Host failed: {resp.get('error', f'HTTP {code}')}"

        elif action == "refresh_lobbies":
            self._refresh_lobbies()

        elif action == "join_lobby":
            if not self.config["features"].get("multiplayer", True):
                self.status_message = "Enable the Multiplayer module first."
                return
            lobby_id = str(payload.get("lobby_id", ""))
            if not lobby_id:
                self.status_message = "Select a lobby to join."
                return
            base_url = self._server_base_url()
            player_name = self.config.get("player_name") or "Guest"
            if self.session and self.session.lobby_id == lobby_id:
                self.status_message = f"Already in lobby {lobby_id}."
                return
            join_body: dict[str, Any] = {"player": player_name}
            if payload.get("password"):
                join_body["password"] = str(payload["password"])
            elif self.config["host"].get("password"):
                # Only attach configured password if the lobby requires one
                for item in self.lobbies:
                    if str(item.get("id")) == lobby_id and item.get("visibility") == "password":
                        join_body["password"] = str(self.config["host"]["password"])
                        break
            code, resp = http_json("POST", f"{base_url}/api/lobbies/{lobby_id}/join", join_body)
            if code == 200 and resp.get("lobby") and resp.get("token"):
                lobby = resp["lobby"]
                self.session = ActiveSession(
                    server_url=base_url,
                    lobby_id=lobby_id,
                    token=str(resp["token"]),
                    player_name=player_name,
                    role="guest",
                    ready=False,
                    lobby_data=lobby,
                )
                self.status_message = f"Joined {lobby.get('name', lobby_id)} ({lobby_act_label(lobby)})."
            else:
                self.status_message = f"Join failed: {resp.get('error', f'HTTP {code}')}"

        elif action == "toggle_ready":
            if not self.session:
                self.status_message = "Not in a lobby."
                return
            desired = not self.session.ready
            code, resp = http_json(
                "POST",
                f"{self.session.server_url}/api/lobbies/{self.session.lobby_id}/ready",
                {"token": self.session.token, "ready": desired},
            )
            if code == 200 and resp.get("lobby"):
                self.session.ready = desired
                self.session.lobby_data = resp["lobby"]
                self.status_message = "Marked READY." if desired else "Marked NOT READY."
            else:
                self.status_message = f"Ready toggle failed: {resp.get('error', f'HTTP {code}')}"

        elif action == "start_match":
            if not self.session:
                self.status_message = "Not in a lobby."
                return
            if self.session.role != "host":
                self.status_message = "Only the host can start the match."
                return
            code, resp = http_json(
                "POST",
                f"{self.session.server_url}/api/lobbies/{self.session.lobby_id}/start",
                {"token": self.session.token},
            )
            if code == 200 and resp.get("lobby"):
                self.session.lobby_data = resp["lobby"]
                act = lobby_act_label(resp["lobby"], str(self.config["host"].get("act", "Act 1")))
                map_name = ACT_TO_MAP.get(act, "Act1_Main")
                self.launch_seq += 1
                self.launch_command = {
                    "seq": self.launch_seq,
                    "role": "host",
                    "act": act,
                    "map": map_name,
                    "options": "listen",
                    "host_ip": self.lan_ip,
                }
                self.session.launched = True
                self.status_message = f"Starting {act} ({map_name}?listen)..."
            else:
                self.status_message = f"Start failed: {resp.get('error', f'HTTP {code}')}"

        elif action == "leave_lobby":
            if not self.session:
                self.status_message = "Not in a lobby."
                return
            http_json(
                "POST",
                f"{self.session.server_url}/api/lobbies/{self.session.lobby_id}/leave",
                {"token": self.session.token},
                timeout=1.5,
            )
            self.session = None
            self.gather_state = None
            self.status_message = "Left lobby."
            self._refresh_lobbies()

        elif action in ("gather_enter", "gather_leave", "gather_clear"):
            if not self.session:
                return
            op = action.removeprefix("gather_")
            req_body: dict[str, Any] = {
                "token": self.session.token,
                "op": op,
            }
            for key in ("zone_id", "label", "map_name", "boundary_id"):
                if payload.get(key):
                    req_body[key] = str(payload[key])[:64]
            code, resp = http_json(
                "POST",
                f"{self.session.server_url}/api/lobbies/{self.session.lobby_id}/gather",
                req_body,
                timeout=1.5,
            )
            if code == 200:
                self._apply_gather_snapshot(resp.get("gather"))
                if resp.get("outcome") == "teleport" and isinstance(resp.get("teleport"), dict):
                    self._queue_gather_teleport(resp["teleport"])
                elif self.gather_state and self.gather_state.get("active"):
                    g = self.gather_state["active"]
                    self.status_message = (
                        f"{g.get('label', 'Zone')}: {g.get('present_count', 1)}/{g.get('total_required', 1)} "
                        "players ready."
                    )

    def _refresh_lobbies(self) -> None:
        base_url = self._server_base_url()
        code, resp = http_json("GET", f"{base_url}/api/lobbies", timeout=1.5)
        if code == 200 and isinstance(resp.get("lobbies"), list):
            self.lobbies = [
                {
                    "id": str(item.get("id", "")),
                    "name": str(item.get("name", "Lobby")),
                    "host": str(item.get("host", "Host")),
                    "act": lobby_act_label(item, f"Act {item.get('act', 1)}"),
                    "players": int(item.get("players", 1)) if isinstance(item.get("players"), int) else len(item.get("members", [])),
                    "capacity": int(item.get("capacity", 4)),
                    "visibility": str(item.get("visibility", "open")),
                    "status": "in_game" if item.get("started") else "waiting",
                }
                for item in resp["lobbies"]
            ]
            if not self.session:
                self.status_message = (
                    f"Found {len(self.lobbies)} active lobby(s) at {self.config['server_address']}."
                )
        else:
            self.lobbies = []
            if not self.session:
                self.status_message = f"No lobby server at {self.config['server_address']} (host one to start)."

    def _apply_gather_snapshot(self, gather: Any) -> None:
        if not isinstance(gather, dict):
            return
        self.gather_state = gather
        last_tp = gather.get("last_teleport")
        if isinstance(last_tp, dict) and isinstance(last_tp.get("seq"), int):
            if last_tp["seq"] > self.teleport_seq:
                self._queue_gather_teleport(last_tp)

    def _queue_gather_teleport(self, tp: dict[str, Any]) -> None:
        seq = tp.get("seq")
        if not isinstance(seq, int) or seq <= self.teleport_seq:
            return
        self.teleport_seq = seq
        map_name = str(tp.get("map_name") or "")
        host_ip = self.config.get("server_address", "127.0.0.1:8765").split(":")[0]
        self.teleport_command = {
            "seq": seq,
            "zone_id": str(tp.get("zone_id") or ""),
            "label": str(tp.get("label") or map_name or "Zone"),
            "map": map_name,
            "boundary_id": str(tp.get("boundary_id") or ""),
            "role": self.session.role if self.session else "host",
            "host_ip": host_ip,
        }
        self.status_message = f"All players ready! Teleporting to {self.teleport_command['label']}..."

    def poll_session(self) -> None:
        if not self.session:
            return
        code, resp = http_json(
            "GET",
            f"{self.session.server_url}/api/lobbies/{self.session.lobby_id}/snapshot?token={self.session.token}",
            timeout=1.2,
        )
        if code == 200 and resp.get("lobby"):
            lobby = resp["lobby"]
            self.session.lobby_data = lobby
            snap = resp.get("snapshot")
            if isinstance(snap, dict):
                self._apply_gather_snapshot(snap.get("gather"))
            if (
                self.session.role == "guest"
                and not self.session.launched
                and bool(lobby.get("started"))
            ):
                act = lobby_act_label(lobby, "Act 1")
                map_name = ACT_TO_MAP.get(act, "Act1_Main")
                host_ip = self.config.get("server_address", "127.0.0.1:8765").split(":")[0]
                self.launch_seq += 1
                self.launch_command = {
                    "seq": self.launch_seq,
                    "role": "guest",
                    "act": act,
                    "map": map_name,
                    "options": "",
                    "host_ip": host_ip,
                }
                self.session.launched = True
                self.status_message = f"Host started {act}! Joining {host_ip}..."
        elif code in (404, 410):
            self.session = None
            self.gather_state = None
            self.status_message = "Lobby closed by host."

    def build_state(self) -> dict[str, Any]:
        if self.launch_command and self.launch_command.get("expires", float("inf")) <= time.time():
            self.launch_command = None
        if self.campaign_slots and self.launch_command and self.launch_command.get("transport") == "coop":
            try:
                self.campaign_slots.protect(self.launch_command["token"])
            except OSError as exc:
                LOGGER.warning("Could not isolate campaign slots: %s", exc)
                self.stop_coop("Save slot busy. Close other game instances and retry.")
        session_view: dict[str, Any] = {"active": False}
        if self.session and self.session.lobby_data:
            lobby = self.session.lobby_data
            players = []
            member_list = lobby.get("members") or lobby.get("players") or []
            if isinstance(member_list, list):
                for p in member_list:
                    if isinstance(p, dict):
                        players.append({
                            "name": str(p.get("name", "Player")),
                            "ready": bool(p.get("ready", False)),
                            "is_host": bool(p.get("is_host", False)),
                        })
            session_view = {
                "active": True,
                "lobby_id": self.session.lobby_id,
                "name": str(lobby.get("name", "Kaffeins Co-op")),
                "act": lobby_act_label(lobby, str(lobby.get("act", "Act 1"))),
                "visibility": str(lobby.get("visibility", "open")),
                "status": "in_game" if lobby.get("started") else "waiting",
                "role": self.session.role,
                "ready": self.session.ready,
                "capacity": int(lobby.get("capacity", 4)),
                "host_address": f"{self.lan_ip}:{self.port}",
                "players": players,
            }

        match = self.steam_match
        steam_lobby = match.current() if match else None
        return {
            "bridge_alive": True,
            "steam_id": active_steam_id(),
            "steam_target": self.steam_target,
            "steam_match": {
                "status": match.status if match else self.status_message,
                "access": self.steam_access,
                "password_set": bool(self.steam_password),
                "busy": bool(match and match.pending),
                "lobby": steam_lobby,
                "owner": bool(steam_lobby and steam_lobby["host"] == match.me),
                "results": match.results[:40] if match else [],
                "invite": match.invite_request if match else "",
                "friends": self.steam_friends,
            },
            "coop_active": self.coop is not None,
            "protected_session": self.campaign_slots.token if self.campaign_slots else "",
            "coop_state": self._coop_state_view(),
            "coop_disconnect": (
                {
                    "seq": self.coop_disconnect_seq,
                    "reason": self.coop_disconnect_reason,
                    "message": self.coop_disconnect_message,
                }
                if self.coop_disconnect_reason
                else None
            ),
            "ipc_stats": self._merged_ipc_stats(),
            "state_seq": self.state_seq,
            "pid": os.getpid(),
            "ts": int(time.time()),
            "last_command_id": self.last_command_id,
            "status_message": self.status_message,
            "lan_ip": self.lan_ip,
            "server_address": self.config["server_address"],
            "player_name": self.config["player_name"],
            "features": dict(self.config["features"]),
            "modifiers": {
                "neighbor_speed": self._speed_preset()["label"],
                "neighbor_speed_id": self._speed_preset()["id"],
                "second_neighbor": bool(self.config["modifiers"].get("second_neighbor")),
                "detection_range": self._detection_preset()["label"],
                "detection_range_id": self._detection_preset()["id"],
            },
            "host": dict(self.config["host"]),
            "ue4ss_mods": self.scan_ue4ss_mods(),
            "startup_patch": self.inspect_startup_patch(),
            "diagnostics_summary": self.diagnostics_summary,
            "last_export_path": self.last_export_path,
            "lobbies": list(self.lobbies),
            "session": session_view,
            "launch_command": self.launch_command,
            "gather": self.gather_state,
            "teleport_command": self.teleport_command,
        }

    def publish_state(self) -> None:
        self.state_seq += 1
        state = self.build_state()
        for path, data in ((self.state_lua_path, "return " + to_lua(state) + "\n"),
                           (self.state_json_path, json.dumps(state, indent=2))):
            try:
                atomic_write(path, data)
            except OSError as exc:
                failures = self._state_failures.get(path, 0) + 1
                self._state_failures[path] = failures
                if failures == 1 or failures % 10 == 0:
                    LOGGER.warning("State write failed file=%s attempts=%d errno=%s retry=heartbeat",
                                   path.name, failures, exc.errno)
            else:
                failures = self._state_failures.pop(path, 0)
                if failures:
                    LOGGER.info("State write recovered file=%s failures=%d", path.name, failures)

    def process_command_file(self, *, live: bool = False) -> bool:
        cmd, used_path, _ = read_json_with_meta(
            self.command_path,
            fallback_bak=True,
            max_bytes=262144,
            min_mtime_ns=self.started_ns if live else None,
            stats=self.ipc_stats,
        )
        if not isinstance(cmd, dict) or used_path is None:
            return False
        # The menu resends unacknowledged edits together so a following Create
        # cannot overwrite the name, act, or capacity in the same frame.
        if "commands" in cmd:
            if cmd.get("pid") != os.getpid() or not isinstance(cmd["commands"], list):
                return False
            commands = cmd["commands"]
        else:
            commands = [cmd]
        changed = False
        for item in commands:
            if not isinstance(item, dict):
                continue
            cmd_id = item.get("id")
            if not isinstance(cmd_id, int) or cmd_id <= self.last_command_id:
                continue
            self.last_command_id = cmd_id
            payload = item.get("payload")
            action = item.get("action")
            action = action if isinstance(action, str) else ""
            # Log a known command name only. Command fields may contain credentials.
            operation = action if action in LOGGED_ACTIONS else "unknown_action"
            LOGGER.info("Menu command begin id=%s action=%s", cmd_id, operation)
            try:
                self.handle_command(action, payload if isinstance(payload, dict) else {})
            except Exception as exc:
                log_failure(f"command {cmd_id} {operation}", exc)
                self.status_message = f"Menu action failed ({type(exc).__name__}). See kaffeins-patches.log."
            else:
                LOGGER.info("Menu command handled id=%s action=%s", cmd_id, operation)
            changed = True
        if changed:
            self.publish_state()
        return changed

    def run_forever(self, watch_process: str | None = None) -> None:
        if watch_process and active_steam_id():
            self._open_steam_match()
        self.publish_state()
        # tasklist can take seconds. Never block Steam callbacks or motion on it.
        stop_watch = threading.Event()
        game_gone = threading.Event()

        def watch():
            while not stop_watch.wait(4):
                if not is_process_running(watch_process) and not stop_watch.wait(0.5):
                    if not is_process_running(watch_process):
                        game_gone.set()
                        return

        if watch_process:
            threading.Thread(target=watch, name="game-watch", daemon=True).start()
        timer_res = _WinTimerResolution(1)
        next_menu_poll = 0.0
        deadline = time.monotonic()
        try:
            while True:
                now = time.monotonic()
                if now >= next_menu_poll:
                    self.emote_audio.poll(now)
                    self.process_command_file(live=True)
                    if self.steam_match:
                        if not self.coop:
                            self.steam_link.pump()
                        self.steam_match.tick()
                    next_menu_poll = now + 0.040
                if self.coop:
                    self.poll_coop()
                timer_res.set_active(self.coop is not None)
                now = time.monotonic()
                if now - self._last_poll >= 1.2:
                    self._last_poll = now
                    if self.session:
                        self.poll_session()
                    self.publish_state()
                if game_gone.is_set():
                    LOGGER.info("Game process exited, closing multiplayer session")
                    break
                interval = 0.003 if self.coop else 0.05
                deadline = max(deadline + interval, now)
                time.sleep(max(0.0, deadline - time.monotonic()))
        except KeyboardInterrupt:
            pass
        finally:
            if self.campaign_slots:
                self.campaign_slots.release()
            timer_res.release()
            stop_watch.set()
            self.emote_audio.select(0)
            if self.coop:
                close_reason = "host_left" if not getattr(self.coop, "host", "") else None
                try:
                    self.coop.close(reason=close_reason)
                except TypeError:
                    self.coop.close()
            if self.steam_match and self.steam_match.lobby:
                self.steam_match.leave_current()
            if self.steam_link:
                self.steam_link.close()
            self.stop_embedded_server()


def is_process_running(image_name: str) -> bool:
    try:
        out = subprocess.check_output(
            ["tasklist", "/FI", f"IMAGENAME eq {image_name}", "/NH", "/FO", "CSV"],
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            text=True,
            timeout=2.0,
        )
        # The default table truncates HelloNeighbor-Win64-Shipping.exe to 25 characters.
        return any(row and row[0].casefold() == image_name.casefold()
                   for row in csv.reader(out.splitlines()))
    except Exception:
        return True


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--runtime-dir", type=Path, default=Path(__file__).resolve().parent / "runtime")
    parser.add_argument("--mods-dir", type=Path, default=None)
    parser.add_argument("--port", type=int, default=lobby_server.DEFAULT_PORT)
    parser.add_argument("--watch-process", default="")
    parser.add_argument("--once", action="store_true", help="Publish state once and exit.")
    args = parser.parse_args()

    log_path = enable_runtime_log(args.runtime_dir, mods_dir=args.mods_dir)
    LOGGER.info("Native bridge startup pid=%s port=%s runtime_dir=%s log_path=%s",
                os.getpid(), args.port, args.runtime_dir, log_path)
    try:
        bridge = NativeMenuBridge(args.runtime_dir, mods_dir=args.mods_dir, port=args.port)
        if args.once:
            bridge.process_command_file()
            bridge.publish_state()
        else:
            if os.name == "nt" and args.watch_process == "HelloNeighbor-Win64-Shipping.exe":
                bridge.campaign_slots = CampaignSlots(Path(os.environ["LOCALAPPDATA"]) / "HelloNeighbor/Saved/SaveGames")
            bridge.run_forever(watch_process=args.watch_process or None)
    except Exception as exc:
        log_failure("native bridge", exc, severity="CRASH")
        raise
    finally:
        LOGGER.info("Native bridge stopped pid=%s", os.getpid())
        close_fault_log()



if __name__ == "__main__":
    main()
