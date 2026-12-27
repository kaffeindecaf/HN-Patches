"""Adversarial security, lobby admission, capacity race, malformed input, and network chaos tests.

Covers open/password/friends_only admission, password secrecy, incompatible build/protocol
rejection, concurrent capacity races, malformed/oversized/non-finite payloads, host
disconnect, simulated ~100ms RTT + jitter + packet drops + out-of-order/replayed requests.
"""

from __future__ import annotations

import concurrent.futures
import http.client
import json
import random
from threading import Thread
import time
import unittest
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from app import ClientController
from server import FaultInjector, create_server


class LobbySecurityAndValidationTests(unittest.TestCase):
    def setUp(self):
        self.now = 0.0
        self.server = create_server("127.0.0.1", 0, clock=lambda: self.now)
        self.thread = Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.addCleanup(self._stop)
        self.base = f"http://127.0.0.1:{self.server.server_port}"

    def _stop(self):
        self.server.shutdown()
        self.thread.join(timeout=3)
        self.server.server_close()

    def _req(self, path: str, body=None, *, raw: bytes | None = None, content_type: str = "application/json"):
        data = json.dumps(body).encode("utf-8") if body is not None else raw
        headers = {"Content-Type": content_type} if data is not None else {}
        req = Request(self.base + path, data=data, headers=headers)
        try:
            resp = urlopen(req, timeout=5)
        except HTTPError as err:
            resp = err
        with resp:
            return resp.status, json.load(resp)

    def test_open_password_friends_only_and_no_password_leak(self):
        secret_pw = "My$ecretHouseKey!99"
        # Create password lobby.
        st, created = self._req(
            "/api/lobbies",
            {"name": "Secret House", "player": "Host", "act": 1, "visibility": "password", "password": secret_pw},
        )
        self.assertEqual(st, 201)
        lid, htok = created["lobby"]["id"], created["token"]

        # Verify password & token never appear in browse, detail, or diagnostics.
        _, listed = self._req("/api/lobbies")
        _, detail = self._req(f"/api/lobbies/{lid}")
        _, diag = self._req(f"/api/lobbies/{lid}/diagnostics?token={htok}")
        for blob in (json.dumps(listed), json.dumps(detail), json.dumps(diag), json.dumps(created)):
            self.assertNotIn(secret_pw, blob)
            self.assertNotIn("password_hash", blob)
            self.assertNotIn("password_salt", blob)
        self.assertNotIn(htok, json.dumps(listed))
        self.assertNotIn(htok, json.dumps(detail))
        self.assertNotIn(htok, json.dumps(diag))

        # Wrong password rejected (403 wrong_password) and password error doesn't leak secret.
        st_bad, err_bad = self._req(
            f"/api/lobbies/{lid}/join", {"player": "Intruder", "password": "wrong_attempt_value"}
        )
        self.assertEqual(st_bad, 403)
        self.assertEqual(err_bad["code"], "wrong_password")
        self.assertNotIn("wrong_attempt_value", json.dumps(err_bad))

        # Friends-only admission + revocation + spoofed reconnect protection.
        st_f, f_host = self._req(
            "/api/lobbies",
            {
                "name": "Friends Only",
                "player": "FHost",
                "act": 2,
                "visibility": "friends_only",
                "steam_id": "steam_host",
                "allowed_friends": ["steam_friend_1", "steam_friend_2"],
            },
        )
        self.assertEqual(st_f, 201)
        flid, fhtok = f_host["lobby"]["id"], f_host["token"]

        # Non-friend cannot see or join.
        _, stranger_browse = self._req("/api/lobbies?steam_id=steam_stranger")
        self.assertFalse(any(row["id"] == flid for row in stranger_browse["lobbies"]))
        st_deny, deny_body = self._req(
            f"/api/lobbies/{flid}/join", {"player": "Stranger", "steam_id": "steam_stranger"}
        )
        self.assertEqual(st_deny, 403)
        self.assertEqual(deny_body["code"], "friends_only_denied")

        # Allowed friend joins.
        st_ok, f_guest = self._req(
            f"/api/lobbies/{flid}/join", {"player": "Friend1", "steam_id": "steam_friend_1"}
        )
        self.assertEqual(st_ok, 200)
        fgtok = f_guest["token"]

        # Host blocks steam_friend_1 -> MUST immediately revoke live actions AND reject spoofed reconnect!
        self._req(
            f"/api/lobbies/{flid}/friends",
            {"token": fhtok, "op": "block", "steam_id": "steam_friend_1"},
        )
        st_act, _ = self._req(
            f"/api/lobbies/{flid}/items",
            {"token": fgtok, "op": "pickup", "item_id": "item_a1_red_key"},
        )
        self.assertEqual(st_act, 403)
        st_rec, _ = self._req(
            f"/api/lobbies/{flid}/reconnect",
            {"token": fgtok, "steam_id": "steam_host"},  # spoof attempt
        )
        self.assertEqual(st_rec, 403)

    def test_incompatible_build_and_protocol_rejection(self):
        _, host = self._req(
            "/api/lobbies",
            {
                "name": "Compat",
                "player": "Host",
                "act": 1,
                "visibility": "open",
                "protocol_version": "2.0.0",
                "steam_build_id": "4340169",
            },
        )
        lid = host["lobby"]["id"]
        st_proto, body_proto = self._req(
            f"/api/lobbies/{lid}/join",
            {"player": "OldProto", "protocol_version": "1.0.0", "steam_build_id": "4340169"},
        )
        self.assertEqual(st_proto, 409)
        self.assertEqual(body_proto["code"], "protocol_mismatch")
        self.assertEqual(body_proto["details"]["host_protocol"], "2.0.0")
        self.assertEqual(body_proto["details"]["client_protocol"], "1.0.0")

        st_build, body_build = self._req(
            f"/api/lobbies/{lid}/join",
            {"player": "OldBuild", "protocol_version": "2.0.0", "steam_build_id": "999999"},
        )
        self.assertEqual(st_build, 409)
        self.assertEqual(body_build["code"], "build_mismatch")
        self.assertEqual(self._req(f"/api/lobbies/{lid}")[1]["lobby"]["players"], 1)

    def test_concurrent_capacity_race_and_duplicate_names(self):
        _, host = self._req(
            "/api/lobbies", {"name": "Cap4", "player": "Host", "act": 1, "visibility": "open", "capacity": 4}
        )
        lid = host["lobby"]["id"]
        with concurrent.futures.ThreadPoolExecutor(max_workers=12) as pool:
            statuses = list(
                pool.map(
                    lambda idx: self._req(f"/api/lobbies/{lid}/join", {"player": f"Joiner{idx}"})[0],
                    range(12),
                )
            )
        self.assertEqual(statuses.count(200), 3)
        self.assertEqual(statuses.count(409), 9)
        self.assertEqual(self._req(f"/api/lobbies/{lid}")[1]["lobby"]["players"], 4)

    def test_malformed_oversized_nonfinite_and_host_disconnect(self):
        # Bad JSON, non-object, wrong content-type, oversized, NaN/Inf, bool-as-int.
        self.assertEqual(self._req("/api/lobbies", raw=b"{broken")[0], 400)
        self.assertEqual(self._req("/api/lobbies", raw=b'{"x": NaN}')[0], 400)
        self.assertEqual(self._req("/api/lobbies", raw=b'{"x": Infinity}')[0], 400)
        self.assertEqual(self._req("/api/lobbies", raw=b"[]")[0], 400)
        self.assertEqual(self._req("/api/lobbies", raw=b"{}", content_type="text/plain")[0], 415)
        self.assertEqual(self._req("/api/lobbies", raw=b" " * 4097)[0], 400)
        self.assertEqual(
            self._req(
                "/api/lobbies", {"name": "Bad", "player": "H", "act": True, "visibility": "open"}
            )[0],
            400,
        )
        # Huge integer (10**400) on world/modifiers returns 400, never 500/connection reset.
        _, created = self._req(
            "/api/lobbies", {"name": "BigInt", "player": "H", "act": 1, "visibility": "open"}
        )
        lid, htok = created["lobby"]["id"], created["token"]
        st_huge, _ = self._req(
            f"/api/lobbies/{lid}/world",
            {"token": htok, "object_id": "valve_a2_pool", "op": "set_valve", "value": 10**400},
        )
        self.assertEqual(st_huge, 400)
        st_mod, _ = self._req(
            f"/api/lobbies/{lid}/modifiers",
            {"token": htok, "speed_multiplier": 10**400},
        )
        self.assertEqual(st_mod, 400)

        # List steam_id on reconnect returns 400 cleanly instead of TypeError.
        st_list_id, _ = self._req(
            f"/api/lobbies/{lid}/reconnect", {"token": htok, "steam_id": ["not-a-string"]}
        )
        self.assertEqual(st_list_id, 400)

        # Host disconnect destroys lobby cleanly; guest receives 404 lobby_not_found.
        guest = self._req(f"/api/lobbies/{lid}/join", {"player": "G"})[1]
        self.assertEqual(self._req(f"/api/lobbies/{lid}/leave", {"token": htok}), (200, {"lobby": None}))
        st_gone, gone = self._req(f"/api/lobbies/{lid}/sync", {"token": guest["token"], "since_rev": 0})
        self.assertEqual(st_gone, 404)
        self.assertEqual(gone["code"], "lobby_not_found")

        # Server remains healthy after all malformed inputs.
        self.assertEqual(self._req("/api/health"), (200, {"ok": True}))


