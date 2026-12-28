"""Retail co-op. The host resolves intents and observed changes against a per-actor revision."""
from __future__ import annotations

from collections import OrderedDict
import hashlib
import json
import logging
import math
import mmap
import os
from pathlib import Path
import re
import secrets
import struct
import time
import zlib

LOGGER = logging.getLogger("kaffeins.coop_sync")
LOGGER.addHandler(logging.NullHandler())
_MISMATCH_LEVEL = 35
_THROTTLE: dict[tuple, float] = {}


# Let Lua rotate the current frame while the bridge is reading it. The
# default Windows CRT open denies FILE_SHARE_DELETE, losing moving poses.
if os.name == "nt":
    import ctypes
    from ctypes import wintypes
    import msvcrt

    _kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    _create = _kernel.CreateFileW
    _create.argtypes = (wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD,
                        ctypes.c_void_p, wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE)
    _create.restype = wintypes.HANDLE
    _kernel.CloseHandle.argtypes = (wintypes.HANDLE,)


def _open_frame(path):
    if os.name != "nt":
        return path.open("rb")
    # GENERIC_READ, share read/write/delete, OPEN_EXISTING
    handle = _create(str(path), 0x80000000, 7, None, 3, 0x80, None)
    if handle == wintypes.HANDLE(-1).value:
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        fd = msvcrt.open_osfhandle(handle, os.O_RDONLY | os.O_BINARY)
    except OSError:
        _kernel.CloseHandle(handle)
        raise
    return os.fdopen(fd, "rb")


def _open_shm_mmap(path: Path, size: int) -> mmap.mmap:
    if os.name != "nt":
        with path.open("r+b") as fh:
            return mmap.mmap(fh.fileno(), size)
    # GENERIC_READ | GENERIC_WRITE, share read/write/delete, OPEN_EXISTING
    handle = _create(str(path), 0xC0000000, 7, None, 3, 0x80, None)
    if handle == wintypes.HANDLE(-1).value:
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        fd = msvcrt.open_osfhandle(handle, os.O_RDWR | os.O_BINARY)
    except OSError:
        _kernel.CloseHandle(handle)
        raise
    try:
        return mmap.mmap(fd, size)
    finally:
        os.close(fd)


SHM_SLOT_SIZE = 2048
SHM_TOTAL_SIZE = SHM_SLOT_SIZE * 2


class ShmMotionChannel:
    """Lock-free 4096-byte A/B double-buffered mmap channel for local motion/pose IPC."""

    def __init__(self, path: Path, tag: str) -> None:
        self.path = Path(path)
        self.tag = tag
        self._prefix = f"!{tag} ".encode("ascii")
        self._mm: mmap.mmap | None = None
        self._open()

    @property
    def active(self) -> bool:
        return self._mm is not None

    def _open(self) -> None:
        if not self.path.parent.exists():
            return
        try:
            need_init = not self.path.exists()
            if not need_init:
                try:
                    need_init = self.path.stat().st_size != SHM_TOTAL_SIZE
                except OSError:
                    need_init = True
            if need_init:
                with self.path.open("wb") as fh:
                    fh.write(b"\x00" * SHM_TOTAL_SIZE)
            self._mm = _open_shm_mmap(self.path, SHM_TOTAL_SIZE)
        except (OSError, ValueError):
            self.close()

    def clear(self) -> None:
        if self._mm is None:
            return
        try:
            self._mm.seek(0)
            self._mm.write(b"\x00" * SHM_TOTAL_SIZE)
        except (OSError, ValueError):
            pass

    def write_slot(self, seq: int, payload_bytes: bytes) -> bool:
        if self._mm is None or type(seq) is not int or seq < 0:
            return False
        header = f"!{self.tag} {seq} {len(payload_bytes)}\n".encode("ascii")
        trailer = f"\n!E {seq}\n".encode("ascii")
        frame = header + payload_bytes + trailer
        if len(frame) > SHM_SLOT_SIZE:
            return False
        padded = frame + b"\x00" * (SHM_SLOT_SIZE - len(frame))
        offset = (seq % 2) * SHM_SLOT_SIZE
        try:
            self._mm.seek(offset)
            self._mm.write(padded)
            return True
        except (OSError, ValueError):
            return False

    def _parse_slot(self, buf: bytes) -> tuple[int, bytes] | None:
        if not buf.startswith(self._prefix):
            return None
        nl = buf.find(b"\n")
        if nl <= len(self._prefix) or nl > 64:
            return None
        parts = buf[len(self._prefix):nl].split(b" ")
        if len(parts) != 2:
            return None
        seq_b, len_b = parts
        if not (seq_b.isdigit() and len_b.isdigit() and len(seq_b) <= 16 and len(len_b) <= 5):
            return None
        seq = int(seq_b)
        byte_len = int(len_b)
        payload_start = nl + 1
        payload_end = payload_start + byte_len
        trailer = f"\n!E {seq}\n".encode("ascii")
        trailer_end = payload_end + len(trailer)
        if trailer_end > len(buf):
            return None
        if buf[payload_end:trailer_end] != trailer:
            return None
        return seq, buf[payload_start:payload_end]

    def read_latest(self) -> tuple[int, bytes | None]:
        if self._mm is None:
            return 0, None
        try:
            self._mm.seek(0)
            raw = self._mm.read(SHM_TOTAL_SIZE)
        except (OSError, ValueError):
            return 0, None
        if len(raw) != SHM_TOTAL_SIZE:
            return 0, None
        best_seq = -1
        best_payload: bytes | None = None
        for slot in (raw[:SHM_SLOT_SIZE], raw[SHM_SLOT_SIZE:]):
            parsed = self._parse_slot(slot)
            if parsed is not None and parsed[0] > best_seq:
                best_seq, best_payload = parsed
        if best_payload is None:
            return 0, None
        return best_seq, best_payload

    def close(self) -> None:
        mm = self._mm
        self._mm = None
        if mm is not None:
            try:
                mm.close()
            except (OSError, ValueError):
                pass

    def __del__(self) -> None:
        try:
            self.close()
        except Exception:
            pass


def _log(level: int, severity: str, msg: str, *args, throttle_key=None, interval: float = 2.0) -> None:
    if throttle_key is not None:
        now = time.monotonic()
        last = _THROTTLE.get(throttle_key, 0.0)
        if now - last < interval:
            return
        _THROTTLE[throttle_key] = now
    LOGGER.log(level, msg, *args, extra={"severity": severity, "component": "coop_sync"})


def _mismatch(msg: str, *args, throttle_key=None, interval: float = 2.0) -> None:
    _log(_MISMATCH_LEVEL, "MISMATCH", msg, *args, throttle_key=throttle_key, interval=interval)


# ---------------------------------------------------------------------------
# Verified Hello Neighbor Mod Kit Enums (#31, UE4Editor-HelloNeighbor.pdb)
# ---------------------------------------------------------------------------

# EDoorState (uint8) — CRITICAL: 0 is OPEN, 2 is CLOSE (NOT 0=closed!)
DS_OPEN = 0
DS_CLOSING = 1
DS_CLOSE = 2
DS_OPENING = 3
DOOR_STATES = frozenset((DS_OPEN, DS_CLOSING, DS_CLOSE, DS_OPENING))

# ETumblerState (uint8) — inverted: 0 is ON, 1 is OFF
TUMBLER_ON = 0
TUMBLER_OFF = 1
TUMBLER_STATES = frozenset((TUMBLER_ON, TUMBLER_OFF))

# EFlatMode (uint8)
FM_FREE = 0
FM_DELETE = 1
FM_FIXED = 2
FM_SUSPEND = 3
FM_HUMAN_HAND = 4
FM_SOSED_HAND = 5
FM_SOSED_BELT = 6
FM_INVENTORY = 7
FM_FIXED_NO_COLLISION = 8
FM_HOLD_NO_COLLISION = 9
FM_NONE = 10
FM_HOLD = 11

# ETrapState (uint8)
TS_OPEN = 0
TS_CLOSE = 1
TS_OPENING = 2
TS_CLOSING = 3
TS_GRAB = 4
TS_CLOSING_GRAB = 5

# ETrainMove (uint8)
TM_STOP = 0
TM_FORWARD = 1
TM_BACK = 2

# ETrainState (uint8)
TRAIN_OPENDOOR = 0
TRAIN_WAIT = 1
TRAIN_CLOSEDOOR = 2
TRAIN_MOVING = 3
TRAIN_BRAKING = 4

# EMovingState (uint8)
MS_OPEN = 0
MS_CLOSE = 1
MS_OPENING = 2
MS_CLOSING = 3

# ENeighborState (uint8)
NS_IDLE = 0
NS_HUNT = 1
NS_ATTACK = 2
NS_DEMO = 3
NS_TUTORIAL = 4

# Verified /Game/Maps/* paths from Mod Kit AssetRegistry.bin (#31)
MAPS = {p.split("/")[-1]: "/Game/Maps/" + p for p in (
    "Act1/Act1_Main",
    "Act1_Basement/Act1_Basement_Main",
    "Act2/Act2_Main",
    "Act3/Act3_Intro",
    "Apartments",
    "Main_Level",
    "Fear_Supermarket",
    "Fear_School",
    "Fear_Darkness",
    "Fear_Factory",
    "Act3_Basement/Act3_Basement",
    "Act3/Finale/FinaleMain",
    "Final",
    "FinalBattle_Scene",
    "Final_Thing",
    "Error/Error_Main",
)}

# Supports PersistentLevel, streamed sublevels (<Sublevel>:<Actor> or <Dir/Sublevel>:<Actor>),
# and runtime-spawned actors (spawn:<epoch>:<seq>).
ID = re.compile(r"(?:spawn:[0-9]{1,12}:[0-9]{1,12}|[A-Za-z0-9_]{1,70}(?:/[A-Za-z0-9_]{1,40})?:[A-Za-z0-9_]{1,90})")
CODE_RE = re.compile(r"[A-Za-z0-9_.:-]{1,48}")
KEY_NAME_RE = re.compile(
    r"(BP_Key_Card|BP_Key_Universal|BP_Key_[A-Za-z0-9]+|BP_Key|BP_Card[A-Za-z0-9_]*|BP_[Ll]ockpick|BP_Wrench)",
    re.IGNORECASE,
)

FLAGS = {
    "DayMorning", "DayNoon", "DayEvening", "DayNight",
    "bFinishCarCrash", "bFinishBigNeighbor", "bFinishBasement",
    "bEndAmusementPark", "bEndHospital", "bAllFound", "HumanFinishedSupermarket",
    "bWatchCutSceneArrive", "bWatchCutSceneNeighbor", "bWatchCutSceneUnpack",
    "DoubleJump", "Invisibility", "Evade", "Emission", "PowerThrow",
}

# Priority tiers for world synchronization
TIER0_KINDS = frozenset((
    "door", "lock", "key", "tumbler", "locker", "trap", "camera", "water",
    "train", "platform", "moving", "cart", "controller", "cutscene", "ability",
))
TIER1_KINDS = frozenset((
    "vent", "openable", "cupboard", "window", "board", "nail", "chair", "umbrella", "item",
))
TIER2_KINDS = frozenset(("goods",))

KIND_STATE_BOUNDS: dict[str, tuple[int, int]] = {
    # Tier 0
    "door": (0, 3),        # EDoorState
    "lock": (0, 1),        # 0=locked, 1=open
    "key": (0, 1),         # 0=world, 1=held
    "tumbler": (0, 1),     # ETumblerState (0=ON, 1=OFF)
    "locker": (0, 3),      # ACupboard / BP_Locker_C uses EDoorState
    "trap": (0, 5),        # ETrapState
    "camera": (0, 2),      # 0=active, 1=broken, 2=grabbed
    "water": (0, 3),       # 0=normal, 1=frozen, 2=drained, 3=evaporated
    "train": (0, 4),       # ETrainState
    "platform": (0, 3),    # EMovingState
    "moving": (0, 3),      # EMovingState
    "cart": (0, 1),        # 0=idle, 1=pushed
    "controller": (0, 15), # Act/Fear/CashBox controller
    "cutscene": (0, 3),    # Cutscene trigger/barrier
    "ability": (0, 1),     # 0=locked, 1=unlocked
    # Tier 1
    "vent": (0, 11),       # EFlatMode
    "openable": (0, 3),    # EMovingState / AStand
    "cupboard": (0, 3),    # EDoorState
    "window": (0, 7),      # bCrashed1..3 bitmask
    "board": (0, 1),       # 0=attached, 1=freed
    "nail": (0, 1),        # 0=attached, 1=ejected
    "chair": (0, 1),       # 0=free, 1=held/blocking
    "umbrella": (0, 1),    # 0=closed, 1=open
    "item": (0, 1),        # 0=world, 1=held
    # Tier 2
    "goods": (0, 1),       # 0=world/cart, 1=held
}

CARRIABLE_KINDS = frozenset(("item", "goods", "key", "chair", "umbrella"))
THROWABLE_KINDS = CARRIABLE_KINDS
FIXED_POSE_KINDS = frozenset((
    "door", "lock", "tumbler", "locker", "trap", "camera", "water",
    "controller", "cutscene", "ability", "openable", "cupboard", "window", "board", "nail",
))

HEADER = b"KP4340169:1:"
ROOM_ID = re.compile(r"[0-9a-f]{16}")
MOTION_INTERVAL = 0.032
WORLD_INTERVAL = 0.075
WORLD_BATCH = 16
WORLD_QUEUE_LIMIT = 8192
MAX_OBJECTS = 4096
MAX_OBSERVE_BATCH = 2048
MAX_INTENTS_PER_FRAME = 32
MAX_ACKS_HISTORY = 128
BRIDGE_REQ_ID_BASE = 1_000_000_000
MAX_REMOVED_TOMBSTONES = 1024
IPC_STALE_SECONDS = 2.0
BARRIER_DEFAULT_TIMEOUT = 15.0
SYNC_LOG_MAX_BYTES = 2 * 1024 * 1024
SYNC_READBACK_KINDS = frozenset({
    "door", "lock", "locker", "cupboard", "vent", "tumbler", "trap", "water", "moving", "train", "cart",
})
RECOVERY_REASONS = frozenset(("neighbor", "fall", "water", "force_death", "shotgun"))
ALLOWED_SFX = frozenset(("pump_shotgun",))
SHOTGUN_KILL_COOLDOWN = 0.65
SFX_RATE_LIMIT = 0.25

MOTION_HEADER = struct.Struct("<8sQQB")
MOTION_POSE = struct.Struct("<QffffB")

# Preserved throwing mechanics (#29) + upgraded settle/cap lease (#7)
THROW_SPEED = 650
THROW_LEASE_SETTLE = 2.0
THROW_LEASE_MAX = 5.0
THROW_LEASE = THROW_LEASE_SETTLE  # Backward-compatible alias
THROW_SETTLE_SPEED = 40.0
THROW_STEP = 450
THROW_RANGE = 2400
IMPACT_TIME = 1.15
IMPACT_COOLDOWN = 2.0

SAFE_Z_MIN = -5000.0
SAFE_Z_MAX = 100000.0
DEFAULT_SAFE_SPAWN = {"x": 0.0, "y": 0.0, "z": 120.0, "a": 0.0}

# Generous/door-aware interaction distance bounds
INTERACT_DISTANCE_DOOR = 650.0
INTERACT_DISTANCE_DEFAULT = 500.0
INTERACT_DISTANCE_CART = 700.0


class SessionClosed(TimeoutError):
    """Raised when a co-op session closes cleanly via goodbye or kick."""

    def __init__(self, reason: str = "host_left", message: str | None = None) -> None:
        self.reason = reason
        super().__init__(message or f"Co-op session closed ({reason})")


def object_tier(kind: str) -> int:
    if kind in TIER0_KINDS:
        return 0
    if kind in TIER1_KINDS:
        return 1
    return 2


def number(x, limit=500000):
    return type(x) in (float, int) and -limit <= x <= limit


def position(p):
    return isinstance(p, dict) and all(number(p.get(k)) for k in "xyza")


def pose(p):
    return {k: round(p[k], 1) for k in "xyza"}


def is_safe_pose(p, underwater=False):
    return position(p) and not underwater and SAFE_Z_MIN <= p["z"] <= SAFE_Z_MAX


def distance(a, b):
    return math.hypot(a["x"] - b["x"], a["y"] - b["y"], a["z"] - b["z"])


def contact(start, end, target):
    """Return the sweep fraction if a thrown prop reaches the player's capsule."""
    dx, dy, dz = (end[k] - start[k] for k in "xyz")
    length = dx * dx + dy * dy + dz * dz
    if length < 4:
        return None
    tx, ty, tz = (target[k] - start[k] for k in "xyz")
    # Project onto the horizontal path. A high arc crossing a standing
    # player's torso can miss when measured against a single center point.
    horizontal = dx * dx + dy * dy
    along = ((tx * dx + ty * dy) / horizontal if horizontal >= 4
             else (tx * dx + ty * dy + tz * dz) / length)
    if along <= 0:
        return None
    along = min(1, along)
    if math.hypot(tx - along * dx, ty - along * dy) <= 55 and abs(tz - along * dz) <= 90:
        return along
    return None


def encode(data):
    raw = json.dumps(data, allow_nan=False, separators=(",", ":")).encode()
    if len(raw) > 160000:
        _log(logging.ERROR, "ERROR", "Oversized co-op packet encode bytes=%d limit=160000", len(raw))
        raise ValueError("Oversized co-op state")
    return HEADER + zlib.compress(raw, 1)


