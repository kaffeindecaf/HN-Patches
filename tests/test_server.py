"""Tests for the N-player lobby, access control, and sync HTTP server."""

import concurrent.futures
import json
from threading import Thread
import unittest
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from campaign_data import BOUNDARY_LIST, SUPERMARKET_REQUIRED_ITEMS
from server import FaultInjector, create_server


class LobbyServerTests(unittest.TestCase):
    def setUp(self):
        self.now = 0.0
        self.server = create_server("127.0.0.1", 0, clock=lambda: self.now)
        self.thread = Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.addCleanup(self.stop_server)
        self.base = f"http://127.0.0.1:{self.server.server_port}"

    def stop_server(self):
        self.server.shutdown()
        self.thread.join(timeout=3)
        self.server.server_close()

    def request(self, path, body=None, raw=None, content_type="application/json"):
        request_data = json.dumps(body).encode("utf-8") if body is not None else raw
        headers = {"Content-Type": content_type} if request_data is not None else {}
        req = Request(self.base + path, data=request_data, headers=headers)
        try:
            response = urlopen(req, timeout=5)
        except HTTPError as error:
            response = error
        with response:
            return response.status, json.load(response)

    def create(self, **overrides):
        body = {"name": "Basement run", "player": "Host", "act": 2, "visibility": "open"}
        status, response = self.request("/api/lobbies", body | overrides)
        self.assertEqual(status, 201, response)
        return f"/api/lobbies/{response['lobby']['id']}", response

    def assert_error(self, result, status, code=None):
        received_status, response = result
        self.assertEqual(received_status, status, response)
        self.assertIsInstance(response["error"], str)
        self.assertIn("code", response)
        if code is not None:
            self.assertEqual(response["code"], code, response)
        return response

    def test_create_join_start_late_join_and_close(self):
        self.assertEqual(self.request("/health"), (200, {"ok": True}))
        status, catalog = self.request("/api/catalog")
        self.assertEqual(status, 200)
        self.assertEqual(len(catalog["boundaries"]), 15)
        self.assertEqual(
            [b["boundary_id"] for b in catalog["boundaries"]],
            [b.boundary_id for b in BOUNDARY_LIST],
        )

        path, host = self.create()
        host_token = host["token"]
        self.assertTrue(host["is_host"])
        self.assertEqual(host["player_id"], "p-1")
        self.assertIn("snapshot", host)

        status, browser = self.request("/api/lobbies")
        self.assertEqual(status, 200)
        self.assertEqual(browser["lobbies"][0]["act"], 2)
        self.assertEqual(browser["lobbies"][0]["host"], "Host")
        self.assertNotIn("members", browser["lobbies"][0])
        self.assertNotIn(host_token, json.dumps(browser))

        self.assert_error(self.request(path + "/join", {"player": "HOST"}), 409, "duplicate_player_name")
        self.assert_error(self.request(path + "/start", {"token": host_token}), 409, "guests_not_ready")
        status, guest = self.request(path + "/join", {"player": "Guest"})
        self.assertEqual(status, 200)
        guest_token = guest["token"]
        self.assertFalse(guest["is_host"])
        self.assertEqual(guest["player_id"], "p-2")

        self.assert_error(self.request(path + "/start", {"token": guest_token}), 403, "host_only")
        self.assert_error(self.request(path + "/start", {"token": host_token}), 409, "guests_not_ready")
        self.assert_error(self.request(path + "/ready", {"token": guest_token, "ready": 1}), 400)
        self.assertEqual(self.request(path + "/ready", {"token": guest_token, "ready": True})[0], 200)

        status, started = self.request(path + "/start", {"token": host_token})
        self.assertEqual(status, 200)
        self.assertTrue(started["lobby"]["started"])
        self.assert_error(
            self.request(path + "/checkpoint", {"token": guest_token, "checkpoint": "act2-basement"}),
            403,
            "host_only",
        )
        self.assertEqual(
            self.request(path + "/checkpoint", {"token": host_token, "checkpoint": "act2-basement"})[0],
            200,
        )
        status, late_guest = self.request(path + "/join", {"player": "Late guest"})
        self.assertEqual(status, 200)
        self.assertEqual(late_guest["lobby"]["checkpoint"], "act2-basement")
        self.assertTrue(late_guest["lobby"]["started"])
        self.assertEqual(late_guest["lobby"]["players"], 3)
        self.assertEqual(self.request(path + "/leave", {"token": guest_token})[1]["lobby"]["players"], 2)
        self.assert_error(self.request(path + "/leave", {"token": guest_token}), 403, "invalid_membership")
        self.assertEqual(self.request(path + "/leave", {"token": host_token}), (200, {"lobby": None}))
        self.assert_error(self.request(path), 404, "lobby_not_found")
        self.assertEqual(self.request("/api/lobbies"), (200, {"lobbies": []}))

    def test_password_rate_limit_and_friends_only_admission(self):
        # Password mode: never leaked, constant-time check, rate-limited on brute force.
        path, host = self.create(visibility="password", password="house key")
        host_token = host["token"]
        self.assertEqual(host["lobby"]["visibility"], "password")
        unauth_get = self.request(path)
        self.assertNotIn("house key", json.dumps(unauth_get))
        self.assertNotIn("snapshot", unauth_get[1])
        self.assertNotIn("house key", json.dumps(self.request("/api/lobbies")))

        self.assert_error(self.request(path + "/join", {"player": "Guest"}), 400, "password_required")
        for _ in range(5):
            self.assert_error(
                self.request(path + "/join", {"player": "Guest", "password": "wrong"}),
                403,
                "wrong_password",
            )
        # 6th attempt inside 30s window is rate-limited.
        self.assert_error(
            self.request(path + "/join", {"player": "Guest", "password": "house key"}),
            429,
            "rate_limited",
        )
        # Advancing clock past rate-limit window allows legitimate join.
        self.now = 35.0
        self.assertEqual(
            self.request(path + "/join", {"player": "Guest", "password": "house key"})[0],
            200,
        )
        self.assertEqual(self.request(path + "/leave", {"token": host_token}), (200, {"lobby": None}))

        # Friends-only mode: hidden publicly, enforced server-side on join AND reconnect.
        fpath, fhost = self.create(
            name="Private Steam",
            act=1,
            visibility="friends_only",
            steam_id="steam_host_1",
            allowed_friends=["steam_friend_2", "steam_friend_3"],
        )
        fhost_token = fhost["token"]
        self.assertEqual(fhost["lobby"]["visibility"], "friends_only")
        # Hidden from public browse without matching steam_id.
        self.assertEqual(self.request("/api/lobbies")[1]["lobbies"], [])
        self.assertEqual(self.request("/api/lobbies?steam_id=steam_stranger")[1]["lobbies"], [])
        # Visible to immediate allowed friend.
        visible = self.request("/api/lobbies?steam_id=steam_friend_2")[1]["lobbies"]
        self.assertEqual(len(visible), 1)
        self.assertEqual(visible[0]["id"], fhost["lobby"]["id"])

        # Non-friend and friend-of-guest denied directly by lobby_id.
        self.assert_error(
            self.request(fpath + "/join", {"player": "Stranger", "steam_id": "steam_stranger"}),
            403,
            "friends_only_denied",
        )
        self.assert_error(
            self.request(fpath + "/join", {"player": "NoSteam"}),
            403,
            "friends_only_denied",
        )
        # Allowed friend joins cleanly.
        status, friend = self.request(
            fpath + "/join", {"player": "Friend", "steam_id": "steam_friend_2"}
        )
        self.assertEqual(status, 200)
        friend_token = friend["token"]
        # Guest cannot edit friends allowlist.
        self.assert_error(
            self.request(fpath + "/friends", {"token": friend_token, "op": "add", "steam_id": "steam_stranger"}),
            403,
            "host_only",
        )
        # Host revokes/blocks friend -> reconnect is immediately rejected and player cleaned up!
        status, updated = self.request(
            fpath + "/friends",
            {"token": fhost_token, "op": "block", "steam_id": "steam_friend_2"},
        )
        self.assertEqual(status, 200)
        self.assertIn("steam_friend_2", updated["blocked_friends"])
        self.assert_error(
            self.request(fpath + "/reconnect", {"token": friend_token}),
            403,
            "friends_only_denied",
        )
        self.assertEqual(self.request(fpath)[1]["lobby"]["players"], 1)

    def test_build_protocol_compatibility_and_browser_filters(self):
        path, host = self.create(
            name="EU Modded Run",
            act=3,
            region="eu-west",
            protocol_version="2.0.0",
            steam_build_id="4340169",
            modifiers={"speed_preset": "faster", "second_neighbor_enabled": True},
        )
        # Browser exposes host modifiers preview before joining.
        status, browsed = self.request("/api/lobbies?region=eu-west&act=3&q=Modded")
        self.assertEqual(status, 200)
        self.assertEqual(len(browsed["lobbies"]), 1)
        self.assertEqual(browsed["lobbies"][0]["modifiers"]["speed_preset"], "faster")
        self.assertTrue(browsed["lobbies"][0]["modifiers"]["second_neighbor_enabled"])

        # Incompatible build filtered out when compatible_only=1 and rejected on join.
        self.assertEqual(
            len(self.request("/api/lobbies?build=9999999&compatible_only=1")[1]["lobbies"]),
            0,
        )
        err = self.assert_error(
            self.request(path + "/join", {"player": "Guest", "steam_build_id": "9999999"}),
            409,
            "build_mismatch",
        )
        self.assertEqual(err["details"]["host_build"], "4340169")
        self.assertEqual(err["details"]["client_build"], "9999999")

        err2 = self.assert_error(
            self.request(path + "/join", {"player": "Guest", "protocol_version": "9.0.0"}),
            409,
            "protocol_mismatch",
        )
        self.assertEqual(err2["details"]["host_protocol"], "2.0.0")
        self.assertEqual(err2["details"]["client_protocol"], "9.0.0")

    def test_concurrent_access_respects_max_players(self):
        path, _ = self.create()
        with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
            statuses = list(
                pool.map(
                    lambda index: self.request(path + "/join", {"player": f"Guest {index}"})[0],
                    range(8),
                )
            )
        self.assertEqual(statuses.count(200), 3)
        self.assertEqual(statuses.count(409), 5)
        self.assertEqual(self.request(path)[1]["lobby"]["players"], 4)

    def test_configurable_n_player_capacity_above_four(self):
        path, _ = self.create(name="Six Player Run", capacity=6)
        for idx in range(5):
            status, _ = self.request(path + "/join", {"player": f"Player{idx + 2}"})
            self.assertEqual(status, 200)
        self.assert_error(self.request(path + "/join", {"player": "Player7"}), 409, "lobby_full")
        self.assertEqual(self.request(path)[1]["lobby"]["players"], 6)

    def test_reconnect_preserves_session_and_expires_idle_members_releasing_red_key(self):
        path, host = self.create(act=1)
        host_token = host["token"]
        _, guest = self.request(path + "/join", {"player": "Guest"})
        guest_token = guest["token"]
        self.assertEqual(self.request(path + "/ready", {"token": guest_token, "ready": True})[0], 200)
        self.assertEqual(self.request(path + "/start", {"token": host_token})[0], 200)
        self.assertEqual(
            self.request(path + "/checkpoint", {"token": host_token, "checkpoint": "act1-house"})[0],
            200,
        )
        # Guest grabs Act 1 Red Key before going idle.
        status, pickup = self.request(
            path + "/items",
            {"token": guest_token, "op": "pickup", "item_id": "item_a1_red_key"},
        )
        self.assertEqual(status, 200)
        self.assertEqual(pickup["item"]["state"], "carried")

        self.now = 100.0
        self.assert_error(self.request(path + "/join", {"player": "Guest"}), 409)
        status, resumed_host = self.request(path + "/reconnect", {"token": host_token})
        self.assertEqual(status, 200)
        self.assertEqual(resumed_host["token"], host_token)
        self.assertTrue(resumed_host["lobby"]["members"][0]["host"])
        status, resumed_guest = self.request(path + "/reconnect", {"token": guest_token})
        self.assertEqual(status, 200)
        self.assertEqual(resumed_guest["token"], guest_token)
        self.assertTrue(resumed_guest["lobby"]["members"][1]["ready"])
        self.assertEqual(resumed_guest["lobby"]["checkpoint"], "act1-house")
        self.assertTrue(resumed_guest["lobby"]["started"])

        self.now = 155.0
        self.assertEqual(self.request(path + "/reconnect", {"token": host_token})[0], 200)
        self.now = 219.0
        self.assertEqual(self.request(path)[1]["lobby"]["players"], 2)
        self.now = 220.0
        # Guest lease expires -> Red Key MUST be safely returned to world!
        self.assert_error(self.request(path + "/reconnect", {"token": guest_token}), 403)
        self.assertEqual(self.request(path)[1]["lobby"]["players"], 1)
        _, snap_res = self.request(path + "/snapshot", {"token": host_token})
        key = snap_res["snapshot"]["items"]["item_a1_red_key"]
        self.assertEqual(key["state"], "world")
        self.assertIsNone(key["owner_player_id"])
        self.assertTrue(key["visible_in_world"])

        status, replacement = self.request(path + "/join", {"player": "Guest"})
        self.assertEqual(status, 200)
        self.assertNotEqual(replacement["token"], guest_token)

        # Host last authenticated at t=220.0 (via /snapshot), so lobby expires at t=340.0.
        self.now = 339.0
        self.assertEqual(self.request(path)[1]["lobby"]["players"], 2)
        self.now = 340.0
        self.assert_error(self.request(path + "/reconnect", {"token": replacement["token"]}), 404)
        self.assertEqual(self.request("/api/lobbies"), (200, {"lobbies": []}))

    def test_act1_red_key_simultaneous_grab_use_and_hash_mismatch_resync(self):
        path, host = self.create(act=1)
        _, g1 = self.request(path + "/join", {"player": "G1"})
        _, g2 = self.request(path + "/join", {"player": "G2"})
        tokens = [host["token"], g1["token"], g2["token"]]

        # Concurrent pickup race across 3 players -> exactly 1 winner, 2 conflicts with snapshots.
        with concurrent.futures.ThreadPoolExecutor(max_workers=3) as pool:
            results = list(
                pool.map(
                    lambda tok: self.request(
                        path + "/items", {"token": tok, "op": "pickup", "item_id": "item_a1_red_key"}
                    ),
                    tokens,
                )
            )
        winners = [(tok, res) for tok, (st, res) in zip(tokens, results) if st == 200]
        losers = [(st, res) for st, res in results if st != 200]
        self.assertEqual(len(winners), 1)
        self.assertEqual(len(losers), 2)
        for st, err in losers:
            self.assertEqual(st, 409)
            self.assertEqual(err["code"], "conflict_item_taken")
            self.assertIn("snapshot", err)

        # Winner unlocks basement door -> key consumed, door unlocked, late joiner agrees.
        winner_token = winners[0][0]
        status, used = self.request(
            path + "/items",
            {
                "token": winner_token,
                "op": "use",
                "item_id": "item_a1_red_key",
                "target_id": "door_a1_basement",
            },
        )
        self.assertEqual(status, 200)
        self.assertEqual(used["item"]["state"], "consumed")
        self.assertFalse(used["item"]["visible"])
        self.assertFalse(used["snapshot"]["world_objects"]["door_a1_basement"]["locked"])

        # Stale client claiming wrong state_hash gets immediate full snapshot resync.
        status, sync_res = self.request(
            path + "/sync",
            {
                "token": g2["token"],
                "since_rev": used["state_rev"],
                "state_hash": "0000000000000000",
            },
        )
        self.assertEqual(status, 200)
        self.assertEqual(sync_res["mode"], "full")
        self.assertEqual(sync_res["reason"], "state_hash_mismatch")
        self.assertEqual(sync_res["snapshot"]["items"]["item_a1_red_key"]["state"], "consumed")

    def test_cutscene_barrier_nplayer_late_join_disconnect_and_timeout(self):
        path, host = self.create(act=1, transition_timeout_s=10.0)
        _, g1 = self.request(path + "/join", {"player": "G1"})
        _, g2 = self.request(path + "/join", {"player": "G2"})

        # Trigger A1-BASE; duplicate trigger commits once.
        st1, trig = self.request(
            path + "/cutscene", {"token": g1["token"], "op": "trigger", "boundary_id": "A1-BASE"}
        )
        self.assertEqual(st1, 200)
        self.assertEqual(trig["outcome"], "started")
        tr_id = trig["transition"]["transition_id"]
        epoch = trig["transition"]["epoch"]

        st2, dup = self.request(
            path + "/cutscene", {"token": host["token"], "op": "trigger", "boundary_id": "A1-BASE"}
        )
        self.assertEqual(st2, 200)
        self.assertEqual(dup["outcome"], "already_active")

        # Stale transition_id / wrong epoch / wrong act rejected!
        self.assert_error(
            self.request(
                path + "/cutscene",
                {"token": host["token"], "op": "ack", "transition_id": "tr-wrong", "epoch": epoch},
            ),
            409,
            "stale_transition_id",
        )
        self.assert_error(
            self.request(
                path + "/cutscene",
                {"token": host["token"], "op": "ack", "transition_id": tr_id, "epoch": epoch + 99},
            ),
            409,
            "invalid_epoch",
        )
        self.assert_error(
            self.request(
                path + "/cutscene",
                {"token": host["token"], "op": "ack", "transition_id": tr_id, "epoch": epoch, "act": 2},
            ),
            409,
            "wrong_world_act",
        )

        # Late joiner arrives mid-cutscene -> safely queued!
        st_late, late = self.request(path + "/join", {"player": "Late4"})
        self.assertEqual(st_late, 200)
        self.assertTrue(late["queued"])
        self.assertEqual(late["snapshot"]["players"][late["player_id"]]["camera_mode"], "menu_queued")

        # Host & G1 ACK; single/two ACKs do NOT end cutscene while G2 is still active.
        self.assertEqual(
            self.request(
                path + "/cutscene",
                {"token": host["token"], "op": "ack", "transition_id": tr_id, "epoch": epoch},
            )[1]["outcome"],
            "recorded",
        )
        self.assertEqual(
            self.request(
                path + "/cutscene",
                {"token": g1["token"], "op": "ack", "transition_id": tr_id, "epoch": epoch},
            )[1]["outcome"],
            "recorded",
        )
        # G2 disconnects mid-cutscene -> barrier auto-completes and releases Late4 too!
        self.assertEqual(self.request(path + "/leave", {"token": g2["token"]})[0], 200)
        _, snap_after = self.request(path + "/snapshot", {"token": late["token"]})
        snap = snap_after["snapshot"]
        self.assertIsNone(snap["cutscene"]["active"])
        self.assertIn("A1-BASE", snap["completed_boundaries"])
        for pid in (host["player_id"], g1["player_id"], late["player_id"]):
            p = snap["players"][pid]
            self.assertFalse(p["input_locked"])
            self.assertIsNone(p["queued_for_transition"])
            self.assertEqual(p["camera_mode"], "gameplay")
            self.assertEqual(p["audio_state"], "normal")

        # Now trigger A1-EXIT and let a lagging guest hit timeout fallback.
        _, exit_trig = self.request(
            path + "/cutscene", {"token": host["token"], "op": "trigger", "boundary_id": "A1-EXIT"}
        )
        exit_id = exit_trig["transition"]["transition_id"]
        exit_epoch = exit_trig["transition"]["epoch"]
        self.request(
            path + "/cutscene",
            {"token": host["token"], "op": "ack", "transition_id": exit_id, "epoch": exit_epoch},
        )
        self.now += 15.0
        _, timed = self.request(path + "/snapshot", {"token": host["token"]})
        self.assertIsNone(timed["snapshot"]["cutscene"]["active"])
        self.assertEqual(timed["snapshot"]["cutscene"]["last_completed"]["status"], "timed_out_fallback")
        self.assertIn("timeout_waiting_for:", timed["snapshot"]["cutscene"]["last_completed"]["fallback_reason"])
        self.assertEqual(timed["snapshot"]["act"], 2)

    def test_reconnected_guest_retry_identifies_its_original_cutscene(self):
        path, host = self.create(act=1)
        _, guest = self.request(path + "/join", {"player": "Guest"})
        host_auth = {"token": host["token"]}
        guest_auth = {"token": guest["token"]}
        self.assertEqual(self.request(path + "/ready", guest_auth | {"ready": True})[0], 200)
        self.assertEqual(self.request(path + "/start", host_auth)[0], 200)

        status, intro = self.request(
            path + "/cutscene", host_auth | {"op": "trigger", "boundary_id": "A1-INTRO"}
        )
        self.assertEqual(status, 200, intro)
        transition = intro["transition"]
        for auth in (host_auth, guest_auth):
            status, response = self.request(
                path + "/cutscene",
                auth | {"op": "ack", "transition_id": transition["transition_id"], "epoch": transition["epoch"]},
            )
            self.assertEqual(status, 200, response)

        status, door = self.request(
            path + "/cutscene", host_auth | {"op": "trigger", "boundary_id": "A1-DOOR"}
        )
        self.assertEqual(status, 200, door)
        self.assertEqual(door["outcome"], "completed")
        status, resumed = self.request(path + "/reconnect", guest_auth)
        self.assertEqual(status, 200, resumed)
        self.assertEqual(resumed["snapshot"]["cutscene"]["last_completed"]["boundary_id"], "A1-DOOR")

        status, duplicate = self.request(
            path + "/cutscene", guest_auth | {"op": "trigger", "boundary_id": "A1-INTRO"}
        )
        self.assertEqual(status, 200, duplicate)
        self.assertEqual(duplicate["outcome"], "already_completed")
        self.assertEqual(duplicate["transition"]["boundary_id"], "A1-INTRO")
        self.assertEqual(duplicate["transition"]["transition_id"], transition["transition_id"])
        self.assertEqual(duplicate["transition"]["status"], "completed")
        self.assertEqual(duplicate["snapshot"]["state_rev"], resumed["snapshot"]["state_rev"])

    def test_supermarket_cart_water_isolation_modifiers_and_finale(self):
        path, host = self.create(
            act=3,
            modifiers={"speed_preset": "slower", "second_neighbor_enabled": True},
        )
        _, g1 = self.request(path + "/join", {"player": "G1"})
        _, g2 = self.request(path + "/join", {"player": "G2"})

        # Guest cannot mutate Neighbor modifiers.
        self.assert_error(
            self.request(path + "/modifiers", {"token": g1["token"], "speed_multiplier": 1.5}),
            403,
            "host_only",
        )
        # Host out-of-bounds modifier rejected.
        self.assert_error(
            self.request(path + "/modifiers", {"token": host["token"], "speed_multiplier": 9.0}),
            400,
            "invalid_modifier_bounds",
        )

        # In A3-INTRO (story-only), Second Neighbor is auto-suspended.
        snap = self.request(path + "/snapshot", {"token": host["token"]})[1]["snapshot"]
        self.assertTrue(snap["neighbors"]["second_neighbor_suspended"])
        self.assertFalse(snap["neighbors"]["actors"]["second_neighbor"]["active"])

        # Complete A3-INTRO -> enters A3-HOUSE (free-roam) -> Second Neighbor restores!
        trig = self.request(
            path + "/cutscene", {"token": host["token"], "op": "trigger", "boundary_id": "A3-INTRO"}
        )[1]["transition"]
        for tok in (host["token"], g1["token"], g2["token"]):
            self.request(
                path + "/cutscene",
                {"token": tok, "op": "ack", "transition_id": trig["transition_id"], "epoch": trig["epoch"]},
            )
        snap_house = self.request(path + "/snapshot", {"token": host["token"]})[1]["snapshot"]
        self.assertFalse(snap_house["neighbors"]["second_neighbor_suspended"])
        self.assertTrue(snap_house["neighbors"]["actors"]["second_neighbor"]["active"])

        # Water wobble strictly scoped to entering player only!
        self.request(path + "/water", {"token": g1["token"], "op": "enter", "water_zone": "pool_a3_shark"})
        snap_w = self.request(path + "/snapshot", {"token": host["token"]})[1]["snapshot"]
        self.assertTrue(snap_w["players"][g1["player_id"]]["water_wobble"])
        self.assertFalse(snap_w["players"][host["player_id"]]["water_wobble"])
        self.assertFalse(snap_w["players"][g2["player_id"]]["water_wobble"])

        # Fear Supermarket cart: wrong set rejected, reset restores items, right set grants crouch_concealment!
        self.request(path + "/cart", {"token": host["token"], "op": "add", "item_id": "cart_milk"})
        self.request(path + "/cart", {"token": g1["token"], "op": "add", "item_id": "cart_shoe"})
        bad_co = self.request(path + "/cart", {"token": g2["token"], "op": "checkout"})[1]
        self.assertFalse(bad_co["checkout_result"]["passed"])
        self.assertIn("cart_shoe", bad_co["checkout_result"]["wrong_items"])
        self.assertEqual(len(bad_co["checkout_result"]["missing_items"]), 4)

        self.request(path + "/cart", {"token": host["token"], "op": "reset", "reason": "shopper_capture"})
        for idx, item_id in enumerate(sorted(SUPERMARKET_REQUIRED_ITEMS)):
            tok = [host["token"], g1["token"], g2["token"]][idx % 3]
            self.assertEqual(
                self.request(path + "/cart", {"token": tok, "op": "add", "item_id": item_id})[0],
                200,
            )
        good_co = self.request(path + "/cart", {"token": g1["token"], "op": "checkout"})[1]
        self.assertTrue(good_co["checkout_result"]["passed"])
        self.assertIn("crouch_concealment", good_co["snapshot"]["team_abilities"])

        # Finale-1 (3 devices) + Finale-2 (4 defense phases + commit-once completion).
        for dev in ("device_finale_umbrella_launcher", "device_finale_switch_left", "device_finale_switch_right"):
            self.assertEqual(
                self.request(path + "/finale", {"token": host["token"], "op": "activate_device", "device_id": dev})[0],
                200,
            )
        self.assertEqual(
            self.request(path + "/finale", {"token": g1["token"], "op": "enter_upper_house"})[0],
            200,
        )
        for ph in (1, 2, 3, 4):
            self.assertEqual(
                self.request(path + "/finale", {"token": g2["token"], "op": "advance_defense", "phase": ph})[0],
                200,
            )
        fin1 = self.request(path + "/finale", {"token": host["token"], "op": "complete"})[1]
        fin2 = self.request(path + "/finale", {"token": g1["token"], "op": "complete"})[1]
        self.assertTrue(fin1["finale"]["finale_2_credits_committed"])
        self.assertEqual(fin2["outcome"], "already_committed")

        # Diagnostics trace returns structured events and leaks no tokens.
        st_diag, diag = self.request(path + "/diagnostics", {"token": host["token"], "limit": 50})
        self.assertEqual(st_diag, 200)
        self.assertGreater(len(diag["events"]), 5)
        self.assertNotIn(host["token"], json.dumps(diag))

    def test_invalid_requests_and_non_finite_json_preserve_service(self):
        path = "/api/lobbies"
        self.assert_error(self.request(path, raw=b"{oops"), 400, "invalid_json")
        self.assert_error(self.request(path, raw=b'{"name":"A","player":"B","act":1,"visibility":"open","transition_timeout_s":NaN}'), 400, "invalid_json")
        self.assert_error(self.request(path, raw=b"{}" * 2049), 400, "invalid_request_size")
        self.assert_error(self.request(path, body=[]), 400, "invalid_json")
        self.assert_error(self.request(path, raw=b"{}", content_type="text/plain"), 415, "unsupported_media_type")
        self.assert_error(
            self.request(path, {"name": "Test", "player": "Host", "visibility": "open", "act": True}),
            400,
        )
        self.assertEqual(self.request("/api/health"), (200, {"ok": True}))

    def test_optional_fault_injector_hook(self):
        sleeps = []
        injector = FaultInjector(
            rtt_ms=100.0,
            jitter_ms=10.0,
            drop_sequence=[False, True, False],
            sleep_fn=lambda s: sleeps.append(s),
        )
        fault_server = create_server("127.0.0.1", 0, fault_injector=injector)
        t = Thread(target=fault_server.serve_forever, daemon=True)
        t.start()
        self.addCleanup(lambda: (fault_server.shutdown(), t.join(timeout=3), fault_server.server_close()))
        url = f"http://127.0.0.1:{fault_server.server_port}/api/health"

        def hit():
            try:
                with urlopen(url, timeout=5) as resp:
                    return resp.status, json.load(resp)
            except HTTPError as err:
                with err:
                    return err.code, json.load(err)

        self.assertEqual(hit(), (200, {"ok": True}))
        status, dropped = hit()
        self.assertEqual(status, 503)
        self.assertEqual(dropped["code"], "simulated_drop")
        self.assertEqual(hit(), (200, {"ok": True}))
        self.assertEqual(len(sleeps), 3)
        self.assertEqual(injector.dropped_requests, 1)

    def test_verifier_adversarial_regressions(self):
        # 1. Friends Only: live eviction on block/remove + no steam_id spoof or list crash on reconnect.
        fpath, fhost = self.create(
            name="Friends Sec",
            act=1,
            visibility="friends_only",
            steam_id="steam_host",
            allowed_friends=["steam_f1", "steam_f2"],
        )
        fhost_tok = fhost["token"]
        _, f1 = self.request(fpath + "/join", {"player": "Friend1", "steam_id": "steam_f1"})
        f1_tok = f1["token"]
        # Invalid non-string steam_id on reconnect -> 400 (no TypeError).
        self.assert_error(
            self.request(fpath + "/reconnect", {"token": f1_tok, "steam_id": ["steam_host"]}),
            400,
            "bad_request",
        )
        # Mismatched steam_id spoof -> 403.
        self.assert_error(
            self.request(fpath + "/reconnect", {"token": f1_tok, "steam_id": "steam_f2"}),
            403,
            "friends_only_denied",
        )
        # Friend1 picks up Red Key; Host blocks Friend1 -> immediately evicted & Red Key released!
        self.assertEqual(
            self.request(fpath + "/items", {"token": f1_tok, "op": "pickup", "item_id": "item_a1_red_key"})[0],
            200,
        )
        st_blk, blk = self.request(
            fpath + "/friends", {"token": fhost_tok, "op": "block", "steam_id": "steam_f1"}
        )
        self.assertEqual(st_blk, 200)
        self.assertEqual(blk["evicted_players"], [f1["player_id"]])
        # Blocked guest cannot mutate items or spoof host steam_id on reconnect!
        self.assert_error(
            self.request(fpath + "/items", {"token": f1_tok, "op": "pickup", "item_id": "item_a1_red_key"}),
            403,
            "friends_only_denied",
        )
        self.assert_error(
            self.request(fpath + "/reconnect", {"token": f1_tok, "steam_id": "steam_host"}),
            403,
            "friends_only_denied",
        )
        snap = self.request(fpath + "/snapshot", {"token": fhost_tok})[1]["snapshot"]
        self.assertEqual(snap["items"]["item_a1_red_key"]["state"], "world")

        # 2. Cross-op request_id cache isolation (same request_id on items then world).
        path, host = self.create(act=1)
        htok = host["token"]
        _, guest = self.request(path + "/join", {"player": "Guest"})
        gtok = guest["token"]
        r_item = self.request(
            path + "/items",
            {"token": htok, "op": "pickup", "item_id": "item_a1_car_key", "request_id": "shared-req-1"},
        )[1]
        self.assertIn("item", r_item)
        r_world = self.request(
            path + "/world",
            {"token": htok, "object_id": "switch_a1_basement_gate", "op": "toggle_switch", "request_id": "shared-req-1"},
        )[1]
        self.assertIn("object", r_world)
        self.assertEqual(r_world["object"]["object_id"], "switch_a1_basement_gate")

        # 3. Caught player stays locked when cutscene completes or retry_checkpoint runs.
        self.request(path + "/recovery", {"token": gtok, "op": "request", "request_id": 1})
        trig = self.request(
            path + "/cutscene", {"token": htok, "op": "trigger", "boundary_id": "A1-INTRO"}
        )[1]["transition"]
        self.request(
            path + "/cutscene",
            {"token": htok, "op": "ack", "transition_id": trig["transition_id"], "epoch": trig["epoch"]},
        )
        # Skip after ack must be duplicate and NOT overwrite acked or bump rev.
        rev_before_skip = self.request(path + "/snapshot", {"token": htok})[1]["snapshot"]["state_rev"]
        dup_skip = self.request(
            path + "/cutscene",
            {"token": htok, "op": "skip", "transition_id": trig["transition_id"], "epoch": trig["epoch"]},
        )[1]
        self.assertTrue(dup_skip.get("duplicate"))
        self.assertEqual(dup_skip["transition"]["participants"][host["player_id"]], "acked")
        self.assertEqual(dup_skip["state_rev"], rev_before_skip)

        # Queued late-joiner cannot reset Supermarket cart mid-cutscene!
        _, late = self.request(path + "/join", {"player": "LateQueued"})
        self.assertTrue(late["queued"])
        self.assert_error(
            self.request(path + "/cart", {"token": late["token"], "op": "reset"}),
            409,
            "player_queued_for_transition",
        )

        # Complete cutscene -> Host unlocked, Late unlocked, but still-caught Guest retains catch lock!
        self.request(
            path + "/cutscene",
            {"token": gtok, "op": "ack", "transition_id": trig["transition_id"], "epoch": trig["epoch"]},
        )
        after = self.request(path + "/snapshot", {"token": htok})[1]["snapshot"]
        self.assertFalse(after["players"][host["player_id"]]["input_locked"])
        self.assertFalse(after["players"][late["player_id"]]["input_locked"])
        self.assertTrue(after["players"][guest["player_id"]]["caught"])
        self.assertTrue(after["players"][guest["player_id"]]["input_locked"])
        self.assertEqual(after["players"][guest["player_id"]]["camera_mode"], "catch")

        # 4. Huge integers (10**400) return clean 400 instead of OverflowError.
        huge = 10**400
        self.assert_error(
            self.request("/api/lobbies", {"name": "Big", "player": "H", "act": 1, "visibility": "open", "transition_timeout_s": huge}),
            400,
            "bad_request",
        )
        self.assert_error(
            self.request(path + "/modifiers", {"token": htok, "speed_multiplier": huge}),
            400,
            "invalid_modifier_bounds",
        )
        self.assert_error(
            self.request(path + "/world", {"token": htok, "object_id": "valve_a2_boiler", "op": "set_valve", "value": huge}),
            400,
            "bad_request",
        )

        # 5. Password rate-limiting blocks rotating player names AND concurrent burst TOCTOU.
        ppath, _ = self.create(name="RateTest", visibility="password", password="correct-secret")
        with concurrent.futures.ThreadPoolExecutor(max_workers=10) as pool:
            statuses = list(
                pool.map(
                    lambda idx: self.request(
                        ppath + "/join", {"player": f"Attacker{idx}", "password": "nope"}
                    )[0],
                    range(10),
                )
            )
        self.assertEqual(statuses.count(403), 5)
        self.assertEqual(statuses.count(429), 5)


if __name__ == "__main__":
    unittest.main()
