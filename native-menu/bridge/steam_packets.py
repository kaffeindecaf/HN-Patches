"""Steam v139 packet channel for the retail companion. No port listener."""
import ctypes as c
import logging
import os
from pathlib import Path
import time
from steam_matchmaking import SteamMatchmaking

P2P_ERRORS = {
    0: "none",
    1: "not_running_app",
    2: "no_rights_to_app",
    3: "destination_not_logged_in",
    4: "timeout",
    5: "max",
}

LOGGER = logging.getLogger("kaffeins.steam_packets")
LOGGER.addHandler(logging.NullHandler())
_THROTTLE: dict[tuple, float] = {}


def _log(level: int, severity: str, msg: str, *args, throttle_key=None, interval: float = 5.0) -> None:
    if throttle_key is not None:
        now = time.monotonic()
        if now - _THROTTLE.get(throttle_key, 0.0) < interval:
            return
        _THROTTLE[throttle_key] = now
    LOGGER.log(level, msg, *args, extra={"severity": severity, "component": "steam_packets"})

CHANNEL = 17341
MOTION_CHANNEL = CHANNEL + 1
LIMIT = 32768
MOTION_LIMIT = 1100
u64, u32, ptr = c.c_uint64, c.c_uint32, c.c_void_p


class Callback(c.Structure):
    _fields_ = [('vtable', ptr), ('flags', c.c_uint8), ('event', c.c_int)]


class P2PSessionState(c.Structure):
    _fields_ = [(name, c.c_uint8) for name in ('active', 'connecting', 'error', 'relay')] + [
        ('queued_bytes', c.c_int32), ('queued_packets', c.c_int32),
        ('remote_ip', u32), ('remote_port', c.c_uint16),
    ]