def decode(packet):
    if not packet.startswith(HEADER) or len(packet) > 32768:
        _log(logging.WARNING, "WARN", "Co-op packet rejected reason=bad_header_or_size size=%d",
             len(packet), throttle_key=("decode_bad",), interval=5.0)
        return None
    try:
        stream = zlib.decompressobj()
        raw = stream.decompress(packet[len(HEADER):], 160001)
        if stream.eof and not stream.unused_data and len(raw) <= 160000:
            obj = json.loads(raw)
            if isinstance(obj, dict):
                return obj
        _mismatch("Co-op packet decode rejected reason=decompress_bounds raw_len=%d eof=%s",
                  len(raw), stream.eof, throttle_key=("decode_bounds",), interval=5.0)
    except (ValueError, RecursionError, zlib.error) as exc:
        _log(logging.WARNING, "WARN", "Co-op packet decode error type=%s",
             type(exc).__name__, throttle_key=("decode_err", type(exc).__name__), interval=5.0)
    return None


def clean_code(value):
    if isinstance(value, str) and CODE_RE.fullmatch(value):
        return value
    return ""


def infer_key_code(obj_id: str, obj: dict | None = None) -> str:
    if isinstance(obj, dict):
        explicit = clean_code(obj.get("code", ""))
        if explicit:
            return explicit
    actor = obj_id.split(":")[-1]
    match = KEY_NAME_RE.search(actor)
    if match:
        return match.group(1)
    if isinstance(obj, dict) and obj.get("k") == "key":
        return actor[:48]
    return ""


def clean_item(obj):
    if not isinstance(obj, dict) or not position(obj.get("p")):
        return None
    kind = obj.get("k")
    bounds = KIND_STATE_BOUNDS.get(kind)
    if bounds is None:
        return None
    state = obj.get("s")
    if type(state) is not int or not bounds[0] <= state <= bounds[1]:
        return None
    out = dict(k=kind, p=pose(obj["p"]), s=state)
    code = clean_code(obj.get("code", ""))
    if code:
        out["code"] = code
    if kind == "train" and type(obj.get("move")) is int and TM_STOP <= obj["move"] <= TM_BACK:
        out["move"] = obj["move"]
    if kind == "door":
        if type(obj.get("blocked")) is bool:
            out["blocked"] = obj["blocked"]
        if type(obj.get("locked")) is bool:
            out["locked"] = obj["locked"]
    if kind == "window" and type(obj.get("boarded")) is bool:
        out["boarded"] = obj["boarded"]
    if kind == "locker":
        occ = obj.get("occupant")
        if occ == "" or steam_id(occ):
            out["occupant"] = occ
    if kind == "cart":
        cg = obj.get("cart_goods")
        if isinstance(cg, list) and len(cg) <= 32 and all(isinstance(x, str) and ID.fullmatch(x) for x in cg):
            out["cart_goods"] = sorted(set(cg))
        if type(obj.get("checked_out")) is bool:
            out["checked_out"] = obj["checked_out"]
    return out


def valid_counter(n):
    return type(n) is int and 0 <= n < 2**53


def steam_id(s):
    return isinstance(s, str) and len(s) == 17 and s.isascii() and s.isdecimal() and (
        76561197960265728 < int(s) < 76561202255233024)


def _scrub_pii(value, label_fn):
    if isinstance(value, str):
        return label_fn(value) if steam_id(value) else value
    if isinstance(value, dict):
        return {(_scrub_pii(k, label_fn) if isinstance(k, str) else k): _scrub_pii(v, label_fn)
                for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_scrub_pii(v, label_fn) for v in value]
    return value


def _readback_values(obj):
    kind = obj["k"]
    if kind == "cart":
        return {"cart_pos": obj["p"]["a"]}
    values = {"s": obj["s"]}
    field = {"door": "blocked", "train": "move"}.get(kind)
    if field and field in obj:
        values[field] = obj[field]
    return values


def compute_state_hash(view: dict) -> str:
    """Compute a deterministic 16-hex SHA-256 digest of authoritative world state."""
    objects = view.get("objects") or {}
    obj_digest = [
        (key, obj.get("k"), obj.get("s"), obj.get("v"), obj.get("owner", ""))
        for key, obj in sorted(objects.items())
    ]
    flags = sorted((view.get("flags") or {}).items())
    keyring = sorted(view.get("keyring") or ())
    lockers = sorted((view.get("lockers") or {}).items())
    cart_pusher = sorted((view.get("cart_pusher") or {}).items())
    removed = sorted((view.get("removed") or {}).items())
    barrier = view.get("barrier")
    barrier_digest = None
    if isinstance(barrier, dict):
        barrier_digest = (
            barrier.get("transition_id", ""),
            barrier.get("epoch", 0),
            barrier.get("boundary_id", ""),
            barrier.get("state", ""),
            sorted(barrier.get("ready") or ()),
            sorted(barrier.get("loaded") or ()),
            sorted(barrier.get("acked") or ()),
            sorted(barrier.get("delayed") or ()),
        )
    payload = {
        "map": view.get("map", ""),
        "epoch": view.get("epoch", 0),
        "flags": flags,
        "keyring": keyring,
        "lockers": lockers,
        "cart_pusher": cart_pusher,
        "removed": removed,
        "barrier": barrier_digest,
        "objects": obj_digest,
    }
    raw = json.dumps(payload, separators=(",", ":"), sort_keys=True).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()[:16]


def emote_id(value):
    return value if type(value) is int and value in (1, 2) else 0


def skin_id(value):
    return value if type(value) is int and 1 <= value <= 7 else 0


def encode_motion(room, seq, epoch, players, neighbor=None, *, emotes=True, skins=True, pumps=True, rattical=True):
    payload = bytearray(MOTION_HEADER.pack(bytes.fromhex(room), seq, epoch,
                                            len(players) + (neighbor is not None)))
    for who, player in players.items():
        p = player["p"]
        flags = int(player["cut"])
        if emotes and not flags and not player.get("underwater"):
            flags = emote_id(player.get("emote")) << 1
        if pumps and not flags and player.get("pump") is True:
            flags |= 64
        if skins:
            skin = skin_id(player.get("skin"))
            if skin != 7 or rattical:
                flags |= skin << 3
        payload += MOTION_POSE.pack(int(who), p["x"], p["y"], p["z"], p["a"], flags)
    if neighbor is not None:
        p = neighbor
        payload += MOTION_POSE.pack(0, p["x"], p["y"], p["z"], p["a"], 0)
    return bytes(payload)


def decode_motion(data, room):
    if not room or not MOTION_HEADER.size <= len(data) <= MOTION_HEADER.size + 17 * MOTION_POSE.size:
        return None
    identity, seq, epoch, count = MOTION_HEADER.unpack_from(data)
    if (identity.hex() != room or not valid_counter(seq) or not valid_counter(epoch)
            or len(data) != MOTION_HEADER.size + count * MOTION_POSE.size):
        return None
    players, neighbor = {}, None
    for who, x, y, z, a, flags in MOTION_POSE.iter_unpack(memoryview(data)[MOTION_HEADER.size:]):
        p = dict(x=x, y=y, z=z, a=a)
        if not position(p) or flags & 128 or (flags & 64 and flags & 7) or (flags & 7) not in (0, 1, 2, 4):
            return None
        if who == 0:
            if neighbor is not None or flags:
                return None
            neighbor = p
        else:
            who = str(who)
            if not steam_id(who) or who in players or len(players) >= 16:
                return None
            players[who] = dict(p=p, cut=bool(flags & 1))
            if flags & 6:
                players[who]["emote"] = (flags & 6) >> 1
            if flags & 56:
                players[who]["skin"] = flags >> 3 & 7
            if flags & 64:
                players[who]["pump"] = True
    return seq, epoch, players, neighbor


def _clean_barrier(raw):
    if not isinstance(raw, dict):
        return None
    tid = raw.get("transition_id")
    state = raw.get("state")
    if (not isinstance(tid, str) or not 1 <= len(tid) <= 64
            or state not in ("waiting", "proceeding", "completed")
            or not valid_counter(raw.get("epoch"))):
        return None
    boundary_id = raw.get("boundary_id", "")
    if not isinstance(boundary_id, str) or len(boundary_id) > 64:
        boundary_id = ""
    target_map = raw.get("target_map", "")
    if not isinstance(target_map, str) or (target_map and target_map not in MAPS):
        target_map = ""
    timeout_s = raw.get("timeout_s", BARRIER_DEFAULT_TIMEOUT)
    if not number(timeout_s, 300) or timeout_s < 0:
        timeout_s = BARRIER_DEFAULT_TIMEOUT
    remaining_s = raw.get("remaining_s", 0.0)
    if not number(remaining_s, 300) or remaining_s < 0:
        remaining_s = 0.0

    def _id_list(key):
        vals = raw.get(key)
        if not isinstance(vals, list) or len(vals) > 16:
            return []
        return sorted({v for v in vals if steam_id(v)})

    return {
        "transition_id": tid,
        "epoch": raw["epoch"],
        "boundary_id": boundary_id,
        "target_map": target_map,
        "participants": _id_list("participants"),
        "ready": _id_list("ready"),
        "loaded": _id_list("loaded"),
        "acked": _id_list("acked"),
        "delayed": _id_list("delayed"),
        "timeout_s": round(float(timeout_s), 2),
        "remaining_s": round(float(remaining_s), 2),
        "state": state,
    }


def _clean_ack(raw):
    if not isinstance(raw, dict):
        return None
    req_id = raw.get("req_id")
    ok = raw.get("ok")
    code = raw.get("code")
    obj_id = raw.get("obj_id", "")
    rev = raw.get("rev", 0)
    if (not valid_counter(req_id) or type(ok) is not bool
            or not isinstance(code, str) or not 1 <= len(code) <= 48
            or not isinstance(obj_id, str) or (obj_id and not ID.fullmatch(obj_id))
            or not valid_counter(rev)):
        return None
    out = dict(req_id=req_id, ok=ok, code=code, obj_id=obj_id, rev=rev)
    state = raw.get("state")
    if isinstance(state, dict):
        item = clean_item(state)
        if item and valid_counter(state.get("v")) and (state.get("owner", "") == "" or steam_id(state.get("owner"))):
            out["state"] = dict(item, owner=state.get("owner", ""), v=state["v"])
    return out


