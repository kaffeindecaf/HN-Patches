"""Steam v139 lobbies for the Hello Neighbor retail bridge."""

import ctypes as c
from dataclasses import dataclass
import logging
import time

from coop_sync import steam_id

LOGGER = logging.getLogger("kaffeins.steam_matchmaking")
LOGGER.addHandler(logging.NullHandler())
_MISMATCH_LEVEL = 35


def _log(level: int, severity: str, msg: str, *args) -> None:
    LOGGER.log(level, msg, *args, extra={"severity": severity, "component": "steam_matchmaking"})

APP_ID = 521890
PROJECT = b"kaffeins-patches"
PROTOCOL = b"steam-lobby-1"
BUILD = b"4340169"
ACTS = {"Act 1", "Act 1 Basement", "Act 2", "Act 3"}
OPEN, PASSWORD, FRIENDS = "open", "password", "friends_only"
MAX_RESULTS = 40
u64, u32, ptr = c.c_uint64, c.c_uint32, c.c_void_p


class LobbyCreated(c.Structure):
    _fields_ = [("result", c.c_int), ("lobby", u64)]


class LobbyEntered(c.Structure):
    _fields_ = [("lobby", u64), ("permissions", u32), ("locked", c.c_bool), ("result", u32)]


class LobbyListed(c.Structure):
    _fields_ = [("count", u32)]


class FriendGame(c.Structure):
    _fields_ = [("game", u64), ("ip", u32), ("game_port", c.c_uint16),
                ("query_port", c.c_uint16), ("lobby", u64)]


@dataclass(frozen=True)
class Pending:
    kind: str
    handle: int
    deadline: float
    host_info: dict | None = None
    lobby: int = 0


def valid_lobby(value):
    return type(value) is str and 1 <= len(value) <= 20 and value.isascii() and value.isdecimal() and (
        0 < int(value) < 2**64 and str(int(value)) == value
    )


def display_text(text, limit=48):
    return "".join(ch for ch in text if ch.isprintable()).strip()[:limit]