class NetworkChaosAndJitterTests(unittest.TestCase):
    def test_simulated_100ms_rtt_jitter_drops_ooo_and_replays_converge(self):
        # Controllable virtual clock/sleep so test runs fast and deterministically!
        recorded_delays: list[float] = []
        injector = FaultInjector(
            rtt_ms=100.0,
            jitter_ms=25.0,
            drop_every_n=2,
            drop_routes=("/items", "/water", "/sync", "/cart"),
            drop_mode="http_503",
            seed=1337,
            sleep_fn=lambda d: recorded_delays.append(d),
        )
        server = create_server("127.0.0.1", 0, fault_injector=injector)
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(lambda: (server.shutdown(), thread.join(timeout=3), server.server_close()))
        addr = f"127.0.0.1:{server.server_port}"

        host = ClientController(addr, "Host", async_mode=False)
        guest1 = ClientController(addr, "Guest1", async_mode=False)
        guest2 = ClientController(addr, "Guest2", async_mode=False)

        host.create_lobby(name="Chaos", act=1, visibility="open", capacity=4)
        lid = host.current_id
        guest1.join_lobby(lid)
        guest2.join_lobby(lid)
        guest1.set_ready(True)
        guest2.set_ready(True)
        host.start_session()

        # Verify ~100ms RTT +/- 25ms jitter was injected deterministically.
        self.assertTrue(len(recorded_delays) > 0)
        for d in recorded_delays:
            self.assertGreaterEqual(d, 0.075)
            self.assertLessEqual(d, 0.125)

        # Retry helper to survive deterministic 1-in-5 dropped packets.
        def retry_until(fn, check, tries=8):
            for _ in range(tries):
                fn()
                if check():
                    return True
            return False

        # Save an early snapshot to test out-of-order delayed delivery later.
        early_snap = dict(host.snapshot)

        # Replayed pickup & water ops under packet drops.
        self.assertTrue(
            retry_until(
                lambda: guest1.item_op("pickup", "item_a1_red_key"),
                lambda: guest1.local_items.get("item_a1_red_key", {}).get("owner_player_id") == guest1.player_id,
            )
        )
        self.assertTrue(
            retry_until(
                lambda: guest2.water_op("enter", "water_a1_flooded_room"),
                lambda: (guest2.snapshot or {}).get("players", {}).get(guest2.player_id, {}).get("water_wobble") is True,
            )
        )
        # Replaying old snapshot to guest1 MUST be dropped as stale!
        self.assertFalse(guest1.apply_snapshot(early_snap, source="delayed_ooo"))
        self.assertGreaterEqual(guest1.stale_dropped_count, 1)

        # Re-sync all 3 clients (retrying past drops) and verify identical state_hash & items.
        for ctrl in (host, guest1, guest2):
            self.assertTrue(
                retry_until(
                    lambda c=ctrl: c.request_full_snapshot(reason="chaos_converge"),
                    lambda c=ctrl: c.sync_status == "synced" and c.state_rev >= guest2.state_rev,
                )
            )
        self.assertEqual(host.state_hash, guest1.state_hash)
        self.assertEqual(guest1.state_hash, guest2.state_hash)
        self.assertEqual(host.local_items["item_a1_red_key"]["owner_player_id"], guest1.player_id)
        self.assertTrue(host.snapshot["players"][guest2.player_id]["water_wobble"])
        self.assertFalse(host.snapshot["players"][guest1.player_id]["water_wobble"])
        self.assertGreater(injector.dropped_requests, 0)
        self.assertGreater(injector.delayed_requests, 0)


if __name__ == "__main__":
    unittest.main()