class World:
    def __init__(self, *, sync_logger=None):
        self.map = ""
        self.epoch = 0
        self.players = {}
        self.objects = {}
        self.flags = {}
        self.latched_flags: dict[str, bool] = {}
        self.neighbor = None
        self.neighbor_state = NS_IDLE
        self.checkpoint = None
        self.revision = 0
        self.keys_version = 0
        self.authored = {}
        # Throwing mechanics (#29) + upgraded lease (#7)
        self.held = {}
        self.flights = {}
        self.impacts = {}
        self.last_impact = {}
        self.impact_serial = 0
        # Phase 3 world authority subsystems
        self.keyring: set[str] = set()
        self.lockers: dict[str, str] = {}       # locker_id -> steam_id
        self.cart_pusher: dict[str, str] = {}   # cart_id -> steam_id
        self.removed: dict[str, int] = {}       # obj_id -> removal_rev
        self.barrier: dict | None = None
        self._barrier_started: float = 0.0
        self.recoveries: dict[str, dict] = {}   # steam_id -> {seq, reason, spawn, dropped, acked}
        self.recovery_serial = 0
        self.fallback_spawns: dict[str, dict] = {}  # obj_id -> safe pose
        self.last_safe_pose: dict[str, dict] = {}   # steam_id -> safe pose
        self.spawn_serial = 0
        self.applied_reqs: dict[str, OrderedDict] = {}  # steam_id -> OrderedDict[req_id, ack]
        self.pending_acks: dict[str, list[dict]] = {}   # steam_id -> list[ack]
        self.rejected_mutations = 0
        self._sample_rejections_at = {}
        self._motion_trace_at = {}
        self._shotgun_cooldowns: dict[str, float] = {}
        self.mods = {"teammate_collision": True}
        self._sync_logger = sync_logger

    def _emit_sync(self, event: str, *, req_id=None, obj_id: str = "", before=None, after=None,
                   outcome: str = "ok", actor: str = "", extra=None) -> None:
        if callable(self._sync_logger):
            self._sync_logger(
                event, epoch=self.epoch, rev=self.revision, req_id=req_id,
                obj_id=obj_id, before=before, after=after, outcome=outcome,
                actor=actor, extra=extra,
            )

    def _record_rejection(self, who: str, code: str, *, obj_id: str = "", req_id=None,
                          before=None, extra=None) -> None:
        self.rejected_mutations += 1
        if req_id is None:
            now = time.monotonic()
            key = who, code
            if now < self._sample_rejections_at.get(key, 0):
                return
            self._sample_rejections_at[key] = now + 5.0
        self._emit_sync(
            "reject", req_id=req_id, obj_id=obj_id, before=before,
            after=None, outcome=code, actor=who, extra=extra,
        )

    def _reset_map_state(self) -> None:
        self.objects.clear()
        self.players.clear()
        self.flags.clear()
        self.latched_flags.clear()
        self._sample_rejections_at.clear()
        self._motion_trace_at.clear()
        self._shotgun_cooldowns.clear()
        self.authored.clear()
        self.held.clear()
        self.flights.clear()
        self.impacts.clear()
        self.last_impact.clear()
        self.keyring.clear()
        self.lockers.clear()
        self.cart_pusher.clear()
        self.removed.clear()
        self.recoveries.clear()
        self.fallback_spawns.clear()
        self.last_safe_pose.clear()
        self.applied_reqs.clear()
        self.pending_acks.clear()
        self.barrier = None
        self._barrier_started = 0.0
        self.spawn_serial = 0
        self.checkpoint = self.neighbor = None
        self.neighbor_state = NS_IDLE
        self.keys_version += 1

    def _safe_drop_pose(self, who: str, key: str) -> dict:
        player = self.players.get(who)
        if player and not player.get("cut") and is_safe_pose(player.get("p"), player.get("underwater", False)):
            return pose(player["p"])
        for candidate in (
            self.last_safe_pose.get(who),
            self.fallback_spawns.get(key),
            self.checkpoint,
            DEFAULT_SAFE_SPAWN,
        ):
            if candidate and is_safe_pose(candidate):
                return pose(candidate)
        return dict(DEFAULT_SAFE_SPAWN)

    def _release_player_leases(self, who: str) -> tuple[int, list[str]]:
        released_ids = []
        for key, obj in self.objects.items():
            if obj["owner"] == who:
                drop_p = self._safe_drop_pose(who, key)
                obj.update(owner="", s=0, v=obj["v"] + 1, p=drop_p)
                released_ids.append(key)
        for locker_id, occ in list(self.lockers.items()):
            if occ == who:
                del self.lockers[locker_id]
                obj = self.objects.get(locker_id)
                if obj is not None:
                    obj["occupant"] = ""
                    obj["v"] += 1
        for cart_id, pusher in list(self.cart_pusher.items()):
            if pusher == who:
                del self.cart_pusher[cart_id]
                obj = self.objects.get(cart_id)
                if obj is not None:
                    obj["s"] = 0
                    obj["v"] += 1
        return len(released_ids), released_ids

    def leave(self, who):
        had_leases = who in self.lockers.values() or who in self.cart_pusher.values()
        released, released_ids = self._release_player_leases(who)
        player = self.players.pop(who, None)
        self.held.pop(who, None)
        self.impacts.pop(who, None)
        self.last_impact.pop(who, None)
        self.last_safe_pose.pop(who, None)
        self.recoveries.pop(who, None)
        self.applied_reqs.pop(who, None)
        self.pending_acks.pop(who, None)
        self._shotgun_cooldowns.pop(who, None)
        for key, flight in list(self.flights.items()):
            if flight["who"] == who:
                self.end_flight(key, "player_left")
        barrier_changed = False
        if self.barrier and self.barrier["state"] in ("waiting", "proceeding"):
            for field in ("participants", "ready", "loaded", "acked", "delayed"):
                if who in self.barrier[field]:
                    self.barrier[field].remove(who)
                    barrier_changed = True
            if barrier_changed:
                self._check_barrier_progress(time.monotonic())
        if player or released or had_leases or barrier_changed:
            self.revision += 1
            _log(logging.INFO, "INFO", "World player left released_objects=%d", released)
            self._emit_sync("player_leave", outcome="ok", actor=who,
                            extra={"released_count": released, "released": released_ids[:32]})

    def start_flight(self, key, who, origin, now, speed):
        self.flights[key] = dict(
            who=who, origin=origin, started=now, last_move=now,
            until=now + THROW_LEASE_SETTLE, max_until=now + THROW_LEASE_MAX,
        )
        self.objects[key]["thrower"] = who
        self._emit_sync("throw_start", obj_id=key, actor=who,
                        after={"speed": speed, "settle_s": THROW_LEASE_SETTLE, "max_s": THROW_LEASE_MAX})

    def end_flight(self, key, reason="settled"):
        flight = self.flights.pop(key, None)
        obj = self.objects.get(key)
        if obj and obj.pop("thrower", None):
            obj["v"] += 1
            self.revision += 1
        if flight:
            self._emit_sync("throw_end", obj_id=key, outcome=reason, actor=flight["who"])

    def expire_impacts(self, now):
        for key, flight in list(self.flights.items()):
            if now >= flight["until"] or now >= flight["max_until"]:
                self.end_flight(key, "cap" if now >= flight["max_until"] else "lease_expired")
        for who, (_, until) in list(self.impacts.items()):
            if now >= until:
                del self.impacts[who]
                self.revision += 1
        self.tick_barrier(now)

    def throw_hit(self, key, shooter, start, end, now):
        target = None
        earliest = 2
        for who, player in self.players.items():
            if (who == shooter or player["cut"] or
                    now - self.last_impact.get(who, -IMPACT_COOLDOWN) < IMPACT_COOLDOWN):
                continue
            along = contact(start, end, player["p"])
            if along is not None and along < earliest:
                target, earliest = who, along
        if target is None:
            return
        self.end_flight(key, "impact")
        self.impact_serial += 1
        self.last_impact[target] = now
        dx, dy = end["x"] - start["x"], end["y"] - start["y"]
        length = max(1, math.hypot(dx, dy))
        drop = self.held.get(target, "")
        held = self.objects.get(drop)
        if not held or held["owner"] != target:
            drop = ""
        else:
            p = self._safe_drop_pose(target, drop)
            held.update(owner="", s=0, v=held["v"] + 1, p=dict(p, z=round(p["z"] + 22, 1)))
            self.held.pop(target, None)
        self.impacts[target] = (dict(n=self.impact_serial, drop=drop, x=dx / length, y=dy / length),
                                now + IMPACT_TIME)
        self.revision += 1
        self._emit_sync("throw_hit", obj_id=key, outcome="knockdown", actor=shooter,
                        extra={"target": target, "impact_seq": self.impact_serial, "drop": drop})

    def register_spawn(self, kind: str, p: dict, state: int = 0, owner: str = "",
                       *, code: str = "", host_authored: bool = True) -> str | None:
        if len(self.objects) >= MAX_OBJECTS:
            return None
        bounds = KIND_STATE_BOUNDS.get(kind)
        if bounds is None or not position(p) or type(state) is not int or not bounds[0] <= state <= bounds[1]:
            return None
        self.spawn_serial += 1
        key = f"spawn:{self.epoch}:{self.spawn_serial}"
        clean_p = pose(p)
        obj = dict(k=kind, p=clean_p, s=state, owner=owner if steam_id(owner) else "", v=1)
        cleaned_code = clean_code(code)
        if cleaned_code:
            obj["code"] = cleaned_code
        self.objects[key] = obj
        self.removed.pop(key, None)
        if is_safe_pose(clean_p):
            self.fallback_spawns[key] = clean_p
        if host_authored:
            self.authored[key] = 1
        self.keys_version += 1
        self.revision += 1
        self._emit_sync("register_spawn", obj_id=key, after={"k": kind, "s": state}, outcome="ok")
        return key

    def remove_object(self, key: str) -> bool:
        obj = self.objects.pop(key, None)
        if obj is None:
            return False
        self.flights.pop(key, None)
        self.lockers.pop(key, None)
        self.cart_pusher.pop(key, None)
        self.authored.pop(key, None)
        self.fallback_spawns.pop(key, None)
        self.keys_version += 1
        self.revision += 1
        self.removed[key] = self.revision
        if len(self.removed) > MAX_REMOVED_TOMBSTONES:
            oldest = min(self.removed, key=self.removed.get)
            self.removed.pop(oldest, None)
        self._emit_sync("remove_object", obj_id=key, before={"k": obj["k"], "s": obj["s"]}, outcome="ok")
        return True

    # ------------------------------------------------------------------
    # Keyring, Cutscene Barriers, Personal Catch & Host Team Reset
    # ------------------------------------------------------------------

    def add_keyring_code(self, code: str, *, bump_revision: bool = True) -> bool:
        cleaned = clean_code(code)
        if not cleaned or cleaned in self.keyring:
            return False
        self.keyring.add(cleaned)
        if bump_revision:
            self.revision += 1
        self._emit_sync("keyring_add", obj_id=cleaned, after=cleaned, outcome="ok")
        return True

    def _has_key_for_lock(self, who: str, lock_obj: dict, supplied_code: str = "") -> bool:
        required = clean_code(lock_obj.get("code", "")) or clean_code(supplied_code)
        if not required:
            return True
        req_lower = required.lower()
        if any(c.lower() == req_lower or "universal" in c.lower() for c in self.keyring):
            return True
        for key_id, obj in self.objects.items():
            if obj["owner"] == who and obj["k"] in ("key", "item"):
                c = infer_key_code(key_id, obj).lower()
                if c and (c == req_lower or "universal" in c):
                    return True
        return False

    def start_barrier(self, transition_id: str, *, boundary_id: str = "", target_map: str = "",
                      timeout_s: float = BARRIER_DEFAULT_TIMEOUT, initiator: str = "",
                      now: float | None = None) -> dict:
        if now is None:
            now = time.monotonic()
        participants = sorted(self.players.keys())
        if steam_id(initiator) and initiator not in participants:
            participants.append(initiator)
            participants.sort()
        ready = [initiator] if steam_id(initiator) and initiator in participants else []
        state = "proceeding" if participants and len(ready) == len(participants) else "waiting"
        self.barrier = {
            "transition_id": str(transition_id)[:64],
            "epoch": self.epoch,
            "boundary_id": str(boundary_id)[:64],
            "target_map": target_map if target_map in MAPS else "",
            "participants": participants,
            "ready": ready,
            "loaded": [],
            "acked": [],
            "delayed": [],
            "timeout_s": round(max(1.0, float(timeout_s)), 2),
            "remaining_s": round(max(1.0, float(timeout_s)), 2) if state == "waiting" else 0.0,
            "state": state,
        }
        self._barrier_started = now
        self.revision += 1
        self._emit_sync("barrier_start", obj_id=self.barrier["transition_id"],
                        after={"state": state, "boundary_id": self.barrier["boundary_id"]},
                        outcome="ok", actor=initiator)
        return self.barrier

    def _check_barrier_progress(self, now: float) -> None:
        b = self.barrier
        if not b:
            return
        if b["state"] == "waiting":
            elapsed = max(0.0, now - self._barrier_started)
            remaining = max(0.0, b["timeout_s"] - elapsed)
            b["remaining_s"] = round(remaining, 2)
            all_ready = bool(b["participants"]) and all(p in b["ready"] for p in b["participants"])
            if all_ready:
                b["state"] = "proceeding"
                b["remaining_s"] = 0.0
                self.revision += 1
                self._emit_sync("barrier_proceed", obj_id=b["transition_id"], outcome="all_ready")
            elif elapsed >= b["timeout_s"]:
                delayed = sorted(set(b["delayed"]) | {p for p in b["participants"] if p not in b["ready"]})
                b["delayed"] = delayed
                b["state"] = "proceeding"
                b["remaining_s"] = 0.0
                self.revision += 1
                self._emit_sync("barrier_timeout", obj_id=b["transition_id"], outcome="timeout_proceed",
                                extra={"delayed_count": len(delayed)})
        if b["state"] == "proceeding":
            active = [p for p in b["participants"] if p not in b["delayed"]]
            if active and all(p in b["acked"] for p in active):
                b["state"] = "completed"
                self.revision += 1
                self._emit_sync("barrier_complete", obj_id=b["transition_id"], outcome="completed")

    def tick_barrier(self, now: float) -> None:
        if self.barrier and self.barrier["state"] == "waiting":
            self._check_barrier_progress(now)

    def note_player_joined_during_barrier(self, who: str) -> None:
        b = self.barrier
        if not b or not steam_id(who):
            return
        if who in b["participants"] or who in b["delayed"]:
            return
        if b["state"] == "waiting":
            b["participants"] = sorted(set(b["participants"]) | {who})
            self.revision += 1
        elif b["state"] in ("proceeding", "completed"):
            b["delayed"] = sorted(set(b["delayed"]) | {who})
            self.revision += 1
            self._emit_sync("barrier_late_join", obj_id=b["transition_id"], outcome="queued_delayed", actor=who)

    def update_barrier(self, who: str, transition_id: str, phase: str = "ready",
                       *, boundary_id: str = "", target_map: str = "", now: float | None = None) -> tuple[bool, str]:
        if now is None:
            now = time.monotonic()
        if phase not in ("ready", "loaded", "acked"):
            return False, "invalid_intent"
        if not self.barrier or self.barrier["state"] == "completed":
            if not transition_id:
                return False, "invalid_intent"
            self.start_barrier(transition_id, boundary_id=boundary_id, target_map=target_map,
                               initiator=who, now=now)
            if phase != "ready":
                if who not in self.barrier[phase]:
                    self.barrier[phase] = sorted(set(self.barrier[phase]) | {who})
                    self._check_barrier_progress(now)
            return True, "ok"
        b = self.barrier
        if transition_id and transition_id != b["transition_id"]:
            return False, "cutscene_barrier"
        if who not in b["participants"] and who not in b["delayed"]:
            self.note_player_joined_during_barrier(who)
        if phase == "ready" and who in b["delayed"]:
            # Delayed/late-joiner caught up; keep them marked ready for safe checkpoint entry
            pass
        if who not in b[phase]:
            b[phase] = sorted(set(b[phase]) | {who})
            self.revision += 1
        if phase in ("loaded", "acked") and who not in b["ready"] and who not in b["delayed"]:
            b["ready"] = sorted(set(b["ready"]) | {who})
        self._check_barrier_progress(now)
        self._emit_sync("barrier_" + phase, obj_id=b["transition_id"], outcome="ok", actor=who)
        return True, "ok"

    def request_catch(self, target: str, reason: str = "neighbor", *, now: float | None = None) -> dict | None:
        if not steam_id(target) or target not in self.players:
            return None
        # A natural catch and a pause request can arrive with distinct request IDs.
        # Preserve the original drop list and sequence until that pawn confirms.
        pending = self.recoveries.get(target)
        if pending and not pending["acked"]:
            return pending
        if self.players[target].get("cut") or (self.barrier and self.barrier["state"] == "proceeding"):
            return None
        if reason not in RECOVERY_REASONS:
            reason = "neighbor"
        self.held.pop(target, None)
        self.impacts.pop(target, None)
        for key, flight in list(self.flights.items()):
            if flight["who"] == target:
                self.end_flight(key, "player_caught")
        _, dropped_ids = self._release_player_leases(target)
        spawn = None
        for candidate in (self.checkpoint, self.last_safe_pose.get(target), DEFAULT_SAFE_SPAWN):
            if candidate and is_safe_pose(candidate):
                spawn = pose(candidate)
                break
        if spawn is None:
            spawn = dict(DEFAULT_SAFE_SPAWN)
        self.players[target] = dict(p=spawn, cut=False, underwater=False)
        self.recovery_serial += 1
        rec = {
            "seq": self.recovery_serial,
            "reason": reason,
            "spawn": spawn,
            "dropped": dropped_ids,
            "acked": False,
        }
        self.recoveries[target] = rec
        self.revision += 1
        self._emit_sync("personal_catch", outcome="ok", actor=target,
                        after={"reason": reason, "dropped": len(dropped_ids), "seq": rec["seq"], "spawn": spawn})
        return rec

    def ack_recovery(self, who: str, recovery_seq: int) -> bool:
        rec = self.recoveries.get(who)
        if not rec or not valid_counter(recovery_seq) or rec["seq"] != recovery_seq:
            return False
        if not rec.get("acked"):
            rec["acked"] = True
            self.revision += 1
            self._emit_sync("ack_recovery", outcome="ok", actor=who, after={"seq": recovery_seq})
        return True

    def team_reset(self) -> int:
        saved_map = self.map
        saved_checkpoint = pose(self.checkpoint) if is_safe_pose(self.checkpoint) else None
        spawn = saved_checkpoint or dict(DEFAULT_SAFE_SPAWN)
        saved_players = {who: dict(p=dict(spawn), cut=False, underwater=False)
                         for who in self.players}
        self.epoch += 1
        self._reset_map_state()
        self.map = saved_map
        self.checkpoint = saved_checkpoint
        self.players = saved_players
        for who in sorted(saved_players):
            self.recovery_serial += 1
            self.recoveries[who] = {
                "seq": self.recovery_serial,
                "reason": "force_death",
                "spawn": dict(spawn),
                "dropped": [],
                "acked": False,
            }
        self.revision += 1
        self._emit_sync("team_reset", outcome="ok",
                        after={"epoch": self.epoch, "map": self.map, "spawn": spawn})
        return self.epoch

    # ------------------------------------------------------------------
    # Host-Authoritative Intent -> State ACK Processor (NEVER "toggle")
    # ------------------------------------------------------------------

    def _make_ack(self, req_id: int, ok: bool, code: str, obj_id: str = "", obj: dict | None = None) -> dict:
        ack = {
            "req_id": req_id,
            "ok": ok,
            "code": code,
            "obj_id": obj_id,
            "rev": obj["v"] if isinstance(obj, dict) and valid_counter(obj.get("v")) else self.revision,
        }
        if isinstance(obj, dict):
            ack["state"] = dict(obj)
        return ack

    def _cache_ack(self, who: str, ack: dict) -> dict:
        if who:
            cache = self.applied_reqs.setdefault(who, OrderedDict())
            req_id = ack["req_id"]
            cache[req_id] = ack
            if len(cache) > MAX_ACKS_HISTORY:
                cache.popitem(last=False)
            queue = self.pending_acks.setdefault(who, [])
            queue.append(ack)
            if len(queue) > MAX_ACKS_HISTORY:
                del queue[:-MAX_ACKS_HISTORY]
        return ack

    def drain_acks(self, who: str) -> list[dict]:
        return self.pending_acks.pop(who, [])

    def apply_intent(self, who: str, raw: dict, host: bool, *, now: float | None = None) -> dict:
        if now is None:
            now = time.monotonic()
        if not isinstance(raw, dict):
            self._record_rejection(who, "invalid_intent")
            return self._make_ack(0, False, "invalid_intent")
        req_id = raw.get("req_id")
        if not valid_counter(req_id):
            self._record_rejection(who, "invalid_intent")
            return self._make_ack(0, False, "invalid_intent")
        # Idempotent replay check
        existing = self.applied_reqs.get(who, {}).get(req_id)
        if existing is not None:
            return existing

        intent = raw.get("intent")
        obj_id = raw.get("obj_id", "")
        args = raw.get("args")
        if not isinstance(args, dict):
            args = {}
        expected_rev = raw.get("expected_rev", 0)
        intent_epoch = raw.get("epoch", self.epoch)

        def reject(code: str, obj: dict | None = None) -> dict:
            log_id = obj_id if isinstance(obj_id, str) and ID.fullmatch(obj_id) else ""
            log_intent = intent if isinstance(intent, str) and re.fullmatch(r"[a-z_]{1,48}", intent) else ""
            self._record_rejection(who, code, obj_id=log_id,
                                   req_id=req_id, before=obj["s"] if isinstance(obj, dict) else None,
                                   extra={"intent": log_intent})
            return self._cache_ack(who, self._make_ack(req_id, False, code,
                                                       obj_id if isinstance(obj_id, str) and ID.fullmatch(obj_id) else "",
                                                       obj))

        if not isinstance(intent, str) or intent == "toggle":
            return reject("invalid_intent")
        if not valid_counter(intent_epoch) or intent_epoch != self.epoch:
            return reject("wrong_epoch")
        if not isinstance(obj_id, str) or (obj_id and not ID.fullmatch(obj_id)):
            return reject("invalid_intent")

        player = self.players.get(who)
        in_cut = bool(player and player.get("cut"))

        # --- Non-object / session-wide intents ---
        if intent == "barrier_ready":
            tid = str(args.get("transition_id", ""))[:64]
            phase = str(args.get("phase", "ready"))
            boundary_id = str(args.get("boundary_id", ""))[:64]
            target_map = str(args.get("target_map", ""))
            ok, code = self.update_barrier(who, tid, phase, boundary_id=boundary_id,
                                           target_map=target_map, now=now)
            if not ok:
                return reject(code)
            return self._cache_ack(who, self._make_ack(req_id, True, "ok", obj_id))

        if intent == "request_catch":
            target = args.get("player_id") or who
            if target != who:
                return reject("host_only")
            reason = str(args.get("reason", "neighbor"))
            rec = self.request_catch(target, reason, now=now)
            if rec is None:
                return reject("invalid_intent")
            return self._cache_ack(who, self._make_ack(req_id, True, "ok", obj_id))

        if intent == "shotgun_kill":
            target = str(args.get("target_id", ""))
            if not steam_id(target) or target == who or target not in self.players:
                return reject("invalid_intent")
            last_shot = self._shotgun_cooldowns.get(who)
            if last_shot is not None and (now - last_shot) < SHOTGUN_KILL_COOLDOWN:
                return reject("cooldown")
            rec = self.request_catch(target, reason="shotgun", now=now)
            if rec is None:
                return reject("invalid_intent")
            self._shotgun_cooldowns[who] = now
            return self._cache_ack(who, self._make_ack(req_id, True, "ok", obj_id))

        if intent == "ack_recovery":
            rec_seq = args.get("recovery_seq")
            if not self.ack_recovery(who, rec_seq):
                return reject("invalid_intent")
            return self._cache_ack(who, self._make_ack(req_id, True, "ok", obj_id))

        if intent == "add_keyring":
            code_val = clean_code(args.get("code", ""))
            if not code_val:
                return reject("invalid_intent")
            self.add_keyring_code(code_val)
            return self._cache_ack(who, self._make_ack(req_id, True, "ok", obj_id))

        if intent == "register_spawn":
            kind = raw.get("kind") or args.get("kind")
            p = args.get("p")
            state = args.get("s", 0)
            code_val = args.get("code", "")
            spawn_id = self.register_spawn(kind, p, state, code=code_val, host_authored=host)
            if not spawn_id:
                return reject("invalid_intent")
            return self._cache_ack(who, self._make_ack(req_id, True, "ok", spawn_id, self.objects[spawn_id]))

        # --- Object-scoped intents ---
        if not obj_id:
            return reject("unknown_object")
        old = self.objects.get(obj_id)
        if old is None:
            return reject("unknown_object")

        if intent == "remove_object":
            if not host:
                return reject("host_only", old)
            self.remove_object(obj_id)
            return self._cache_ack(who, self._make_ack(req_id, True, "ok", obj_id))

        # Cutscene barrier guard for guests on gameplay objects
        if not host and in_cut and intent not in ("locker_exit", "cart_release"):
            return reject("cutscene_barrier", old)
        if not host and self.barrier and self.barrier["state"] == "proceeding" and intent not in ("locker_exit", "cart_release"):
            return reject("cutscene_barrier", old)

        # Expected revision check (when caller provided > 0)
        if expected_rev and (not valid_counter(expected_rev) or expected_rev != old["v"]):
            return reject("stale_rev", old)

        kind = old["k"]
        if raw.get("kind") and raw["kind"] != kind:
            return reject("invalid_intent", old)

        # Generous / door-aware distance bounds for guests
        if not host and player is not None and intent not in ("locker_exit", "cart_release", "drop_item"):
            max_dist = (INTERACT_DISTANCE_CART if kind == "cart"
                        else INTERACT_DISTANCE_DOOR if kind in ("door", "lock", "locker", "cupboard", "tumbler", "vent", "openable")
                        else INTERACT_DISTANCE_DEFAULT)
            if old["owner"] != who and distance(player["p"], old["p"]) > max_dist:
                return reject("out_of_range", old)

        before_state = {"s": old["s"], "owner": old["owner"], "v": old["v"]}

        def commit(outcome: str = "ok") -> dict:
            old["v"] += 1
            if host:
                self.authored[obj_id] = old["v"]
            self.revision += 1
            extra = None
            if kind in SYNC_READBACK_KINDS:
                extra = {"kind": kind, "object_rev": old["v"], "expected": _readback_values(old)}
            if kind == "cart":
                extra["goods_count"] = len(old.get("cart_goods", []))
                extra["checked_out"] = old.get("checked_out", False)
            self._emit_sync(intent, req_id=req_id, obj_id=obj_id, before=before_state,
                            after={"s": old["s"], "owner": old["owner"], "v": old["v"]},
                            outcome=outcome, actor=who, extra=extra)
            return self._cache_ack(who, self._make_ack(req_id, True, "ok", obj_id, old))

        # --- Specific intent handlers ---
        if intent == "set_door_state":
            if kind not in ("door", "cupboard", "locker"):
                return reject("invalid_intent", old)
            target_s = args.get("state")
            if type(target_s) is not int or target_s not in DOOR_STATES:
                return reject("invalid_state", old)
            if not host and kind == "door" and target_s in (DS_OPEN, DS_OPENING):
                if old.get("locked"):
                    return reject("door_locked", old)
                if old.get("blocked"):
                    return reject("door_blocked", old)
            old["s"] = target_s
            return commit()

        if intent == "set_lock_state":
            if kind != "lock":
                return reject("invalid_intent", old)
            target_s = args.get("state")
            if type(target_s) is not int or target_s not in (0, 1):
                return reject("invalid_state", old)
            if not host and target_s == 0:
                return reject("host_only", old)
            if target_s == 1 and not host:
                if not self._has_key_for_lock(who, old, str(args.get("code", ""))):
                    return reject("missing_key", old)
            old["s"] = target_s
            return commit()

        if intent == "set_tumbler_state":
            if kind != "tumbler":
                return reject("invalid_intent", old)
            target_s = args.get("state")
            if type(target_s) is not int or target_s not in TUMBLER_STATES:
                return reject("invalid_state", old)
            old["s"] = target_s
            return commit()

        if intent == "set_vent_state":
            if kind != "vent":
                return reject("invalid_intent", old)
            target_s = args.get("state")
            bounds = KIND_STATE_BOUNDS["vent"]
            if type(target_s) is not int or not bounds[0] <= target_s <= bounds[1]:
                return reject("invalid_state", old)
            old["s"] = target_s
            if position(args.get("p")):
                old["p"] = pose(args["p"])
            return commit()

        if intent == "set_openable_state":
            allowed = ("openable", "window", "board", "nail", "umbrella", "trap",
                       "camera", "water", "train", "platform", "moving", "controller", "ability")
            if kind not in allowed:
                return reject("invalid_intent", old)
            target_s = args.get("state")
            bounds = KIND_STATE_BOUNDS[kind]
            if type(target_s) is not int or not bounds[0] <= target_s <= bounds[1]:
                return reject("invalid_state", old)
            old["s"] = target_s
            if kind == "train" and type(args.get("move")) is int and TM_STOP <= args["move"] <= TM_BACK:
                old["move"] = args["move"]
            if kind == "window" and type(args.get("boarded")) is bool:
                old["boarded"] = args["boarded"]
            if kind not in FIXED_POSE_KINDS and position(args.get("p")):
                old["p"] = pose(args["p"])
            return commit()

        if intent == "pickup_item":
            if kind not in CARRIABLE_KINDS:
                return reject("invalid_intent", old)
            if old["owner"] and old["owner"] != who:
                return reject("already_owned", old)
            flight = self.flights.get(obj_id)
            if flight and flight["who"] != who:
                return reject("flight_active", old)
            if flight:
                self.flights.pop(obj_id, None)
                old.pop("thrower", None)
            if is_safe_pose(old["p"]):
                self.fallback_spawns[obj_id] = pose(old["p"])
            code_val = clean_code(args.get("code", "")) or infer_key_code(obj_id, old)
            if code_val and (kind == "key" or KEY_NAME_RE.search(obj_id)):
                old["code"] = code_val
                self.keyring.add(code_val)
            old["owner"] = who
            old["s"] = 1
            return commit()

        if intent == "drop_item":
            if kind not in CARRIABLE_KINDS:
                return reject("invalid_intent", old)
            if old["owner"] != who and not host:
                return reject("not_owner", old)
            drop_p = args.get("p")
            if position(drop_p) and is_safe_pose(drop_p):
                drop_p = pose(drop_p)
            else:
                drop_p = self._safe_drop_pose(who, obj_id)
            if not host and player is not None and distance(player["p"], drop_p) > THROW_STEP:
                drop_p = self._safe_drop_pose(who, obj_id)
            speed = args.get("throw_speed")
            fast = number(speed, 12000) and speed >= THROW_SPEED
            old["owner"] = ""
            old["s"] = 0
            old["p"] = drop_p
            if is_safe_pose(drop_p):
                self.fallback_spawns[obj_id] = drop_p
            if fast and not in_cut and kind in THROWABLE_KINDS:
                origin = player["p"] if player else drop_p
                self.start_flight(obj_id, who, origin, now, speed)
                ack = commit("throw_launch")
                self.throw_hit(obj_id, who, origin, drop_p, now)
                return ack
            return commit()

        if intent == "locker_enter":
            if kind != "locker":
                return reject("invalid_intent", old)
            current = self.lockers.get(obj_id, "")
            if current and current != who:
                return reject("locker_occupied", old)
            # Release any previous locker held by this player
            for other_id, occ in list(self.lockers.items()):
                if occ == who and other_id != obj_id:
                    del self.lockers[other_id]
                    other_obj = self.objects.get(other_id)
                    if other_obj is not None:
                        other_obj["occupant"] = ""
                        other_obj["v"] += 1
            self.lockers[obj_id] = who
            old["occupant"] = who
            return commit()

        if intent == "locker_exit":
            if kind != "locker":
                return reject("invalid_intent", old)
            current = self.lockers.get(obj_id, "")
            if current and current != who and not host:
                return reject("locker_occupied", old)
            self.lockers.pop(obj_id, None)
            old["occupant"] = ""
            return commit()

        if intent == "cart_claim":
            if kind != "cart":
                return reject("invalid_intent", old)
            current = self.cart_pusher.get(obj_id, "")
            if current and current != who:
                return reject("cart_busy", old)
            self.cart_pusher[obj_id] = who
            old["s"] = 1
            return commit()

        if intent == "cart_release":
            if kind != "cart":
                return reject("invalid_intent", old)
            current = self.cart_pusher.get(obj_id, "")
            if current and current != who and not host:
                return reject("cart_busy", old)
            self.cart_pusher.pop(obj_id, None)
            old["s"] = 0
            return commit()

        if intent == "cart_push":
            if kind != "cart":
                return reject("invalid_intent", old)
            current = self.cart_pusher.get(obj_id, "")
            if current and current != who:
                return reject("cart_busy", old)
            cur_pos = args.get("cur_pos")
            if not number(cur_pos):
                return reject("invalid_intent", old)
            self.cart_pusher[obj_id] = who
            new_p = dict(old["p"])
            if position(args.get("p")):
                new_p = pose(args["p"])
            new_p["a"] = round(float(cur_pos), 3)
            old["p"] = new_p
            old["s"] = 1
            return commit()

        if intent == "cart_goods":
            if kind != "cart":
                return reject("invalid_intent", old)
            goods_id = args.get("goods_id")
            action = args.get("action", "add")
            if not isinstance(goods_id, str) or not ID.fullmatch(goods_id) or action not in ("add", "remove"):
                return reject("invalid_intent", old)
            goods_obj = self.objects.get(goods_id)
            if goods_obj is None or goods_obj["k"] != "goods":
                return reject("unknown_object", old)
            if goods_obj["owner"] and goods_obj["owner"] != who and not host:
                return reject("already_owned", old)
            goods_list = list(old.get("cart_goods") or [])
            if action == "add":
                if goods_id not in goods_list:
                    goods_list.append(goods_id)
                    goods_list.sort()
                if goods_obj["owner"] == who or goods_obj["s"]:
                    goods_obj.update(owner="", s=0, p=pose(old["p"]), v=goods_obj["v"] + 1)
            else:
                if goods_id in goods_list:
                    goods_list.remove(goods_id)
            old["cart_goods"] = goods_list
            return commit()

        if intent == "cart_checkout":
            if kind != "cart":
                return reject("invalid_intent", old)
            required = args.get("required", 5)
            if type(required) is not int or not 1 <= required <= 32:
                required = 5
            goods_list = [g for g in (old.get("cart_goods") or []) if g in self.objects]
            old["cart_goods"] = goods_list
            if len(goods_list) < required and not host:
                return reject("cart_incomplete", old)
            old["checked_out"] = True
            self.latched_flags["bAllFound"] = True
            self.latched_flags["HumanFinishedSupermarket"] = True
            self.flags["bAllFound"] = True
            self.flags["HumanFinishedSupermarket"] = True
            return commit("checkout_complete")

        return reject("invalid_intent", old)

    # ------------------------------------------------------------------
    # Legacy Sampled Observation + Intent Processing
    # ------------------------------------------------------------------

    def observe(self, who, frame, host, *, update_motion=True):
        name = frame.get("map")
        if not isinstance(name, str) or name not in MAPS or not position(frame.get("p")):
            _mismatch("Observation rejected reason=invalid_map_or_pos host=%s", host,
                      throttle_key=("obs_invalid", who), interval=2.0)
            self._record_rejection(who, "wrong_map")
            return False
        if host and name != self.map:
            old_map = self.map
            self.epoch += 1
            self.map = name
            self._reset_map_state()
            self.revision += 1
            _log(logging.INFO, "INFO", "Host map transition old_map=%s new_map=%s epoch=%d",
                 old_map or "<none>", name, self.epoch)
            self._emit_sync("map_transition", after={"old_map": old_map, "new_map": name}, outcome="ok", actor=who)
        if not host and (self.map != name or not valid_counter(frame.get("epoch")) or frame["epoch"] != self.epoch):
            _mismatch("Guest observation rejected reason=map_or_epoch_gap expected_map=%s got_map=%s expected_epoch=%d",
                      self.map, name, self.epoch, throttle_key=("obs_epoch", who), interval=2.0)
            self._record_rejection(who, "wrong_epoch")
            return False
        p = pose(frame["p"])
        cut = frame.get("cut") is True
        underwater = frame.get("underwater") is True
        prev_player = self.players.get(who)
        if prev_player is None:
            self.note_player_joined_during_barrier(who)
        if update_motion or prev_player is None:
            player_entry = dict(p=p, cut=cut)
            if underwater:
                player_entry["underwater"] = True
            self.players[who] = player_entry
        elif not host and prev_player["cut"]:
            cut = True
        if not cut and is_safe_pose(p, underwater):
            self.last_safe_pose[who] = p
        held = frame.get("held")
        if cut or held == "":
            self.held.pop(who, None)
        elif isinstance(held, str) and ID.fullmatch(held):
            self.held[who] = held
        now = time.monotonic()
        self.expire_impacts(now)
        if host:
            n = frame.get("neighbor")
            if update_motion:
                self.neighbor = pose(n) if position(n) else None
            ns = frame.get("neighbor_state")
            if type(ns) is int and NS_IDLE <= ns <= NS_TUTORIAL:
                if ns != self.neighbor_state:
                    self.neighbor_state = ns
                    self.revision += 1
            if not cut and (not self.checkpoint or frame.get("checkpoint") is True):
                checkpoint = frame.get("checkpoint_pose")
                cand = pose(checkpoint) if position(checkpoint) else p
                if is_safe_pose(cand, underwater):
                    self.checkpoint = cand
            flags = frame.get("flags")
            if isinstance(flags, dict):
                updated = {k: v for k, v in flags.items() if k in FLAGS and type(v) is bool}
                updated.update(self.latched_flags)
                if any(obj.get("k") == "cart" and obj.get("checked_out") is True for obj in self.objects.values()):
                    updated["bAllFound"] = True
                    updated["HumanFinishedSupermarket"] = True
                self.flags = updated

        # Process explicit intents first (host-authoritative Intent -> ACK)
        intents = frame.get("intents")
        if isinstance(intents, list):
            for raw_intent in intents[:MAX_INTENTS_PER_FRAME]:
                self.apply_intent(who, raw_intent, host, now=now)

        # Process sampled objects (backward compatible, NO 400 cap, NO 600 skip)
        objects = frame.get("objects")
        if not isinstance(objects, dict):
            return True
        if len(objects) > MAX_OBSERVE_BATCH:
            _log(logging.WARNING, "WARN", "Observation objects capped count=%d limit=%d",
                 len(objects), MAX_OBSERVE_BATCH, throttle_key=("obs_limit", who), interval=5.0)
        processed = 0
        for key, sample in objects.items():
            if processed >= MAX_OBSERVE_BATCH:
                break
            processed += 1
            if not ID.fullmatch(key):
                continue
            item = clean_item(sample)
            if not item:
                self._record_rejection(who, "invalid_state", obj_id=key)
                continue
            old = self.objects.get(key)
            if old is None:
                if host and len(self.objects) < MAX_OBJECTS:
                    owner = who if item["k"] in CARRIABLE_KINDS and item["s"] else ""
                    new_obj = dict(item, owner=owner, v=1)
                    if owner and (item["k"] == "key" or KEY_NAME_RE.search(key)):
                        code_val = infer_key_code(key, item)
                        if code_val:
                            new_obj["code"] = code_val
                            self.add_keyring_code(code_val, bump_revision=False)
                    self.objects[key] = new_obj
                    self.removed.pop(key, None)
                    if is_safe_pose(new_obj["p"]):
                        self.fallback_spawns[key] = pose(new_obj["p"])
                    self.authored[key] = 1
                    self.keys_version += 1
                    self.revision += 1
                elif not host:
                    self._record_rejection(who, "unknown_object", obj_id=key)
                continue
            sample_v = sample.get("v")
            # Fix host v=0/1 init race: if host sends v==0 before receiving first replica
            # and no guest has mutated this actor yet, accept host's initial observation.
            host_init_ok = (host and sample_v == 0 and old["v"] == self.authored.get(key, 0))
            if (not host_init_ok and (not valid_counter(sample_v) or sample_v != old["v"])) or item["k"] != old["k"]:
                _mismatch("Object revision/kind mismatch key=%s expected_v=%d got_v=%s expected_k=%s got_k=%s",
                          key, old["v"], sample_v if valid_counter(sample_v) else "invalid",
                          old["k"], item["k"],
                          throttle_key=("rev", who), interval=5.0)
                self._record_rejection(who, "stale_rev", obj_id=key, before=old["v"])
                continue
            if old["owner"] and old["owner"] != who:
                _mismatch("Object owner conflict key=%s kind=%s s=%d",
                          key, old["k"], item["s"],
                          throttle_key=("owner", who), interval=5.0)
                self._record_rejection(who, "already_owned", obj_id=key, before=old["s"])
                continue
            kind = old["k"]
            flight = self.flights.get(key)
            if flight and flight["who"] != who:
                self._record_rejection(who, "flight_active", obj_id=key)
                continue
            throwable = kind in THROWABLE_KINDS
            speed = sample.get("throw_speed")
            fast = number(speed, 12000) and speed >= THROW_SPEED
            launching = (throwable and not cut and fast and old["owner"] == who and item["s"] == 0
                         and distance(p, item["p"]) <= THROW_STEP)
            flying = bool(flight and throwable and not cut and item["s"] == 0)
            if flying and (distance(old["p"], item["p"]) > THROW_STEP or
                           distance(flight["origin"], item["p"]) > THROW_RANGE):
                self.end_flight(key, "out_of_range")
                self._record_rejection(who, "out_of_range", obj_id=key)
                continue
            if not host:
                if cut:
                    _mismatch("Guest mutation rejected reason=cutscene_barrier key=%s kind=%s",
                              key, kind, throttle_key=("cut", who), interval=5.0)
                    self._record_rejection(who, "cutscene_barrier", obj_id=key)
                    continue
                if kind == "cart" and self.cart_pusher.get(key) != who:
                    _mismatch("Guest mutation rejected reason=cart_not_claimed key=%s s=%d",
                              key, item["s"], throttle_key=("cart", who), interval=5.0)
                    self._record_rejection(who, "cart_not_claimed", obj_id=key)
                    continue
                if kind == "locker":
                    occ = self.lockers.get(key, "")
                    if occ and occ != who:
                        self._record_rejection(who, "locker_occupied", obj_id=key)
                        continue
                dist = distance(p, old["p"])
                max_dist = (INTERACT_DISTANCE_DOOR if kind in ("door", "lock", "locker", "cupboard", "tumbler", "vent", "openable")
                            else INTERACT_DISTANCE_CART if kind == "cart"
                            else 450.0)
                if not old["owner"] and not flying and dist > max_dist:
                    _mismatch("Guest mutation rejected reason=distance_limit key=%s kind=%s dist=%.1f",
                              key, kind, dist, throttle_key=("dist", who), interval=5.0)
                    self._record_rejection(who, "out_of_range", obj_id=key)
                    continue
                if throwable and not flying and not old["owner"] and not item["s"]:
                    _mismatch("Guest mutation rejected reason=item_visibility_drop key=%s kind=%s",
                              key, kind, throttle_key=("vis", who), interval=5.0)
                    self._record_rejection(who, "not_owner", obj_id=key)
                    continue
                if kind == "lock":
                    if not item["s"]:
                        _mismatch("Guest mutation rejected reason=guest_unlock key=%s",
                                  key, throttle_key=("lock", who), interval=5.0)
                        self._record_rejection(who, "host_only", obj_id=key)
                        continue
                    if not self._has_key_for_lock(who, old, item.get("code", "")):
                        self._record_rejection(who, "missing_key", obj_id=key)
                        continue
                if kind in FIXED_POSE_KINDS:
                    item["p"] = old["p"]
                elif not flying and distance(p, item["p"]) > 650:
                    _log(logging.WARNING, "WARN", "Guest object pose clamped key=%s kind=%s dist=%.1f",
                         key, kind, distance(p, item["p"]), throttle_key=("clamp", who), interval=5.0)
                    item["p"] = p

            # Void/underwater recovery for thrown/dropped carriables
            if throwable and not item["s"] and not is_safe_pose(item["p"]):
                item["p"] = self._safe_drop_pose(who, key)

            owner = who if kind in CARRIABLE_KINDS and item["s"] else ""
            if owner and (kind == "key" or KEY_NAME_RE.search(key)):
                code_val = infer_key_code(key, item) or infer_key_code(key, old)
                if code_val:
                    item["code"] = code_val
                    self.add_keyring_code(code_val, bump_revision=False)
            yaw = item["p"]["a"] - old["p"]["a"]
            if kind != "cart":
                yaw = (yaw + 180) % 360 - 180
            moved = distance(item["p"], old["p"]) >= 2 or abs(yaw) >= (0.05 if kind == "cart" else 2)
            extra_changed = any(
                item.get(f) != old.get(f)
                for f in ("move", "blocked", "locked", "boarded", "code")
                if f in item
            )
            if (item["s"] == old["s"] and not extra_changed and (kind in FIXED_POSE_KINDS or bool(owner) or not moved)):
                # Early-end throw lease when prop has settled
                if flying and (speed is None or speed < THROW_SETTLE_SPEED):
                    self.end_flight(key)
                continue
            start = p if launching else old["p"]
            before_s, before_owner = old["s"], old["owner"]
            old.update(item, owner=owner, v=old["v"] + 1)
            if not owner and is_safe_pose(old["p"]):
                self.fallback_spawns[key] = pose(old["p"])
            if launching:
                self.start_flight(key, who, p, now, speed)
            elif flying:
                if moved or fast:
                    flight["last_move"] = now
                    flight["until"] = min(now + THROW_LEASE_SETTLE, flight["max_until"])
                elif speed is None or speed < THROW_SETTLE_SPEED:
                    self.end_flight(key)
            elif flight and not flying:
                self.end_flight(key, "interrupted")
            if host:
                self.authored[key] = old["v"]
            self.revision += 1
            trace_motion = kind in ("cart", "vent") and moved and now >= self._motion_trace_at.get(key, 0)
            if trace_motion:
                self._motion_trace_at[key] = now + 1
            if before_s != old["s"] or before_owner != owner or extra_changed or trace_motion:
                extra = {"kind": kind, "object_rev": old["v"]}
                if kind in SYNC_READBACK_KINDS:
                    extra["expected"] = _readback_values(old)
                self._emit_sync("observe_mutate", obj_id=key, before=before_s, after=old["s"], actor=who, extra=extra)
            # A physical collision can reduce velocity to zero before the
            # next observation. Sweep the final moving segment of a real throw.
            if launching or (flying and moved and (fast or distance(start, item["p"]) >= 8)):
                self.throw_hit(key, who, start, item["p"], now)
        return True

    def snapshot(self):
        snap = dict(
            map=self.map,
            epoch=self.epoch,
            players=self.players,
            objects=self.objects,
            flags=self.flags,
            neighbor=self.neighbor,
            neighbor_state=self.neighbor_state,
            checkpoint=self.checkpoint,
            impacts={who: hit for who, (hit, _) in self.impacts.items()},
            keyring=sorted(self.keyring),
            lockers=dict(self.lockers),
            cart_pusher=dict(self.cart_pusher),
            removed=dict(self.removed),
            barrier=dict(self.barrier) if self.barrier else None,
            recoveries={who: dict(rec) for who, rec in self.recoveries.items()},
            mods=dict(self.mods),
            state_rev=self.revision,
        )
        snap["state_hash"] = compute_state_hash(snap)
        return snap