class SteamMatchmaking:
    def __init__(self, api, utils, matchmaking, friends, me):
        self.me = me
        self.pending = None
        self.lobby = 0
        self.owner = ""
        self.host_info = None
        self.results = []
        self.invite_request = ""
        self.status = ""
        self.cancelled = False
        self.friend_candidates = set()
        self.friend_refresh_until = 0

        def bind(group, obj, name, result, *args):
            function = api(f"SteamAPI_ISteam{group}_{name}", result, ptr, *args)
            return lambda *values: function(obj, *values)

        def match(name, result, *args):
            return bind("Matchmaking", matchmaking, name, result, *args)

        def friend(name, result, *args):
            return bind("Friends", friends, name, result, *args)

        self.completed = bind("Utils", utils, "IsAPICallCompleted", c.c_bool, u64, ptr)
        self.result = bind("Utils", utils, "GetAPICallResult", c.c_bool, u64, ptr, c.c_int, c.c_int, ptr)
        self.create = match("CreateLobby", u64, c.c_int, c.c_int)
        self.join = match("JoinLobby", u64, u64)
        self.leave = match("LeaveLobby", None, u64)
        self.get_owner = match("GetLobbyOwner", u64, u64)
        self.get_data = match("GetLobbyData", c.c_char_p, u64, c.c_char_p)
        self.set_data = match("SetLobbyData", c.c_bool, u64, c.c_char_p, c.c_char_p)
        self.set_joinable = match("SetLobbyJoinable", c.c_bool, u64, c.c_bool)
        self.count_members = match("GetNumLobbyMembers", c.c_int, u64)
        self.member_at = match("GetLobbyMemberByIndex", u64, u64, c.c_int)
        self.member_limit = match("GetLobbyMemberLimit", c.c_int, u64)
        self.filter = match("AddRequestLobbyListStringFilter", None, c.c_char_p, c.c_char_p, c.c_int)
        self.max_results = match("AddRequestLobbyListResultCountFilter", None, c.c_int)
        self.search = match("RequestLobbyList", u64)
        self.result_at = match("GetLobbyByIndex", u64, c.c_int)
        self.request_data = match("RequestLobbyData", c.c_bool, u64)
        self.invite = match("InviteUserToLobby", c.c_bool, u64, u64)
        self.relationship = friend("GetFriendRelationship", c.c_int, u64)
        self.friend_count = friend("GetFriendCount", c.c_int, c.c_int)
        self.friend_at = friend("GetFriendByIndex", u64, c.c_int, c.c_int)
        self.friend_name = friend("GetFriendPersonaName", c.c_char_p, u64)
        self.friend_game = friend("GetFriendGamePlayed", c.c_bool, u64, ptr)

    def is_friend(self, who):
        return steam_id(who) and self.relationship(int(who)) == 3

    def friends(self):
        immediate = 4
        for index in range(min(512, self.friend_count(immediate))):
            who = str(self.friend_at(index, immediate))
            if self.is_friend(who):
                name = (self.friend_name(int(who)) or b"").decode("utf-8", "replace")
                yield {"id": who, "name": display_text(name) or "Steam friend"}

    def member(self, who):
        if not self.lobby or not steam_id(who):
            return False
        for index in range(min(16, self.count_members(self.lobby))):
            if self.member_at(self.lobby, index) == int(who):
                return True
        return False

    def admitted(self, who):
        return bool(self.host_info and self.owner == self.me
                    and str(self.get_owner(self.lobby)) == self.me
                    and self.member(who)
                    and (self.host_info["access"] != FRIENDS or self.is_friend(who)))

    def send_invite(self, who):
        if not self.lobby or self.owner != self.me or not self.is_friend(who):
            return False
        return bool(self.invite(self.lobby, int(who)))

    def _begin(self, kind, handle, **fields):
        if not handle:
            self.status = "Steam could not start the request."
            _log(logging.ERROR, "ERROR", "Steam lobby request failed to start kind=%s", kind)
            return
        self.pending = Pending(kind, handle, time.monotonic() + 24, **fields)
        self.status = "Contacting Steam..."
        _log(logging.INFO, "INFO", "Steam lobby request started kind=%s handle=%s", kind, handle)

    def begin_host(self, name, act, access, capacity):
        if self.pending or self.lobby:
            return
        if act not in ACTS or access not in (OPEN, PASSWORD, FRIENDS) or type(capacity) is not int or not 2 <= capacity <= 16:
            raise ValueError("Invalid Steam lobby settings")
        info = {"name": display_text(name) or "Kaffeins Co-op", "act": act,
                "access": access, "capacity": capacity}
        self._begin("host", self.create(1 if access == FRIENDS else 2, capacity), host_info=info)

    def begin_search(self):
        if self.pending or self.lobby:
            return
        self.results = []
        self.friend_candidates.clear()
        for entry in self.friends():
            game = FriendGame()
            if self.friend_game(int(entry["id"]), c.byref(game)) and game.game == APP_ID and game.lobby:
                self.friend_candidates.add(game.lobby)
                self.request_data(game.lobby)
        self.friend_refresh_until = time.monotonic() + 12
        for key, value in ((b"kp_project", PROJECT), (b"kp_build", BUILD), (b"kp_protocol", PROTOCOL)):
            self.filter(key, value, 0)
        self.max_results(MAX_RESULTS)
        self._begin("search", self.search())

    def begin_join(self, lobby):
        if self.pending or self.lobby:
            return
        if not valid_lobby(lobby):
            self.status = "Choose a valid Steam lobby."
            return
        if self.invite_request == lobby:
            self.invite_request = ""
        self._begin("join", self.join(int(lobby)), lobby=int(lobby))

    def _describe(self, lobby, *, joined=False):
        def data(key):
            return self.get_data(lobby, key) or b""

        if (data(b"kp_project"), data(b"kp_build"), data(b"kp_protocol")) != (PROJECT, BUILD, PROTOCOL):
            return None
        act = data(b"kp_act").decode("ascii", "replace")
        access = data(b"kp_access").decode("ascii", "replace")
        claimed = data(b"kp_host").decode("ascii", "replace")
        # Steam exposes the authoritative owner only after joining.
        owner = str(self.get_owner(lobby)) if joined else claimed
        if act not in ACTS or access not in (OPEN, PASSWORD, FRIENDS) or not steam_id(owner):
            return None
        if claimed != owner or data(b"kp_closed") == b"1":
            return None
        return {"id": str(lobby), "host": owner, "access": access, "act": act,
                "name": display_text(data(b"kp_title").decode("utf-8", "replace")) or "Kaffeins Co-op",
                "count": self.count_members(lobby), "capacity": self.member_limit(lobby),
                "ready": data(b"kp_ready") == b"1"}

    def set_ready(self, ready):
        return bool(self.lobby and self.owner == self.me
                    and self.set_data(self.lobby, b"kp_ready", b"1" if ready else b"0"))

    def current(self):
        if not self.lobby:
            return None
        view = self._describe(self.lobby, joined=True)
        if view and view["host"] == self.owner:
            return view
        _log(_MISMATCH_LEVEL, "MISMATCH", "Steam lobby host invalidated lobby=%s expected_owner=%s actual_host=%s",
             self.lobby, self.owner, view["host"] if view else None)
        self.leave_current()
        self.status = "The Steam lobby host left."
        return None

    def leave_current(self):
        self.cancelled = self.pending is not None
        if self.lobby:
            _log(logging.INFO, "INFO", "Leaving Steam lobby lobby=%s owner=%s is_host=%s",
                 self.lobby, self.owner, self.owner == self.me)
            if self.owner == self.me:
                self.set_joinable(self.lobby, False)
                # Guests waiting in the lobby have no game channel for goodbye.
                self.set_data(self.lobby, b"kp_closed", b"1")
            self.leave(self.lobby)
        self.lobby, self.owner, self.host_info = 0, "", None

    def _on_host(self, reply, info):
        if reply.result != 1 or not reply.lobby:
            self.status = "Steam could not create the lobby."
            _log(logging.ERROR, "ERROR", "Steam CreateLobby failed result=%s lobby=%s", reply.result, reply.lobby)
            return
        self.lobby, self.owner, self.host_info = reply.lobby, self.me, info
        fields = {b"kp_project": PROJECT, b"kp_build": BUILD, b"kp_protocol": PROTOCOL,
                  b"kp_title": info["name"].encode(), b"kp_act": info["act"].encode(),
                  b"kp_access": info["access"].encode(), b"kp_host": self.me.encode(), b"kp_ready": b"0"}
        if not all(self.set_data(self.lobby, key, value) for key, value in fields.items()):
            _log(logging.ERROR, "ERROR", "Steam SetLobbyData failed lobby=%s", self.lobby)
            self.leave_current()
            self.status = "Steam lobby settings could not be published."
        else:
            _log(logging.INFO, "INFO", "Steam lobby created lobby=%s act=%s access=%s capacity=%s",
                 self.lobby, info["act"], info["access"], info["capacity"])
            self.status = "Steam lobby created."

    def _on_join(self, reply, expected):
        if reply.result != 1:
            self.status = "Steam could not join this lobby."
            _log(logging.ERROR, "ERROR", "Steam JoinLobby failed expected=%s result=%s", expected, reply.result)
            return
        view = self._describe(reply.lobby, joined=True) if reply.lobby == expected else None
        if (not view or view["host"] == self.me
                or (view["access"] == FRIENDS and not self.is_friend(view["host"]))):
            _log(_MISMATCH_LEVEL, "MISMATCH", "Steam lobby join rejected lobby=%s expected=%s compatible=%s access=%s host=%s",
                 reply.lobby, expected, bool(view), view["access"] if view else None, view["host"] if view else None)
            self.leave(reply.lobby)
            self.status = "Lobby is incompatible or its host is not your Steam friend."
            return
        self.lobby, self.owner = reply.lobby, view["host"]
        _log(logging.INFO, "INFO", "Joined Steam lobby lobby=%s host=%s act=%s access=%s",
             self.lobby, self.owner, view["act"], view["access"])
        self.status = "Joined the Steam lobby."

    def tick(self):
        if self.friend_candidates and time.monotonic() < self.friend_refresh_until:
            visible = {view["id"] for view in self.results}
            for lobby in sorted(self.friend_candidates):
                view = self._describe(lobby)
                if view and view["id"] not in visible and self.is_friend(view["host"]):
                    self.results.append(view)
                    visible.add(view["id"])
        pending = self.pending
        if not pending:
            return
        failed = c.c_bool()
        if not self.completed(pending.handle, c.byref(failed)):
            if time.monotonic() > pending.deadline:
                # Steam can still return a late join or create result. Drain it and
                # leave any membership before permitting another request.
                if not self.cancelled:
                    _log(logging.WARNING, "WARN", "Steam lobby request timed out kind=%s handle=%s",
                         pending.kind, pending.handle)
                self.cancelled = True
                self.status = "Steam request timed out. Waiting for cleanup."
            return
        self.pending = None
        cancelled, self.cancelled = self.cancelled, False
        callback, structure = {"host": (513, LobbyCreated), "join": (504, LobbyEntered),
                               "search": (510, LobbyListed)}[pending.kind]
        reply = structure()
        if failed.value or not self.result(pending.handle, c.byref(reply), c.sizeof(reply),
                                        callback, c.byref(failed)) or failed.value:
            _log(logging.ERROR, "ERROR", "Steam lobby API call failed kind=%s handle=%s io_failed=%s",
                 pending.kind, pending.handle, failed.value)
            self.status = "Steam lobby request failed."
        elif cancelled:
            _log(logging.INFO, "INFO", "Steam lobby request cancelled kind=%s handle=%s",
                 pending.kind, pending.handle)
            if pending.kind != "search" and reply.result == 1 and reply.lobby:
                self.leave(reply.lobby)
            self.status = "Steam request cancelled."
        elif pending.kind == "host":
            self._on_host(reply, pending.host_info)
        elif pending.kind == "join":
            self._on_join(reply, pending.lobby)
        else:
            known = {view["id"] for view in self.results}
            for i in range(min(reply.count, MAX_RESULTS)):
                view = self._describe(self.result_at(i))
                if view and view["id"] not in known and view["access"] in (OPEN, PASSWORD):
                    self.results.append(view)
                    known.add(view["id"])
            _log(logging.INFO, "INFO", "Steam lobby search finished raw_count=%d matched=%d",
                 reply.count, len(self.results))
            self.status = "Steam search finished."
