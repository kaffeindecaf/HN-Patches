import collections
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "native-menu/bridge"))

from steam_matchmaking import BUILD, FRIENDS, OPEN, PROJECT, PROTOCOL, SteamMatchmaking
from steam_password import PasswordGate, PasswordRejected, client_context, new_server_context


HOST = "76561198000000001"
GUEST = "76561198000000002"
LOBBY = 123456


class MatchmakingTests(unittest.TestCase):
    def setUp(self):
        signatures = {}
        self.api = signatures
        self.match = SteamMatchmaking(lambda name, *args: signatures.get(name, lambda *args: None),
                                      object(), object(), object(), HOST)
        self.data = {b"kp_project": PROJECT, b"kp_build": BUILD, b"kp_protocol": PROTOCOL,
                     b"kp_host": HOST.encode(), b"kp_access": FRIENDS.encode(), b"kp_act": b"Act 2"}
        self.match.get_data = lambda lobby, key: self.data.get(key)
        self.match.get_owner = lambda lobby: int(HOST) if self.joined else 0
        self.joined = True
        self.match.count_members = lambda lobby: 2
        self.match.member_at = lambda lobby, i: int((HOST, GUEST)[i])
        self.match.member_limit = lambda lobby: 4
        self.match.lobby = LOBBY
        self.match.owner = HOST
        self.match.host_info = {"access": FRIENDS}

    def test_discovery_works_before_owner_can_be_verified(self):
        self.joined = False
        self.data[b"kp_access"] = OPEN.encode()
        self.assertEqual(self.match._describe(LOBBY)["act"], "Act 2")
        self.assertIsNone(self.match._describe(LOBBY, joined=True))

    def test_admission_checks_membership_and_live_friendship(self):
        self.match.relationship = lambda user: 3
        self.assertTrue(self.match.admitted(GUEST))
        self.match.relationship = lambda user: 1
        self.assertFalse(self.match.admitted(GUEST))
        self.match.relationship = lambda user: 3
        self.match.count_members = lambda lobby: 1
        self.assertFalse(self.match.admitted(GUEST))

    def test_forwarded_invite_does_not_authorize_guest(self):
        self.match.me = GUEST
        self.match.lobby = 0
        self.match.relationship = lambda user: 2
        left = []
        self.match.leave = left.append
        reply = type("Reply", (), {"result": 1, "lobby": LOBBY})
        self.match._on_join(reply, LOBBY)
        self.assertEqual(left, [LOBBY])
        self.assertEqual(self.match.lobby, 0)

    def test_host_closes_lobby_for_waiting_guests(self):
        self.match.set_data = lambda lobby, k, v: self.data.update({k:v})
        self.match.set_joinable = lambda lobby, enabled: None
        left = []
        self.match.leave = left.append
        self.match.leave_current()
        self.assertEqual(self.data[b"kp_closed"], b"1")
        self.match.me, self.match.owner, self.match.lobby = GUEST, HOST, LOBBY
        self.assertIsNone(self.match.current())
        self.assertEqual(left, [LOBBY, LOBBY])
        self.assertFalse(self.match.lobby)

    def test_reject_owner_change_even_if_metadata_remains(self):
        self.match.get_owner = lambda lobby: int(GUEST)
        self.match.set_joinable = lambda lobby, enabled: None
        left = []
        self.match.leave = left.append
        self.assertIsNone(self.match.current())
        self.assertEqual(left, [LOBBY])


class PasswordTransportTests(unittest.TestCase):
    def exchange(self, password, wrong_certificate=False):
        server_context, pem = new_server_context()
        if wrong_certificate:
            _, pem = new_server_context()
        outbound = collections.deque()
        packets = []

        class Link:
            def __init__(self, me):
                self.me = me

            def send(self, to, data, reliable):
                self.assert_reliable(reliable)
                outbound.append((self.me, to, data))
                packets.append(data)
                return True

            @staticmethod
            def assert_reliable(reliable):
                if not reliable:
                    raise AssertionError("TLS must use reliable packets")

        server = PasswordGate(Link(HOST), server_context, b"private-example-phrase")
        client = PasswordGate(Link(GUEST), client_context(pem), password, host=HOST)
        client.tick(0)
        while outbound:
            who, target, data = outbound.popleft()
            self.assertNotIn(password, data)
            gate = server if target == HOST else client
            gate.process(who, data, 1)
        return server, client, packets

    def test_password_round_trip_uses_tls(self):
        server, client, packets = self.exchange(b"private-example-phrase")
        self.assertGreater(len(packets), 2)
        self.assertTrue(server.authenticated(GUEST))
        self.assertTrue(client.authenticated(HOST))
        server.drop(GUEST)
        self.assertFalse(server.authenticated(GUEST))

    def test_wrong_password_is_rejected(self):
        with self.assertRaises(PasswordRejected):
            self.exchange(b"incorrect-example-phrase")

    def test_certificates_are_bound_to_this_lobby(self):
        with self.assertRaises(ConnectionError):
            self.exchange(b"private-example-phrase", wrong_certificate=True)


if __name__ == "__main__":
    unittest.main()