def clean_snapshot(data):
    if not isinstance(data, dict) or not valid_counter(data.get("epoch")):
        _mismatch("Snapshot rejected reason=invalid_epoch_or_type", throttle_key=("snap_epoch",), interval=5.0)
        return None
    w = World()
    if not isinstance(data.get("map"), str) or data["map"] not in MAPS:
        _mismatch("Snapshot rejected reason=invalid_map", throttle_key=("snap_map",), interval=5.0)
        return None
    w.map, w.epoch = data["map"], data["epoch"]
    for field in ("players", "objects", "flags"):
        if not isinstance(data.get(field), dict):
            _mismatch("Snapshot rejected reason=invalid_field field=%s", field, throttle_key=("snap_field", field), interval=5.0)
            return None
    if len(data["players"]) > 16 or len(data["objects"]) > MAX_OBJECTS:
        _mismatch("Snapshot rejected reason=over_limit players=%d objects=%d",
                  len(data["players"]), len(data["objects"]), throttle_key=("snap_limit",), interval=5.0)
        return None
    for who, player in data["players"].items():
        if steam_id(who) and isinstance(player, dict) and position(player.get("p")):
            entry = dict(p=pose(player["p"]), cut=player.get("cut") is True)
            if player.get("underwater") is True:
                entry["underwater"] = True
            w.players[who] = entry
    for key, obj in data["objects"].items():
        item = clean_item(obj)
        if (ID.fullmatch(key) and item and valid_counter(obj.get("v"))
                and (obj.get("owner") == "" or steam_id(obj.get("owner")))):
            w.objects[key] = dict(item, owner=obj["owner"], v=obj["v"])
            if steam_id(obj.get("thrower")) and not obj["owner"]:
                w.objects[key]["thrower"] = obj["thrower"]
    w.flags = {k: v for k, v in data["flags"].items() if k in FLAGS and type(v) is bool}
    for key in ("neighbor", "checkpoint"):
        if position(data.get(key)):
            setattr(w, key, pose(data[key]))
    ns = data.get("neighbor_state")
    if type(ns) is int and NS_IDLE <= ns <= NS_TUTORIAL:
        w.neighbor_state = ns
    kr = data.get("keyring")
    if isinstance(kr, list) and len(kr) <= 128:
        w.keyring = {c for c in kr if clean_code(c)}
    lockers = data.get("lockers")
    if isinstance(lockers, dict) and len(lockers) <= 128:
        w.lockers = {k: v for k, v in lockers.items() if ID.fullmatch(k) and steam_id(v)}
    cp = data.get("cart_pusher")
    if isinstance(cp, dict) and len(cp) <= 32:
        w.cart_pusher = {k: v for k, v in cp.items() if ID.fullmatch(k) and steam_id(v)}
    removed = data.get("removed")
    if isinstance(removed, dict) and len(removed) <= MAX_REMOVED_TOMBSTONES:
        w.removed = {k: v for k, v in removed.items() if ID.fullmatch(k) and valid_counter(v)}
    w.barrier = _clean_barrier(data.get("barrier"))
    recoveries = data.get("recoveries")
    if isinstance(recoveries, dict) and len(recoveries) <= 16:
        for who, rec in recoveries.items():
            if (steam_id(who) and isinstance(rec, dict) and valid_counter(rec.get("seq"))
                    and position(rec.get("spawn"))):
                reason = rec.get("reason")
                if reason not in RECOVERY_REASONS:
                    reason = "neighbor"
                dropped = rec.get("dropped")
                if not isinstance(dropped, list) or len(dropped) > 64:
                    dropped = []
                else:
                    dropped = [d for d in dropped if isinstance(d, str) and ID.fullmatch(d)]
                w.recoveries[who] = {
                    "seq": rec["seq"],
                    "reason": reason,
                    "spawn": pose(rec["spawn"]),
                    "dropped": dropped,
                    "acked": rec.get("acked") is True,
                }
    mods = data.get("mods")
    if isinstance(mods, dict):
        w.mods = {"teammate_collision": bool(mods.get("teammate_collision", False))}
    if valid_counter(data.get("state_rev")):
        w.revision = data["state_rev"]
    view = w.snapshot()
    if isinstance(data.get("state_hash"), str) and len(data["state_hash"]) == 16:
        view["remote_state_hash"] = data["state_hash"]
    impacts = data.get("impacts")
    if isinstance(impacts, dict) and len(impacts) <= 16:
        for who, hit in impacts.items():
            if (steam_id(who) and isinstance(hit, dict) and valid_counter(hit.get("n"))
                    and number(hit.get("x"), 1) and number(hit.get("y"), 1)):
                dropped = hit.get("drop")
                if isinstance(dropped, str) and (dropped == "" or ID.fullmatch(dropped)):
                    view["impacts"][who] = dict(n=hit["n"], x=hit["x"], y=hit["y"], drop=dropped)
    return view