class SteamPackets:
    def __init__(self, path: Path, host: str):
        self.dll = c.CDLL(str(path.resolve(strict=True)))
        self.host = host
        self.pending = {}
        self.peers = set()
        self.peer_labels = {}
        self.next_peer_label = 0
        self.allow_peer = lambda peer: True
        self.matchmaking = None
        self.callbacks = []

        def api(name, result, *args):
            f = getattr(self.dll, name)
            f.restype, f.argtypes = result, args
            return f

        if not api('SteamAPI_Init', c.c_bool)():
            raise RuntimeError("Start through Steam")
        self.shutdown = api('SteamAPI_Shutdown', None)
        try:
            client = api('SteamClient', ptr)()
            self.pipe = api('SteamAPI_GetHSteamPipe', c.c_int)()
            user = api('SteamAPI_GetHSteamUser', c.c_int)()
            if not (client and user and self.pipe):
                raise RuntimeError("No Steam client")

            def interface(name, version, *handles):
                get = api('SteamAPI_ISteamClient_GetISteam' + name, ptr, ptr,
                          *([c.c_int] * len(handles)), c.c_char_p)
                obj = get(client, *handles, version)
                if not obj:
                    raise RuntimeError("Missing Steam " + name)
                return obj

            utils = interface('Utils', b'SteamUtils008', self.pipe)
            if api('SteamAPI_ISteamUtils_GetAppID', u32, ptr)(utils) != 521890:
                raise RuntimeError("Wrong Steam application")
            identity = interface('User', b'SteamUser019', user, self.pipe)
            self.me = str(api('SteamAPI_ISteamUser_GetSteamID', u64, ptr)(identity))
            if not api('SteamAPI_ISteamUser_BLoggedOn', c.c_bool, ptr)(identity):
                raise RuntimeError("Steam offline")
            self.net = interface('Networking', b'SteamNetworking005', user, self.pipe)
            self.pump = api('SteamAPI_RunCallbacks', None)
            self.unregister = api('SteamAPI_UnregisterCallback', None, ptr)
            self.register = api('SteamAPI_RegisterCallback', None, ptr, c.c_int)
            self.lobby_interfaces = lambda: (
                api, utils, interface('Matchmaking', b'SteamMatchMaking009', user, self.pipe),
                interface('Friends', b'SteamFriends015', user, self.pipe), self.me,
            )

            def net(name, *args):
                return api('SteamAPI_ISteamNetworking_' + name, c.c_bool, ptr, *args)

            self.accept = net('AcceptP2PSessionWithUser', u64)
            self.disconnect = net('CloseP2PChannelWithUser', u64, c.c_int)
            self.write = net('SendP2PPacket', u64, ptr, u32, c.c_int, c.c_int)
            self.read = net('ReadP2PPacket', ptr, u32, ptr, ptr, c.c_int)
            self.session_state = net('GetP2PSessionState', u64, ptr)
            net('AllowP2PPacketRelay', c.c_bool)(self.net, True)
            self.buf = c.create_string_buffer(1024 * 1024)
            self.packet_size, self.packet_sender = u32(), u64()
            self._callback(1202, 8, self._request)
            self._callback(1203, 16, self._connect_fail)
            self._last_state_log = 0.0
            if self.host:
                # Proactively accept replies from the explicit host we are joining.
                self.accept(self.net, int(self.host))
            _log(logging.INFO, "INFO", "SteamPackets initialized role=%s channel=%d vtable=%s",
                 "guest" if self.host else "host", CHANNEL, "msvc" if os.name == "nt" else "posix")
        except Exception as exc:
            _log(logging.ERROR, "ERROR", "SteamPackets initialization failed type=%s msg=%s",
                 type(exc).__name__, exc)
            self.shutdown()
            raise

    def _callback(self, event, length, handler):
        # Steam v139 Win64 CCallbackBase vtable layout.
        # MSVC places overloaded virtual Run(...) methods in REVERSE declaration order:
        #   slot 0: Run(void *pvParam, bool bIOFailure, SteamAPICall_t hSteamAPICall)
        #   slot 1: Run(void *pvParam)
        #   slot 2: GetCallbackSizeBytes()
        # Swapping these caused P2PSessionRequest_t (1202) to read a garbage bIOFailure byte
        # and silently drop every incoming P2P request on Windows!
        def guarded(obj, data):
            if data:
                try:
                    handler(data)
                except Exception as exc:
                    _log(logging.ERROR, "ERROR", "Steam callback error event=%d type=%s msg=%s",
                         event, type(exc).__name__, exc)

        run = c.CFUNCTYPE(None, ptr, ptr)(guarded)
        run_result = c.CFUNCTYPE(None, ptr, ptr, c.c_bool, u64)(
            lambda obj, data, failed, handle: guarded(obj, data) if not failed else None
        )
        size = c.CFUNCTYPE(c.c_int, ptr)(lambda obj: length)
        order = (run_result, run, size) if os.name == "nt" else (run, run_result, size)
        table = (ptr * 3)(*[c.cast(f, ptr) for f in order])
        callback = Callback(c.addressof(table), 0, event)
        self.register(c.byref(callback), event)
        self.callbacks.append((callback, table, run, run_result, size))

    def lobby_api(self):
        if self.matchmaking is None:
            self.matchmaking = SteamMatchmaking(*self.lobby_interfaces())
            self._callback(333, 16, self._join_requested)
        return self.matchmaking

    def _join_requested(self, data):
        lobby_id = str(u64.from_address(data).value)
        _log(logging.INFO, "INFO", "Steam lobby join invite received lobby=%s", lobby_id)
        self.matchmaking.invite_request = lobby_id

    def send(self, peer, data, reliable):
        return self._send(peer, data, 2 if reliable else 0, CHANNEL, LIMIT)

    def send_motion(self, peer, data):
        return self._send(peer, data, 1, MOTION_CHANNEL, MOTION_LIMIT)

    def _send(self, peer, data, mode, channel, limit):
        if len(data) <= limit and self.allow_peer(peer):
            self.peers.add(peer)
            ok = self.write(self.net, int(peer), data, len(data), mode, channel)
            if not ok:
                _log(logging.WARNING, "WARN", "SendP2PPacket failed peer=%s size=%d mode=%d",
                     self.peer_label(peer), len(data), mode, throttle_key=("send_fail", peer, channel), interval=5.0)
            return ok
        _log(logging.WARNING, "WARN", "Outbound packet dropped peer=%s size=%d limit=%d allowed=%s",
             self.peer_label(peer), len(data), limit, self.allow_peer(peer), throttle_key=("send_drop", peer), interval=5.0)
        return False

    def _connect_fail(self, data):
        peer = str(u64.from_address(data).value)
        err_code = int(c.c_uint8.from_address(data + 8).value)
        _log(logging.ERROR, "ERROR", "P2PSessionConnectFail peer=%s error=%d (%s)",
             self.peer_label(peer), err_code, P2P_ERRORS.get(err_code, "unknown"))

    def connection_state(self, peer):
        state = P2PSessionState()
        if self.session_state(self.net, int(peer), c.byref(state)):
            return state

    def peer_label(self, peer):
        if peer not in self.peer_labels:
            self.next_peer_label += 1
            self.peer_labels[peer] = f"peer-{self.next_peer_label}"
        return self.peer_labels[peer]

    def peer_by_label(self, label_or_id):
        if not isinstance(label_or_id, str):
            return None
        if label_or_id in self.peers or label_or_id in self.peer_labels:
            return label_or_id
        for peer, label in self.peer_labels.items():
            if label == label_or_id:
                return peer
        return None

    def flush(self):
        pump = getattr(self, "pump", None)
        if callable(pump):
            try:
                pump()
            except Exception:
                pass

    def _log_session_state(self, peer):
        state = self.connection_state(peer)
        if state is not None:
            _log(logging.INFO, "INFO", "P2PSessionState peer=%s active=%s connecting=%s err=%d(%s) relay=%s queued_bytes=%d",
                 self.peer_label(peer), bool(state.active), bool(state.connecting), state.error,
                 P2P_ERRORS.get(state.error, "unknown"), bool(state.relay), state.queued_bytes)

    def _request(self, data):
        peer = str(u64.from_address(data).value)
        if self.allow_peer(peer) and (peer == self.host or not self.host and len(self.peers) < 16):
            ok = self.accept(self.net, int(peer))
            self.peers.add(peer)
            self.pending[peer] = time.monotonic()
            _log(logging.INFO, "INFO", "Accepted P2P session request peer=%s ok=%s", self.peer_label(peer), ok)
        else:
            _log(logging.WARNING, "WARN", "Rejected P2P session request peer=%s peer_count=%d",
                 self.peer_label(peer), len(self.peers))

    def _receive(self, channel, limit, budget):
        size, sender = self.packet_size, self.packet_sender
        for _ in range(budget):
            if not self.read(self.net, self.buf, len(self.buf), c.byref(size), c.byref(sender), channel):
                break
            peer = str(sender.value)
            if size.value <= limit and (not self.host or peer == self.host) and self.allow_peer(peer):
                yield peer, self.buf[:size.value]
            else:
                _log(logging.WARNING, "WARN", "Inbound packet dropped peer=%s size=%d",
                     self.peer_label(peer), size.value, throttle_key=("recv_drop", peer), interval=5.0)
    def receive_motion(self):
        return self._receive(MOTION_CHANNEL, MOTION_LIMIT, 64)

    def receive(self):
        self.pump()
        yield from self._receive(CHANNEL, LIMIT, 32)
        now = time.monotonic()
        if now - self._last_state_log >= 5:
            self._last_state_log = now
            for peer in self.peers:
                self._log_session_state(peer)
        for peer, at in list(self.pending.items()):
            if now - at > 20:
                _log(logging.WARNING, "WARN", "P2P pending handshake timed out peer=%s", self.peer_label(peer))
                self.drop(peer)

    def drop(self, peer):
        label = self.peer_labels.get(peer, "peer-unknown")
        self.pending.pop(peer, None)
        self.peers.discard(peer)
        self.peer_labels.pop(peer, None)
        _log(logging.INFO, "INFO", "Closed P2P channel peer=%s", label)
        self.disconnect(self.net, int(peer), MOTION_CHANNEL)
        self.disconnect(self.net, int(peer), CHANNEL)

    def close(self):
        if self.matchmaking:
            self.matchmaking.leave_current()
        for callback, *_ in reversed(self.callbacks):
            self.unregister(c.byref(callback))
        for peer in list(self.peers):
            self.drop(peer)
        self.shutdown()