class Session:
    """Negotiate an independent motion stream while retaining the legacy wire format."""

    def __init__(self, transport, host, runtime, write, serialize, *, keep_transport=False, admit=None,
                 password_gate=None):
        self.io, self.host, self.runtime = transport, host, runtime
        self.write, self.serialize = write, serialize
        self._custom_write = getattr(write, "__name__", "") not in ("publish_coop_frame", "atomic_write")
        self.token = secrets.token_hex(8)
        self.room = "" if host else self.token
        # A diagnostic correlation ID is independent of the room and Lua IPC tokens.
        self.trace_id = "" if host else secrets.token_hex(12)
        self._local_peer_labels: dict[str, str] = {}
        self._next_local_label = 0
        self.sync_log_path = (Path(runtime) / "sync_events.jsonl") if runtime else None
        self.world = World(sync_logger=self._sync_log)
        self.view = None
        self.last = {}
        self.seqs = {}
        self.seq = 0
        self.start = time.monotonic()
        self.next_send = self.next_hello = 0
        self.next_motion = 0
        self.source = runtime / "observation.json"
        self.output = runtime / "replica.lua"
        self.pose_source = runtime / "pose.json"
        self.pose_output = runtime / "motion.txt"
        self.motion_shm = (
            ShmMotionChannel(self.pose_output.parent / "motion.shm", "M")
            if isinstance(self.pose_output, Path) and self.pose_output.parent.exists()
            else None
        )
        self.pose_shm = (
            ShmMotionChannel(self.pose_source.parent / "pose.shm", "P")
            if isinstance(self.pose_source, Path) and self.pose_source.parent.exists()
            else None
        )
        if not self._custom_write:
            if self.motion_shm is not None:
                self.motion_shm.clear()
            if self.pose_shm is not None:
                self.pose_shm.clear()
        self._pose_shm_seq = 0
        self._pose_shm_active = False
        self._last_motion_tx_at = 0.0
        self.stamps = {}
        self.frame = {}
        self.observed_frame = None
        self.baseline = {}
        self.accepted = {}
        self.modern = set()
        self.emote_peers = set()
        self.skin_peers = set()
        self.rattical_peers = set()
        self.pump_peers = set()
        self.split_supported = callable(getattr(transport, "send_motion", None))
        self.motion_seq = 0
        self.motion_seqs = {}
        self.motion_generation = 0
        self.pose_frame = None
        self.last_pose_at = None
        self.last_motion_at = {}
        self._motion_fallback = False
        self._pose_fallback = False
        self._publish_errors = {}
        self._frame_errors = {}
        self._queue_since = {}
        self._last_resync_at = None
        self._last_tick = self.start
        self._max_gap = 0.0
        self.last_motion_view = None
        self.next_motion_heartbeat = 0
        self.last_replica = None
        self.next_replica = 0
        self.replica_generation = 0
        self._ipc_bases = {}
        self.view_revision = 0
        self.world_sent = {}
        self.object_keys = ()
        self._object_keys_version = -1
        self.proposals = {}
        self.sent_held = None
        self.stats = {}
        self.stats_at = self.start
        self.next_guest_world = 0
        self.next_lobby_check = 0
        self.sent_map = False
        self.keep_transport = keep_transport
        self.admit = admit
        self.password_gate = password_gate
        # Phase 3: Intents, ACKs, chunked sync, hash drift, IPC metrics, RTT, clean goodbye
        self.disconnect_reason = ""
        self._closed = False
        self._local_req_seq = BRIDGE_REQ_ID_BASE
        self._queued_intents: list[dict] = []
        self._sent_intent_ids: set[int] = set()
        self.recent_acks: list[dict] = []
        self._acks_seq = 0
        self.chunk_serial = 0
        self._chunk_plan: dict[str, dict] = {}   # host: peer -> {id, keys, total, next_index}
        self._rx_chunk: dict | None = None       # guest: {id, epoch, total, received:set}
        self._hash_mismatch_streak = 0
        self._last_resync_req = 0.0
        # IPC seq / latency / drop / staleness tracking
        self.ack_seq = 0
        self.pose_obs_seq = 0
        self.ipc_drops = 0
        self.last_obs_at = 0.0
        self.last_lua_ts = 0.0
        self.ipc_stale = False
        # Ping/pong RTT tracking
        self._pending_ping: dict[str, tuple[int, float]] = {}  # peer -> (ping_ms, sent_mono)
        self._echo_pong: dict[str, int] = {}                   # peer -> ping_ms to echo back
        self._next_ping_at: dict[str, float] = {}
        self.peer_rtt: dict[str, float] = {}
        self._pending_sfx: list[str] = []
        self._sfx_rate: dict[str, float] = {}
        if not host:
            self._sync_log("session_start", epoch=0, rev=0, extra={"steam_build": 4340169})

    def _actor_label(self, who: str) -> str:
        if not who:
            return ""
        if who == self.io.me:
            return "host" if not self.host else "local"
        if self.host and who == self.host:
            return "host"
        if hasattr(self.io, "peer_label"):
            return self.io.peer_label(who)
        if who not in self._local_peer_labels:
            self._next_local_label += 1
            self._local_peer_labels[who] = f"peer-{self._next_local_label}"
        return self._local_peer_labels[who]

    def _sync_log(self, event: str, *, epoch: int, rev: int, req_id=None, obj_id: str = "",
                  before=None, after=None, outcome: str = "ok", actor: str = "", extra=None) -> None:
        record = {
            "sync_schema": 1,
            "trace_id": self.trace_id,
            "ts": round(time.time(), 3),
            "side": "py",
            "role": "guest" if self.host else "host",
            "event": event,
            "map": (self.view or {}).get("map", "") if self.host else self.world.map,
            "epoch": epoch,
            "rev": rev,
            "req_id": req_id,
            "obj_id": obj_id,
            "actor": self._actor_label(actor) if actor else "",
            "before": _scrub_pii(before, self._actor_label),
            "after": _scrub_pii(after, self._actor_label),
            "outcome": outcome,
        }
        if extra:
            record["extra"] = _scrub_pii(extra, self._actor_label)
        line = json.dumps(record, separators=(",", ":"), sort_keys=True)
        LOGGER.info("[SYNC] %s", line, extra={"severity": "INFO", "component": "coop_sync"})
        if self.sync_log_path is not None:
            try:
                if self.sync_log_path.is_file() and self.sync_log_path.stat().st_size > SYNC_LOG_MAX_BYTES:
                    backup = self.sync_log_path.with_suffix(".jsonl.old")
                    try:
                        backup.unlink(missing_ok=True)
                        self.sync_log_path.replace(backup)
                    except OSError:
                        pass
                with self.sync_log_path.open("a", encoding="utf-8") as fh:
                    fh.write(line + "\n")
            except OSError:
                pass

    def _rebuild_object_keys(self) -> None:
        if self._object_keys_version != self.world.keys_version:
            self.object_keys = tuple(
                sorted(self.world.objects.keys(), key=lambda k: (object_tier(self.world.objects[k]["k"]), k))
            )
            self._object_keys_version = self.world.keys_version

    def _resolve_peer(self, label_or_id: str) -> str | None:
        if not isinstance(label_or_id, str) or not label_or_id:
            return None
        if label_or_id in self.last or label_or_id in self.world.players:
            return label_or_id
        if hasattr(self.io, "peer_by_label"):
            found = self.io.peer_by_label(label_or_id)
            if found and (found in self.last or found in self.world.players):
                return found
        for peer in list(self.last) + list(self.world.players):
            if peer != self.io.me and self._actor_label(peer) == label_or_id:
                return peer
        return None

    # ------------------------------------------------------------------
    # Public Session Control API (for native_menu_bridge / pause_menu / main)
    # ------------------------------------------------------------------

    def peers_summary(self) -> list[dict]:
        rows = []
        if not self.host:
            for peer in sorted(self.last):
                player = self.world.players.get(peer, {})
                rows.append({
                    "id": peer,
                    "label": self._actor_label(peer),
                    "is_host": False,
                    "rtt_ms": round(self.peer_rtt.get(peer, 0.0), 1),
                    "cut": bool(player.get("cut", False)),
                })
        elif self.host in self.last:
            player = (self.view or {}).get("players", {}).get(self.host, {})
            rows.append({
                "id": self.host,
                "label": "host",
                "is_host": True,
                "rtt_ms": round(self.peer_rtt.get(self.host, 0.0), 1),
                "cut": bool(player.get("cut", False)),
            })
        return rows

    def ipc_stats(self) -> dict:
        now = time.monotonic()
        obs_age_ms = round((now - self.last_obs_at) * 1000.0, 1) if self.last_obs_at else 0.0
        rtt = (self.peer_rtt.get(self.host, 0.0) if self.host
               else max(self.peer_rtt.values(), default=0.0))
        return {
            "replica_seq": self.replica_generation,
            "ack_seq": self.ack_seq,
            "pose_seq": self.pose_obs_seq,
            "pose_age_ms": None if self.last_pose_at is None else round((now-self.last_pose_at)*1000, 1),
            "motion_fallback": self._motion_fallback,
            "pose_fallback": self._pose_fallback,
            "peak_tick_gap_ms": round(self._max_gap * 1000, 1),
            "obs_age_ms": obs_age_ms,
            "ipc_drops": self.ipc_drops,
            "ipc_stale": self.ipc_stale,
            "rejected_mutations": self.world.rejected_mutations,
            "rtt_ms": round(rtt, 1),
        }

    def kick_peer(self, label_or_id: str, reason: str = "kicked") -> tuple[bool, str]:
        if self.host:
            return False, "Only the host can kick peers."
        peer = self._resolve_peer(label_or_id)
        if not peer or peer == self.io.me:
            return False, "Player not found in active session."
        label = self._actor_label(peer)
        clean_reason = reason if isinstance(reason, str) and 1 <= len(reason) <= 32 else "kicked"
        self.send(peer, True, goodbye=True, reason=clean_reason)
        if hasattr(self.io, "flush"):
            self.io.flush()
        elif hasattr(self.io, "pump"):
            try:
                self.io.pump()
            except Exception:
                pass
        self._sync_log("kick_peer", epoch=self.world.epoch, rev=self.world.revision,
                       outcome=clean_reason, actor=peer)
        self.world.leave(peer)
        if hasattr(self.io, "drop"):
            self.io.drop(peer)
        self.last.pop(peer, None)
        self.accepted.pop(peer, None)
        self.reset_peer(peer)
        if self.password_gate:
            self.password_gate.drop(peer)
        return True, f"Removed {label} from the co-op session."

    def force_death(self, player_id: str | None = None) -> tuple[bool, str]:
        if player_id and player_id != self.io.me:
            return False, "You can only respawn yourself."
        if not self.host:
            target = self.io.me
            if target not in self.world.players:
                return False, "Player is not currently spawned in the act."
            rec = self.world.request_catch(target, reason="force_death")
            if rec is None:
                return False, "Wait for the cutscene or transition to finish."
            return True, f"Respawning {self._actor_label(target)} at safe checkpoint."
        # Guest: queue personal force_death intent to host
        epoch = self.view["epoch"] if self.view else 0
        self._local_req_seq += 1
        self._queued_intents.append({
            "req_id": self._local_req_seq,
            "obj_id": "",
            "kind": "",
            "intent": "request_catch",
            "args": {"reason": "force_death"},
            "epoch": epoch,
            "expected_rev": 0,
        })
        return True, "Requested personal respawn from host."

    def shotgun_kill(self, target_id: str) -> tuple[bool, str]:
        if not steam_id(target_id) or target_id == self.io.me:
            return False, "Invalid shotgun target."
        if not self.host:
            if target_id not in self.world.players:
                return False, "Target player is not currently spawned in the act."
            rec = self.world.request_catch(target_id, reason="shotgun")
            if rec is None:
                return False, "Wait for the cutscene or transition to finish."
            return True, f"Eliminated {self._actor_label(target_id)} with Pump Shotgun."
        epoch = self.view["epoch"] if self.view else 0
        self._local_req_seq += 1
        self._queued_intents.append({
            "req_id": self._local_req_seq,
            "obj_id": "",
            "kind": "",
            "intent": "shotgun_kill",
            "args": {"target_id": target_id},
            "epoch": epoch,
            "expected_rev": 0,
        })
        return True, "Sent Pump Shotgun elimination to host."

    def broadcast_sfx(self, name: str) -> bool:
        if name not in ALLOWED_SFX:
            return False
        if self.host:
            if not self.room:
                return False
            return self.send(self.host, False, sfx=name)
        sent = False
        for peer in list(self.last):
            if self.send(peer, False, sfx=name):
                sent = True
        return sent

    def pop_sfx(self) -> list[str]:
        if not self._pending_sfx:
            return []
        items = self._pending_sfx
        self._pending_sfx = []
        return items

    def team_reset(self) -> tuple[bool, str]:
        if self.host:
            return False, "Only the host can perform a full team reset."
        new_epoch = self.world.team_reset()
        self.baseline.clear()
        self.world_sent.clear()
        self._chunk_plan.clear()
        self.object_keys = ()
        self._object_keys_version = -1
        return True, f"Team reset initiated (epoch {new_epoch})."

    def request_gather(self, map_name: str, *, boundary_id: str = "", zone_id: str = "",
                       label: str = "", timeout_s: float = BARRIER_DEFAULT_TIMEOUT) -> tuple[bool, str]:
        if map_name and map_name not in MAPS:
            return False, f"Unknown map: {map_name}"
        tid = zone_id or boundary_id or map_name or f"gather-{self.world.epoch}"
        if not self.host:
            b = self.world.start_barrier(
                tid, boundary_id=boundary_id or tid, target_map=map_name,
                timeout_s=timeout_s, initiator=self.io.me,
            )
            return True, f"Gather barrier started ({len(b['ready'])}/{len(b['participants'])} ready)."
        epoch = self.view["epoch"] if self.view else 0
        self._local_req_seq += 1
        self._queued_intents.append({
            "req_id": self._local_req_seq,
            "obj_id": "",
            "kind": "cutscene",
            "intent": "barrier_ready",
            "args": {
                "transition_id": tid,
                "boundary_id": boundary_id or tid,
                "target_map": map_name,
                "phase": "ready",
            },
            "epoch": epoch,
            "expected_rev": 0,
        })
        return True, f"Marked ready for {label or map_name or tid}."

    def close(self, reason: str | None = None):
        if not self._closed:
            self._closed = True
            goodbye_reason = reason or ("guest_left" if self.host else "host_left")
            self.disconnect_reason = self.disconnect_reason or goodbye_reason
            self._sync_log("session_close", epoch=(self.view or {}).get("epoch", self.world.epoch),
                           rev=self.view_revision if self.host else self.world.revision,
                           outcome=self.disconnect_reason)
            try:
                if self.host:
                    if self.room:
                        self.send(self.host, True, goodbye=True, reason=goodbye_reason)
                else:
                    targets = set(self.last.keys()) | set(getattr(self.io, "peers", ()))
                    for peer in sorted(targets):
                        if steam_id(peer) and peer != self.io.me:
                            try:
                                self.send(peer, True, goodbye=True, reason=goodbye_reason)
                            except Exception:
                                # A dead channel must not prevent the remaining
                                # lobby members from receiving the shutdown.
                                LOGGER.warning("Could not send co-op goodbye to a peer")
                if hasattr(self.io, "flush"):
                    self.io.flush()
                elif hasattr(self.io, "pump"):
                    self.io.pump()
            except Exception:
                pass
        if self.keep_transport:
            for peer in list(getattr(self.io, "peers", ())):
                if hasattr(self.io, "drop"):
                    self.io.drop(peer)
        elif hasattr(self.io, "close"):
            self.io.close()
        for shm in (self.motion_shm, self.pose_shm):
            if shm is not None:
                shm.close()
        cleanup_paths = [self.output, self.source, self.pose_source, self.pose_output]
        if isinstance(self.pose_output, Path):
            cleanup_paths.append(self.pose_output.parent / "motion.shm")
        if isinstance(self.pose_source, Path):
            cleanup_paths.append(self.pose_source.parent / "pose.shm")
        for path in cleanup_paths:
            try:
                path.unlink(missing_ok=True)
            except OSError:
                _log(logging.WARNING, "WARN", "Session cleanup deferred reason=permission_error file=%s", path.name)

    def send(self, peer, reliable=False, **fields):
        self.seq += 1
        try:
            packet = encode(dict(seq=self.seq, room=self.room or self.token, **fields))
            if len(packet) > 32768:
                raise ValueError("wire limit")
        except (ValueError, TypeError, OverflowError, RecursionError) as exc:
            _log(logging.WARNING, "WARN", "Co-op send rejected peer=%s reason=%s",
                 self._actor_label(peer), type(exc).__name__, throttle_key=("encode", peer))
            return False
        # Steam v139 unreliable packets cannot carry a large batch of moving props.
        if self.io.send(peer, packet, reliable or len(packet) > 1100) is False:
            return False
        self.measure(peer, "world_tx", len(packet))
        return True

    def measure(self, peer, direction, size):
        key = peer, direction
        counts = self.stats.get(key)
        if counts is None:
            self.stats[key] = [1, size, size]
        else:
            counts[0] += 1
            counts[1] += size
            counts[2] = max(counts[2], size)

    def log_rates(self, now):
        elapsed = now - self.stats_at
        if elapsed < 5:
            return
        for peer in self.last:
            summary = []
            rates = {}
            for direction in ("motion_tx", "motion_rx", "world_tx", "world_rx"):
                count, total, peak = self.stats.get((peer, direction), (0, 0, 0))
                summary.append(f"{direction}={count / elapsed:.1f}Hz/{total // max(count, 1)}avg/{peak}max_bytes")
                rates[direction] = {"hz": round(count / elapsed, 1), "mean_bytes": total // max(count, 1),
                                    "max_bytes": peak}
            label = self._actor_label(peer)
            _log(logging.INFO, "INFO", "Co-op packet rates peer=%s split=%s rtt_ms=%.1f %s",
                 label, peer in self.modern, self.peer_rtt.get(peer, 0.0), " ".join(summary))
            self._sync_log("session_health", epoch=(self.view or {}).get("epoch", self.world.epoch),
                           rev=self.view_revision if self.host else self.world.revision, actor=peer,
                           after={**self.ipc_stats(), "split": peer in self.modern, "rates": rates,
                                  "queue_ms": int(1000 * (now - self._queue_since.get(peer, now))),
                                  "motion_rx_age_ms": int(1000 * (now - self.last_motion_at[peer]))
                                  if peer in self.last_motion_at else None,
                                  "chunks_missing": self._rx_chunk["total"] - len(self._rx_chunk["received"])
                                  if self._rx_chunk else 0})
        self._max_gap = 0.0
        self.stats.clear()
        self.stats_at = now

    def _frame_fault(self, path, reason):
        count = self._frame_errors.get(path, 0) + 1
        self._frame_errors[path] = count
        _log(logging.WARNING, "WARN", "IPC frame rejected file=%s reason=%s failures=%d",
             path.name, reason, count, throttle_key=("frame_fault", path.name), interval=5)

    def read_local(self, path, limit):
        """Read a complete matching frame, falling back to the last rotated file."""
        is_pose = path == self.pose_source
        for idx, candidate in enumerate((path, Path(str(path) + ".bak"))):
            try:
                # Take metadata from the same open handle as the data. A rename
                # between path.stat() and open() otherwise mislabels the frame.
                with _open_frame(candidate) as file:
                    stat = os.fstat(file.fileno())
                    stamp = (candidate, stat.st_mtime_ns, stat.st_size)
                    if stamp == self.stamps.get(path):
                        return None
                    if not 1 <= stat.st_size <= limit:
                        self._frame_fault(path, "size")
                        continue
                    data = file.read(limit + 1)
                if len(data) != stat.st_size:
                    self._frame_fault(path, "partial")
                    continue
                frame = json.loads(data)
            except FileNotFoundError:
                continue
            except (OSError, ValueError, RecursionError) as exc:
                self._frame_fault(path, type(exc).__name__)
                continue
            if not isinstance(frame, dict) or frame.get("token") != self.token:
                continue
            if not position(frame.get("p")) or not isinstance(frame.get("map"), str) or frame["map"] not in MAPS:
                self._frame_fault(path, "pose_or_map")
                continue
            seq = frame.get("obs_seq")
            if seq is not None and not valid_counter(seq):
                self._frame_fault(path, "sequence")
                continue
            if seq:
                previous = self.pose_obs_seq if is_pose else self.ack_seq
                if seq <= previous:
                    continue
                if previous and seq > previous + 1:
                    self.ipc_drops += seq - previous - 1
                if is_pose:
                    self.pose_obs_seq = seq
                else:
                    self.ack_seq = seq
            self.stamps[path] = stamp
            now = time.monotonic()
            failures = self._frame_errors.pop(path, 0)
            if failures or idx or (not is_pose and self.ipc_stale):
                _log(logging.INFO, "INFO", "IPC read recovered file=%s backup=%s seq=%s failures=%d",
                     path.name, bool(idx), seq, failures, throttle_key=("read_ok", path.name), interval=5)
            if is_pose:
                self.last_pose_at = now
            else:
                self.last_obs_at = now
                self.ipc_stale = False
                lua_ts = frame.get("lua_ts")
                if number(lua_ts, 1e12):
                    self.last_lua_ts = float(lua_ts)
            return frame
        return None

    def publish(self, path, text):
        try:
            self.write(path, text)
        except OSError as exc:
            count = self._publish_errors.get(path, 0) + 1
            self._publish_errors[path] = count
            _log(logging.WARNING, "WARN", "IPC write deferred file=%s errno=%s consecutive=%d",
                 path.name, exc.errno, count, throttle_key=("replica_write", path.name), interval=5)
            return False
        failures = self._publish_errors.pop(path, 0)
        if failures:
            _log(logging.INFO, "INFO", "IPC write recovered file=%s failures=%d",
                 path.name, failures, throttle_key=("write_ok", path.name), interval=5)
        return True

    def reset_peer(self, peer):
        self.seqs.pop(peer, None)
        self.baseline.pop(peer, None)
        self.world_sent.pop(peer, None)
        self._chunk_plan.pop(peer, None)
        self.motion_seqs.pop(peer, None)
        self.last_motion_at.pop(peer, None)
        self._queue_since.pop(peer, None)
        self.modern.discard(peer)
        self.emote_peers.discard(peer)
        self.skin_peers.discard(peer)
        self.rattical_peers.discard(peer)
        self.pump_peers.discard(peer)
        self._pending_ping.pop(peer, None)
        self._echo_pong.pop(peer, None)
        self._next_ping_at.pop(peer, None)
        self.peer_rtt.pop(peer, None)
        self._sfx_rate.pop(peer, None)

    def _handle_ping_pong(self, peer, msg, now):
        ping_ms = msg.get("ping_ms")
        if valid_counter(ping_ms):
            self._echo_pong[peer] = ping_ms
        pong_ms = msg.get("pong_ms")
        pending = self._pending_ping.get(peer)
        if valid_counter(pong_ms) and pending and pending[0] == pong_ms:
            sample = max(0.0, (now - pending[1]) * 1000.0)
            if sample <= 30000.0:
                prev = self.peer_rtt.get(peer, 0.0)
                self.peer_rtt[peer] = round(sample if prev <= 0.0 else (prev * 0.7 + sample * 0.3), 1)
            self._pending_ping.pop(peer, None)

    def _ping_fields(self, peer, now) -> dict:
        extra = {}
        pong = self._echo_pong.pop(peer, None)
        if pong is not None:
            extra["pong_ms"] = pong
        if now >= self._next_ping_at.get(peer, 0.0) and peer not in self._pending_ping:
            ping_ms = max(1, int((now - self.start) * 1000))
            self._pending_ping[peer] = (ping_ms, now)
            self._next_ping_at[peer] = now + 0.5
            extra["ping_ms"] = ping_ms
        return extra

    def _publish_goodbye_replica(self, reason: str) -> None:
        if not self.view:
            return
        out = dict(
            self.view,
            me=self.io.me,
            token=self.token,
            trace_id=self.trace_id,
            guest=bool(self.host),
            path=MAPS.get(self.view["map"]),
            ts=int(time.time()),
            goodbye=reason,
            acks=list(self.recent_acks),
            **self.ipc_stats(),
        )
        self.replica_generation += 1
        out["replica_seq"] = self.replica_generation
        self.publish(self.output, f"-- {self.replica_generation}\nreturn " + self.serialize(out) + "\n")

    def receive(self, peer, msg, now, size=0):
        if (not steam_id(peer) or peer == self.io.me or not msg or not valid_counter(msg.get("seq"))
                or self.admit is not None and not self.admit(peer)
                or self.password_gate and not self.password_gate.authenticated(peer)):
            _log(logging.WARNING, "WARN", "Packet ignored peer=%s reason=unauthorized_or_invalid",
                 self._actor_label(peer) if steam_id(peer) else "invalid",
                 throttle_key=("recv_reject", peer), interval=5.0)
            return
        room = msg.get("room")
        if not isinstance(room, str) or not ROOM_ID.fullmatch(room):
            _mismatch("Packet ignored peer=%s reason=invalid_room", self._actor_label(peer),
                      throttle_key=("recv_room", peer), interval=5.0)
            return
        if not self.host and msg.get("hello") == room:
            if len(self.last) >= 15 and peer not in self.last:
                _log(logging.WARNING, "WARN", "Peer hello rejected peer=%s reason=room_full",
                     self._actor_label(peer), throttle_key=("room_full",), interval=5.0)
                return
            reconnected = self.accepted.get(peer) != room
            if reconnected:
                self.reset_peer(peer)
                self.world.leave(peer)
                self.accepted[peer] = room
                if self.split_supported and msg.get("motion") is True:
                    self.modern.add(peer)
                    if msg.get("pumps") is True:
                        self.pump_peers.add(peer)
                    if msg.get("skins") is True:
                        self.skin_peers.add(peer)
                        if msg.get("rattical") is True:
                            self.rattical_peers.add(peer)
                    if msg.get("emotes") is True:
                        self.emote_peers.add(peer)
            self.io.pending.pop(peer, None)
            self.last[peer] = now
            if reconnected:
                _log(logging.INFO, "INFO", "Accepted guest handshake peer=%s split=%s",
                     self._actor_label(peer), peer in self.modern)
                self._sync_log("peer_join", epoch=self.world.epoch, rev=self.world.revision, actor=peer,
                               after={"split": peer in self.modern})
            self.send(peer, True, welcome=room, motion=peer in self.modern,
                      emotes=peer in self.emote_peers, skins=peer in self.skin_peers, pumps=peer in self.pump_peers,
                      rattical=peer in self.rattical_peers, trace_id=self.trace_id)
            return
        if self.host:
            if peer != self.host:
                return
            if msg.get("welcome") == self.token:
                if self.room and self.room != room:
                    return
                first = not self.room
                self.room = room
                self.io.pending.pop(peer, None)
                self.last[peer] = now
                if first:
                    if self.split_supported and msg.get("motion") is True:
                        self.modern.add(peer)
                        if msg.get("pumps") is True:
                            self.pump_peers.add(peer)
                        if msg.get("skins") is True:
                            self.skin_peers.add(peer)
                            if msg.get("rattical") is True:
                                self.rattical_peers.add(peer)
                        if msg.get("emotes") is True:
                            self.emote_peers.add(peer)
                    _log(logging.INFO, "INFO", "Host welcome received split=%s", peer in self.modern)
                    trace_id = msg.get("trace_id")
                    if isinstance(trace_id, str) and re.fullmatch(r"[0-9a-f]{24}", trace_id):
                        self.trace_id = trace_id
                    self._sync_log("session_join", epoch=0, rev=0, actor=peer,
                                   after={"split": peer in self.modern}, extra={"steam_build": 4340169})
                return
        if room != self.room or peer not in self.last or msg["seq"] <= self.seqs.get(peer, 0):
            return
        self.last[peer], self.seqs[peer] = now, msg["seq"]
        self.measure(peer, "world_rx", size)
        self._handle_ping_pong(peer, msg, now)

        # Immediate clean host-leave / kick / guest-leave handling (#8)
        if msg.get("goodbye") is True:
            reason = msg.get("reason")
            if reason not in ("host_left", "guest_left", "kicked"):
                reason = "host_left" if self.host else "guest_left"
            self._sync_log("goodbye_rx", epoch=self.view["epoch"] if self.view else self.world.epoch,
                           rev=self.view_revision if self.host else self.world.revision,
                           outcome=reason, actor=peer)
            if self.host:
                self.disconnect_reason = reason
                self._publish_goodbye_replica(reason)
                raise SessionClosed(reason)
            _log(logging.INFO, "INFO", "Guest sent goodbye peer=%s reason=%s", self._actor_label(peer), reason)
            self.world.leave(peer)
            if hasattr(self.io, "drop"):
                self.io.drop(peer)
            self.last.pop(peer, None)
            self.accepted.pop(peer, None)
            self.reset_peer(peer)
            if self.password_gate:
                self.password_gate.drop(peer)
            return

        sfx = msg.get("sfx")
        if sfx in ALLOWED_SFX:
            last_sfx = self._sfx_rate.get(peer)
            if last_sfx is None or (now - last_sfx) >= SFX_RATE_LIMIT:
                self._sfx_rate[peer] = now
                if len(self._pending_sfx) < 16:
                    self._pending_sfx.append(sfx)
                if not self.host:
                    for other in list(self.last):
                        if other != peer:
                            self.send(other, False, sfx=sfx)
            return

        if peer in self.modern:
            self.receive_world(peer, msg)
            return
        if self.host:
            acks = msg.get("acks")
            if isinstance(acks, list):
                self._ingest_acks(acks)
            obj = msg.get("snapshot")
            if not isinstance(obj, dict):
                return
            if msg.get("delta"):
                if not self.view or obj.get("epoch") != self.view["epoch"] or not isinstance(obj.get("objects"), dict):
                    _mismatch("Delta snapshot rejected reason=epoch_or_view_mismatch expected_epoch=%s",
                              self.view["epoch"] if self.view else None,
                              throttle_key=("delta_mismatch", peer), interval=2.0)
                    return
                if obj.get("map") != self.view["map"]:
                    return
            elif self.view and (not valid_counter(obj.get("epoch")) or obj["epoch"] < self.view["epoch"]):
                return
            view = clean_snapshot(obj)
            if view and peer in view["players"]:
                self.install_view(view, delta=bool(msg.get("delta")))
        elif isinstance(msg.get("frame"), dict):
            self.world.observe(peer, msg["frame"], False)

    def _ingest_acks(self, raw_acks: list) -> None:
        cleaned = []
        for raw in raw_acks[:MAX_INTENTS_PER_FRAME]:
            ack = _clean_ack(raw)
            if ack is not None:
                cleaned.append(ack)
                self._sent_intent_ids.discard(ack["req_id"])
        if cleaned:
            self.recent_acks.extend(cleaned)
            self._acks_seq += len(cleaned)
            if len(self.recent_acks) > MAX_ACKS_HISTORY:
                del self.recent_acks[:-MAX_ACKS_HISTORY]
            self.view_revision += 1

    def receive_world(self, peer, msg):
        if not self.host:
            if msg.get("resync") is True:
                _log(logging.INFO, "INFO", "Peer requested full resync peer=%s", self._actor_label(peer))
                self.world_sent.pop(peer, None)
                self._chunk_plan.pop(peer, None)
                return
            frame = msg.get("changes")
            if isinstance(frame, dict):
                objs = frame.get("objects")
                intents = frame.get("intents")
                has_objs = isinstance(objs, dict) and len(objs) <= WORLD_BATCH
                has_intents = isinstance(intents, list) and len(intents) > 0
                if has_objs and (objs or "held" in frame or has_intents):
                    self.world.observe(peer, frame, False, update_motion=False)
                elif has_intents:
                    # Intents-only packet without objects dict
                    synth = dict(frame, objects={})
                    self.world.observe(peer, synth, False, update_motion=False)
            return

        # Guest receiving authoritative world update / chunked snapshot / ACKs
        acks = msg.get("acks")
        if isinstance(acks, list):
            self._ingest_acks(acks)
        obj = msg.get("world")
        if not isinstance(obj, dict) or not isinstance(obj.get("objects"), dict) or len(obj["objects"]) > WORLD_BATCH:
            return
        view = clean_snapshot(obj)
        if not view or peer not in view["players"]:
            return
        chunk = msg.get("chunk")
        if chunk is not None:
            if not (isinstance(chunk, dict) and all(valid_counter(chunk.get(k)) for k in ("id", "index", "total"))
                    and chunk["index"] < chunk["total"] <= (MAX_OBJECTS + WORLD_BATCH - 1) // WORLD_BATCH):
                self._request_repair(time.monotonic(), "bad_chunk")
                return
            if chunk["index"] and (not self._rx_chunk or self._rx_chunk["id"] != chunk["id"]
                    or self._rx_chunk["epoch"] != view["epoch"] or self._rx_chunk["total"] != chunk["total"]):
                self._request_repair(time.monotonic(), "missing_start")
                return
        is_chunk_start = isinstance(chunk, dict) and chunk.get("index") == 0
        delta = (
            self.view is not None
            and view["epoch"] == self.view["epoch"]
            and view["map"] == self.view["map"]
            and not is_chunk_start
            and not (msg.get("delta") is False)
        )
        if not delta and (msg.get("delta") is True or (self.view and view["epoch"] < self.view["epoch"])):
            if not self.view or view["epoch"] > self.view["epoch"]:
                self._request_repair(time.monotonic(), "missing_baseline")
            return
        if self.view and view["epoch"] == self.view["epoch"] and view["map"] == self.view["map"]:
            # The reliable stream still carries the host's current position.
            # Keep everyone else visible if the motion channel temporarily stalls.
            last = self.last_motion_at.get(peer)
            fallback = last is None or time.monotonic() - last > 0.8
            if fallback != self._motion_fallback:
                self._motion_fallback = fallback
                _log(logging.INFO, "INFO", "Remote movement source=%s epoch=%d",
                     "world" if fallback else "motion", view["epoch"],
                     throttle_key=("remote_source", fallback), interval=5)
            host_pose = view["players"][peer]
            view["players"] = self.view["players"].copy()
            if fallback:
                view["players"][peer] = host_pose
            view["neighbor"] = self.view["neighbor"]
        if not delta:
            self.proposals.clear()
            self._rx_chunk = None
            self._hash_mismatch_streak = 0
        self.install_view(view, delta=delta)

        # Track chunked full-sync completion and verify SHA-256 subsystem digest
        if isinstance(chunk, dict) and valid_counter(chunk.get("id")) and valid_counter(chunk.get("index")) and valid_counter(chunk.get("total")) and chunk["total"] >= 1:
            cid, idx, total = chunk["id"], chunk["index"], chunk["total"]
            if self._rx_chunk is None or self._rx_chunk["id"] != cid or self._rx_chunk["epoch"] != view["epoch"]:
                self._rx_chunk = {"id": cid, "epoch": view["epoch"], "total": total, "received": set()}
            self._rx_chunk["received"].add(idx)
            self._rx_chunk["progress_at"] = time.monotonic()
            if len(self._rx_chunk["received"]) >= total:
                self._rx_chunk = None

        remote_hash = view.get("remote_state_hash")
        if remote_hash and self._rx_chunk is None and self.view is not None:
            local_hash = compute_state_hash(self.view)
            self.view["state_hash"] = local_hash
            if local_hash != remote_hash:
                self._hash_mismatch_streak += 1
                now = time.monotonic()
                if self._hash_mismatch_streak >= 2 and now - self._last_resync_req >= 1.5:
                    self._last_resync_req = now
                    self._hash_mismatch_streak = 0
                    self._sync_log("hash_drift_resync", epoch=self.view["epoch"], rev=self.view_revision,
                                   before=local_hash, after=remote_hash, outcome="resync_requested")
                    self.send(self.host, True, resync=True, epoch=self.view["epoch"])
            else:
                self._hash_mismatch_streak = 0

    def install_view(self, view, *, delta):
        previous = self.view
        meta_keys = ("map", "epoch", "flags", "checkpoint", "impacts", "keyring",
                     "lockers", "cart_pusher", "barrier", "recoveries", "neighbor_state", "mods")
        changed = not previous or any(view.get(k) != previous.get(k) for k in meta_keys)
        if delta and previous:
            merged_objects = previous["objects"]
            for key, item in view["objects"].items():
                old = merged_objects.get(key)
                if (old and item["v"] > old["v"]) or (old is None and len(merged_objects) < MAX_OBJECTS):
                    merged_objects[key] = item
                    changed = True
            # Host sends authoritative removed tombstones in every snapshot/delta;
            # take view["removed"] authoritatively so re-added keys do not cause hash drift.
            auth_removed = dict(view.get("removed") or {})
            if auth_removed != (previous.get("removed") or {}):
                changed = True
            for rkey, rrev in list(auth_removed.items()):
                old = merged_objects.get(rkey)
                if old is not None:
                    if rrev >= old["v"]:
                        del merged_objects[rkey]
                        changed = True
                    else:
                        auth_removed.pop(rkey, None)
            view["objects"] = merged_objects
            view["removed"] = auth_removed
        else:
            # Apply tombstones on full view too
            for rkey, rrev in (view.get("removed") or {}).items():
                old = view["objects"].get(rkey)
                if old is not None and rrev >= old["v"]:
                    del view["objects"][rkey]
            if previous and view["objects"] != previous["objects"]:
                changed = True
        view["state_hash"] = compute_state_hash(view)
        self.view = view
        if changed:
            self.view_revision += 1

    def _read_pose_shm(self):
        if not self.pose_shm or not self.pose_shm.active:
            return None
        seq, raw = self.pose_shm.read_latest()
        if raw is None or seq <= self._pose_shm_seq:
            return None
        try:
            frame = json.loads(raw)
        except (ValueError, RecursionError) as exc:
            self._pose_shm_seq = seq
            self._frame_fault(self.pose_shm.path, type(exc).__name__)
            return None
        if not isinstance(frame, dict) or frame.get("token") != self.token:
            return None
        self._pose_shm_seq = seq
        if not position(frame.get("p")) or not isinstance(frame.get("map"), str) or frame["map"] not in MAPS:
            self._frame_fault(self.pose_shm.path, "pose_or_map")
            return None
        obs_seq = frame.get("obs_seq")
        if obs_seq is not None and not valid_counter(obs_seq):
            self._frame_fault(self.pose_shm.path, "sequence")
            return None
        if obs_seq:
            previous = self.pose_obs_seq
            if obs_seq <= previous:
                return None
            if previous and obs_seq > previous + 1:
                self.ipc_drops += obs_seq - previous - 1
            self.pose_obs_seq = obs_seq
        self._frame_errors.pop(self.pose_shm.path, None)
        self.last_pose_at = time.monotonic()
        self._pose_shm_active = True
        return frame

    def receive_motion(self, peer, data, now):
        if peer not in self.modern or peer not in self.last:
            return False
        decoded = decode_motion(data, self.token if self.host else self.accepted.get(peer))
        if not decoded or not self.view:
            return False
        seq, epoch, players, neighbor = decoded
        if seq <= self.motion_seqs.get(peer, 0) or epoch != self.view["epoch"]:
            return False
        if self.host:
            if peer != self.host or peer not in players:
                return False
            self.view["players"], self.view["neighbor"] = players, neighbor
        else:
            if players.keys() != {peer} or neighbor is not None:
                return False
            existing = self.world.players.get(peer, {})
            new_p = dict(players[peer])
            if peer not in self.pump_peers:
                new_p.pop("pump", None)
            if peer not in self.skin_peers or (new_p.get("skin") == 7 and peer not in self.rattical_peers):
                new_p.pop("skin", None)
            if existing.get("underwater"):
                new_p["underwater"] = True
            if (peer not in self.emote_peers or new_p.get("underwater") or peer in self.world.impacts
                    or not self.world.recoveries.get(peer, {}).get("acked", True)):
                new_p.pop("emote", None)
            self.world.players[peer] = new_p
            if not new_p["cut"] and is_safe_pose(new_p["p"], new_p.get("underwater", False)):
                self.world.last_safe_pose[peer] = new_p["p"]
        if self.host and self._motion_fallback:
            self._motion_fallback = False
            _log(logging.INFO, "INFO", "Motion stream recovered seq=%d epoch=%d", seq, epoch,
                 throttle_key=("motion_ok",), interval=5)
        self.last_motion_at[peer] = now
        self.last[peer], self.motion_seqs[peer] = now, seq
        self.measure(peer, "motion_rx", len(data))
        return True

    def send_world(self, peer, now):
        epoch = self.world.epoch
        self._rebuild_object_keys()
        previous = self.world_sent.get(peer)
        full = previous is None or previous[0] != epoch
        sent = {} if full else previous[3]
        cursor = 0 if full else previous[4]
        keys = self.object_keys

        # Clean sent cache of removed keys
        if sent and len(sent) > len(self.world.objects):
            for dead_key in [k for k in sent if k not in self.world.objects]:
                sent.pop(dead_key, None)

        # Initialize chunked full snapshot plan when joining / map change / resync
        plan = self._chunk_plan.get(peer)
        if full:
            self.chunk_serial += 1
            total = max(1, (len(keys) + WORLD_BATCH - 1) // WORLD_BATCH)
            plan = {"id": self.chunk_serial, "keys": list(keys), "total": total, "next_index": 0}
            self._chunk_plan[peer] = plan

        host_player = self.world.players[self.io.me]
        snap = self.world.snapshot()
        impacts = snap["impacts"]
        acks = self.world.drain_acks(peer)
        meta = (
            host_player["cut"], self.world.flags, self.world.checkpoint, impacts,
            snap["keyring"], snap["lockers"], snap["cart_pusher"], snap["barrier"],
            snap["recoveries"], snap["removed"], self.world.neighbor_state,
        )

        batch = {}
        chunk_meta = None
        if plan is not None:
            idx = plan["next_index"]
            start = idx * WORLD_BATCH
            for key in plan["keys"][start:start + WORLD_BATCH]:
                obj = self.world.objects.get(key)
                if obj is not None:
                    batch[key] = obj
            chunk_meta = {"id": plan["id"], "index": idx, "total": plan["total"]}
        else:
            # Tier-prioritized urgent state/owner changes first (Tier 0 -> Tier 1 -> Tier 2)
            for key in keys:
                earlier = sent.get(key)
                obj = self.world.objects[key]
                tier = object_tier(obj["k"])
                if (earlier is not None and earlier[1:] != (obj["s"], obj["owner"])) or (
                        earlier is None and (tier == 0 or obj["s"])):
                    batch[key] = obj
                    if len(batch) == WORLD_BATCH // 2:
                        break
            # Rotate across remaining dirty objects so continuously moving props don't starve others
            if keys:
                cursor %= len(keys)
                for _ in keys:
                    if len(batch) == WORLD_BATCH:
                        break
                    key = keys[cursor]
                    cursor = (cursor + 1) % len(keys)
                    obj = self.world.objects[key]
                    earlier = sent.get(key)
                    if earlier is None or earlier[0] != obj["v"]:
                        batch[key] = obj

        if not full and plan is None and not batch and not acks and meta == previous[1] and now < previous[2]:
            return
        if self._backlogged(peer, now):
            if acks:
                # Put ACKs back if queued_bytes throttled this tick
                self.world.pending_acks.setdefault(peer, []).extend(acks)
            return

        snapshot = dict(
            map=self.world.map,
            epoch=epoch,
            players={self.io.me: host_player},
            flags=self.world.flags,
            checkpoint=self.world.checkpoint,
            objects=batch,
            impacts=impacts,
            keyring=snap["keyring"],
            lockers=snap["lockers"],
            cart_pusher=snap["cart_pusher"],
            removed=snap["removed"],
            barrier=snap["barrier"],
            recoveries=snap["recoveries"],
            neighbor_state=self.world.neighbor_state,
            mods=snap["mods"],
            state_rev=snap["state_rev"],
            state_hash=snap["state_hash"],
        )
        wire_fields = dict(world=snapshot, delta=not full, **self._ping_fields(peer, now))
        if chunk_meta is not None:
            wire_fields["chunk"] = chunk_meta
        if acks:
            wire_fields["acks"] = acks

        if self.send(peer, True, **wire_fields):
            sent.update((key, (obj["v"], obj["s"], obj["owner"])) for key, obj in batch.items())
            self.world_sent[peer] = (epoch, meta, now + 2, sent, cursor)
            if plan is not None:
                plan["next_index"] += 1
                if plan["next_index"] >= plan["total"]:
                    self._chunk_plan.pop(peer, None)
        elif acks:
            self.world.pending_acks.setdefault(peer, []).extend(acks)

    def _collect_guest_intents(self, frame: dict) -> list[dict]:
        intents = []
        frame_intents = frame.get("intents")
        if isinstance(frame_intents, list):
            for item in frame_intents[:MAX_INTENTS_PER_FRAME]:
                if isinstance(item, dict) and valid_counter(item.get("req_id")):
                    rid = item["req_id"]
                    if rid not in self._sent_intent_ids:
                        intents.append(item)
                        self._sent_intent_ids.add(rid)
        if self._queued_intents:
            take = MAX_INTENTS_PER_FRAME - len(intents)
            if take > 0:
                intents.extend(self._queued_intents[:take])
                del self._queued_intents[:take]
        if len(self._sent_intent_ids) > MAX_ACKS_HISTORY * 2:
            self._sent_intent_ids.clear()
        return intents

    def _backlogged(self, peer, now):
        state = self.io.connection_state(peer) if hasattr(self.io, "connection_state") else None
        if state is not None and state.queued_bytes >= WORLD_QUEUE_LIMIT:
            since = self._queue_since.setdefault(peer, now)
            _log(logging.WARNING, "WARN", "World queue stalled peer=%s bytes=%d elapsed_s=%.2f",
                 self._actor_label(peer), state.queued_bytes, now - since,
                 throttle_key=("queue", peer), interval=5)
            return True
        since = self._queue_since.pop(peer, None)
        if since is not None:
            _log(logging.INFO, "INFO", "World queue drained peer=%s elapsed_s=%.2f",
                 self._actor_label(peer), now - since, throttle_key=("drained", peer), interval=5)
        return False

    def send_guest_world(self, now):
        frame = self.frame
        if self.view and frame.get("map") == self.view["map"] and frame.get("epoch") == self.view["epoch"]:
            samples = frame.get("objects", {})
            intents = self._collect_guest_intents(frame)
            if isinstance(samples, dict):
                held = frame.get("held")
                selection = (frame["epoch"], held)
                batch = {}
                for key, obj in samples.items():
                    if self.proposals.get(key) != obj:
                        batch[key] = obj
                    if len(batch) == WORLD_BATCH:
                        break
                if batch or intents or (isinstance(held, str) and selection != self.sent_held):
                    if self._backlogged(self.host, now):
                        if intents:
                            self._queued_intents = intents + self._queued_intents
                        return
                    changes = dict(
                        map=frame["map"],
                        epoch=frame["epoch"],
                        p=frame.get("p"),
                        cut=frame.get("cut") is True,
                        underwater=frame.get("underwater") is True,
                        objects=batch,
                    )
                    if isinstance(held, str):
                        changes["held"] = held
                    if intents:
                        changes["intents"] = intents
                    if self.send(self.host, True, changes=changes, **self._ping_fields(self.host, now)):
                        self.proposals.update(batch)
                        self.sent_held = selection
                        self.next_guest_world = now + 2
                    elif intents:
                        self._queued_intents = intents + self._queued_intents
                    return
                self.proposals = {key: obj for key, obj in self.proposals.items() if key in samples}
        elif self._queued_intents and self.view:
            intents = self._queued_intents[:MAX_INTENTS_PER_FRAME]
            changes = dict(
                map=self.view["map"],
                epoch=self.view["epoch"],
                p=self.frame.get("p") or DEFAULT_SAFE_SPAWN,
                cut=self.frame.get("cut") is True,
                objects={},
                intents=intents,
            )
            if self.send(self.host, True, changes=changes, **self._ping_fields(self.host, now)):
                del self._queued_intents[:len(intents)]
                self.next_guest_world = now + 2
                return
        if now >= self.next_guest_world and self.send(self.host, True, changes={}, **self._ping_fields(self.host, now)):
            self.next_guest_world = now + 2

    def _fresh_pose(self, name, epoch, now):
        p = self.pose_frame
        return bool(p and p.get("map") == name and p.get("epoch") == epoch
                    and position(p.get("p"))
                    and (self.last_pose_at is None or now - self.last_pose_at <= 0.8))

    def _request_repair(self, now, reason):
        if self._last_resync_at is not None and now - self._last_resync_at < 2:
            return
        self._last_resync_at = now
        epoch = self.view["epoch"] if self.view else 0
        sent = self.send(self.host, True, resync=True, epoch=epoch)
        self._sync_log("snapshot_repair", epoch=epoch, rev=self.view_revision,
                       outcome="requested" if sent else "send_failed", extra={"reason": reason})

    def _send_local_motion(self, now):
        if not self.view:
            return
        epoch, name = self.view["epoch"], self.view["map"]
        if not name:
            return
        use_pose = self._fresh_pose(name, epoch, now)
        fallback = not use_pose and self.pose_frame is not None
        if fallback != self._pose_fallback:
            self._pose_fallback = fallback
            _log(logging.INFO, "INFO", "Motion source=%s map=%s epoch=%d pose_seq=%d world_seq=%d",
                 "world" if fallback else "pose", name, epoch, self.pose_obs_seq, self.ack_seq,
                 throttle_key=("motion_source", fallback), interval=5)
        local = self.pose_frame if use_pose else self.frame
        if local.get("map") == name and position(local.get("p")) and (
                not self.host or local.get("epoch") == epoch):
            p = pose(local["p"])
            player = dict(p=p, cut=local.get("cut") is True)
            if local.get("pump") is True:
                player["pump"] = True
            if skin_id(local.get("skin")):
                player["skin"] = local["skin"]
            if local.get("underwater") is True:
                player["underwater"] = True
            elif not player["cut"] and emote_id(local.get("emote")):
                player["emote"] = local["emote"]
            if not self.host:
                self.world.players[self.io.me] = player
                n = local.get("neighbor")
                self.world.neighbor = pose(n) if not player["cut"] and position(n) else None
                self.view["neighbor"] = self.world.neighbor
            self._last_motion_tx_at = now
            if self.modern:
                self.motion_seq += 1
                motions = {self.io.me: player} if self.host else self.world.players
                packets = {}
                for peer in self.modern:
                    enabled = (peer in self.emote_peers, peer in self.skin_peers, peer in self.pump_peers,
                               peer in self.rattical_peers)
                    if enabled not in packets:
                        packets[enabled] = encode_motion(self.token, self.motion_seq, epoch, motions,
                            None if self.host else self.world.neighbor, emotes=enabled[0], skins=enabled[1],
                            pumps=enabled[2], rattical=enabled[3])
                    packet = packets[enabled]
                    wire = packet if self.host else bytes.fromhex(self.accepted[peer]) + packet[8:]
                    if self.io.send_motion(peer, wire) is not False:
                        self.measure(peer, "motion_tx", len(packet))

    def _publish_motion(self, now, force_file=False):
        if not self.view:
            return
        epoch, name = self.view["epoch"], self.view["map"]
        if not name:
            return
        neighbor = self.view["neighbor"]
        roster = self.view["players"] if self.host else self.world.players
        players = [(who, pl["p"], pl["cut"], emote_id(pl.get("emote")), skin_id(pl.get("skin")), pl.get("pump") is True)
                   for who, pl in roster.items() if who != self.io.me]
        if neighbor is not None and self.host:
            players.append(("0", neighbor, False, 0, 0, False))
        # A heartbeat also lets Lua distinguish an idle snapshot from a stopped bridge.
        motion_view = name, epoch, players
        if motion_view != self.last_motion_view or now >= self.next_motion_heartbeat or force_file:
            self.motion_generation += 1
            # A local generation tracks file updates. The host sequence preserves
            # packet spacing when a guest reads multiple updates in one tick.
            source_seq = self.motion_seqs.get(self.host) if self.host else None
            timing = f" {source_seq}" if source_seq else ""
            rows = [f"{self.token} {name} {epoch} {self.motion_generation}{timing}"]
            rows.extend("%s %.1f %.1f %.1f %.1f %d" % (who, p["x"], p["y"], p["z"], p["a"], cut)
                        + (f" 0 {skin} P" if pump and not cut and not emote else
                           f" {emote} {skin}" if skin else f" {emote}" if emote else "")
                        for who, p, cut, emote, skin, pump in players)
            text = "\n".join(rows) + "\n"
            shm_ok = False
            if self.motion_shm and self.motion_shm.active:
                shm_ok = self.motion_shm.write_slot(self.motion_generation, text.encode("utf-8"))
            need_file = force_file or not shm_ok or self._custom_write or not self._pose_shm_active
            file_ok = self.publish(self.pose_output, text) if need_file else True
            if file_ok if need_file else shm_ok:
                self.last_motion_view = motion_view
                self.next_motion_heartbeat = now + 0.1

    def tick_motion(self, now):
        if not self._pose_shm_active or self.last_pose_at is None or now - self.last_pose_at > 0.5:
            new_frame = self.read_local(self.pose_source, 4096)
            if new_frame is not None:
                self.pose_frame = new_frame
        if not self._pose_shm_active or now - self._last_motion_tx_at >= MOTION_INTERVAL:
            self._send_local_motion(now)
        self._publish_motion(now)

    def tick(self):
        now = time.monotonic()
        self._max_gap = max(self._max_gap, now - self._last_tick)
        self._last_tick = now
        if self.host and self.admit is not None and not self.admit(self.host):
            _log(logging.ERROR, "ERROR", "Host authorization ended")
            self.disconnect_reason = "admit_revoked"
            raise TimeoutError("Steam host authorization ended")
        if self.password_gate:
            self.password_gate.tick(now)
            if not self.host and self.admit:
                for peer in list(self.password_gate.accepted):
                    if not self.admit(peer):
                        _log(logging.WARNING, "WARN", "Revoked password-authenticated peer reason=admit_failed peer=%s",
                             self._actor_label(peer))
                        self.password_gate.drop(peer)
        for peer, data in self.io.receive():
            if self.password_gate and self.password_gate.process(peer, data, now):
                continue
            try:
                self.receive(peer, decode(data), now, len(data))
            except (TypeError, ValueError, KeyError, IndexError, OverflowError, RecursionError) as exc:
                _log(logging.WARNING, "WARN", "Malformed world packet dropped peer=%s bytes=%d error=%s",
                     self._actor_label(peer), len(data), type(exc).__name__, throttle_key=("bad_world", peer))
        motion_rx_count = 0
        if self.split_supported:
            for peer, data in self.io.receive_motion():
                if (self.admit is None or self.admit(peer)) and (
                        not self.password_gate or self.password_gate.authenticated(peer)):
                    if self.receive_motion(peer, data, now):
                        motion_rx_count += 1
        shm_pose = self._read_pose_shm()
        if shm_pose is not None:
            self.pose_frame = shm_pose
            self._send_local_motion(now)
        if motion_rx_count > 0:
            self._publish_motion(now)
        for peer, seen in list(self.last.items()):
            if now - seen > 45 or self.admit is not None and not self.admit(peer):
                reason = "timeout" if now - seen > 45 else "admit_revoked"
                if self.host:
                    _log(logging.ERROR, "ERROR", "Host disconnected reason=%s idle_s=%.1f", reason, now - seen)
                    self.disconnect_reason = reason
                    raise TimeoutError("Steam host disconnected")
                _log(logging.WARNING, "WARN", "Guest dropped peer=%s reason=%s idle_s=%.1f",
                     self._actor_label(peer), reason, now - seen)
                self.world.leave(peer)
                if hasattr(self.io, "drop"):
                    self.io.drop(peer)
                self.last.pop(peer)
                self.accepted.pop(peer, None)
                self.reset_peer(peer)
                if self.password_gate:
                    self.password_gate.drop(peer)
        if self.host and self._rx_chunk and now - self._rx_chunk["progress_at"] > 4:
            self._request_repair(now, "chunk_timeout")
        if self.host and not self.view and now - self.start > 60:
            _log(logging.ERROR, "ERROR", "No host snapshot received within 60s")
            self.disconnect_reason = "timeout"
            raise TimeoutError("No host snapshot")
        if (self.host and not self.room and now >= self.next_hello
                and (not self.password_gate or self.password_gate.authenticated(self.host))):
            _log(logging.INFO, "INFO", "Sending co-op hello to host",
                 throttle_key=("send_hello", self.host), interval=6.0)
            self.send(self.host, True, hello=self.token, motion=self.split_supported, emotes=True, skins=True,
                      pumps=True, rattical=True)
            self.next_hello = now + 2
        if now >= self.next_send:
            self.next_send = max(now, self.next_send) + WORLD_INTERVAL
            self.tick_world(now)
        if now >= self.next_motion:
            self.next_motion = (self.next_motion if now - self.next_motion < MOTION_INTERVAL
                                else now) + MOTION_INTERVAL
            self.tick_motion(now)
        self.log_rates(now)

    def _compact_replica(self, out, now):
        # Cumulative changes since a full frame acknowledged by the game. A
        # missed file rotation cannot lose a change. Never chain delta frames.
        objects = out["objects"]
        if len(objects) < 80:
            return
        ack = (self.pose_frame or {}).get("replica_base")
        base = self._ipc_bases.get(ack) if valid_counter(ack) else None
        identity = out["map"], out["epoch"]
        if base and base[0] == identity and now - base[1] < 12:
            versions = base[2]
            if versions.keys() <= objects.keys():
                changed = {k: v for k, v in objects.items() if versions.get(k) != v.get("v")}
                if len(changed) < len(objects) * 0.4:
                    out["objects"] = changed
                    out["replica_base"] = ack
                    if "authored" in out:
                        out["authored"] = {k: out["authored"][k] for k in changed if k in out["authored"]}
                    return
        self._ipc_bases[out["replica_seq"]] = (identity, now, {k: v.get("v") for k, v in objects.items()})
        if len(self._ipc_bases) > 8:
            del self._ipc_bases[next(iter(self._ipc_bases))]

    def tick_world(self, now):
        frame = self.read_local(self.source, 2000000)
        if frame is not None:
            self.frame = frame
        # Track IPC observation staleness so stale host self.frame is never silently masked
        if self.last_obs_at > 0.0 and (now - self.last_obs_at) > IPC_STALE_SECONDS:
            if not self.ipc_stale:
                self.ipc_stale = True
                _log(logging.WARNING, "WARN", "Local observation IPC stale age_ms=%.1f",
                     (now - self.last_obs_at) * 1000.0, throttle_key=("ipc_stale",), interval=5.0)
        if self.host:
            if self.room:
                if self.host in self.modern:
                    self.send_guest_world(now)
                else:
                    frame = self.frame
                    p = self.pose_frame
                    if self._fresh_pose(frame.get("map"), frame.get("epoch"), now):
                        frame = dict(frame, p=p["p"], cut=p.get("cut") is True)
                    intents = self._collect_guest_intents(frame)
                    if intents:
                        frame = dict(frame, intents=intents)
                    self.send(self.host, frame=frame, **self._ping_fields(self.host, now))
        else:
            self.world.expire_impacts(now)
            if self.frame and self.frame is not self.observed_frame:
                self.observed_frame = self.frame
                old_epoch = self.world.epoch
                self.world.observe(self.io.me, self.frame, True,
                                   update_motion=not self._fresh_pose(self.frame.get("map"), self.world.epoch, now))
                if self.world.epoch != old_epoch:
                    self.baseline.clear()
                    self.world_sent.clear()
                    self._chunk_plan.clear()
                    self.object_keys = ()
                    self._object_keys_version = -1
                self._rebuild_object_keys()
                host_acks = self.world.drain_acks(self.io.me)
                if host_acks:
                    self.recent_acks.extend(host_acks)
                    self._acks_seq += len(host_acks)
                    if len(self.recent_acks) > MAX_ACKS_HISTORY:
                        del self.recent_acks[:-MAX_ACKS_HISTORY]
            self.view = self.world.snapshot()
            if self.world.map:
                for peer in self.last:
                    if peer in self.modern:
                        self.send_world(peer, now)
                        continue
                    state = self.view.copy()
                    full = now >= self.baseline.get(peer, (0, {}))[0]
                    if not full:
                        previous = self.baseline[peer][1]
                        state["objects"] = {k: o for k, o in self.world.objects.items()
                                            if previous.get(k) != o["v"]}
                    peer_acks = self.world.drain_acks(peer)
                    wire = dict(snapshot=state, delta=not full, **self._ping_fields(peer, now))
                    if peer_acks:
                        wire["acks"] = peer_acks
                    if self.send(peer, full, **wire) and full:
                        self.baseline[peer] = (now + 1.5, {k: o["v"] for k, o in self.world.objects.items()})
        if self.view:
            acks_snapshot = list(self.recent_acks)
            signature = (
                self.view["epoch"],
                self.view_revision if self.host else self.world.revision,
                self.view["flags"],
                self.view["checkpoint"],
                self._acks_seq,
                acks_snapshot[-1]["req_id"] if acks_snapshot else 0,
                self.ipc_stale,
                self.disconnect_reason,
            )
            if signature == self.last_replica and now < self.next_replica:
                return
            stats = self.ipc_stats()
            out = dict(
                self.view,
                me=self.io.me,
                token=self.token,
                trace_id=self.trace_id,
                guest=bool(self.host),
                path=MAPS.get(self.view["map"]),
                ts=int(time.time()),
                goodbye=self.disconnect_reason,
                acks=acks_snapshot,
                **stats,
            )
            if not self.host:
                out["authored"] = self.world.authored
            self.replica_generation += 1
            out["replica_seq"] = self.replica_generation
            self._compact_replica(out, now)
            if self.publish(self.output, f"-- {self.replica_generation}\nreturn " + self.serialize(out) + "\n"):
                self.last_replica = signature
                self.next_replica = now + 2
