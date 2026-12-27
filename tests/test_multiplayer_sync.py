"""Adversarial N-player synchronization tests for items, visibility, water, cart, and modifiers.

Maps to CAMPAIGN-QA.md (A1-DOOR, A2-ROUTES, A3-HOUSE, F-MARKET, F-SCHOOL, F-DARK)
and GOALS.md (Campaign synchronization, Player recovery, Neighbor modifiers).
"""

from __future__ import annotations

import concurrent.futures
from copy import deepcopy
import threading
import unittest

from app import ClientController
from server import ApiError, LobbyStore, create_server
from sync_engine import SyncEngine, SyncError


class ItemAndRedKeySyncTests(unittest.TestCase):
    def _make_engine(self, n_players: int = 3, act: int = 1) -> tuple[SyncEngine, list[str]]:
        eng = SyncEngine(session_id=f"sess-item-{n_players}", lobby_id="lob-item", act=act)
        ids = []
        for idx in range(n_players):
            pid = f"p{idx + 1}"
            eng.add_player(pid, f"Player{idx + 1}", is_host=(idx == 0))
            ids.append(pid)
        return eng, ids

    def test_simultaneous_red_key_grab_2p_3p_4p_single_winner(self):
        for n_players in (2, 3, 4):
            with self.subTest(players=n_players):
                store = LobbyStore()
                host = store.create({"name": f"Grab{n_players}", "player": "P1", "act": 1, "visibility": "open"})
                lid = host["lobby"]["id"]
                tokens = [host["token"]]
                for idx in range(1, n_players):
                    guest = store.join(lid, {"player": f"P{idx + 1}"})
                    tokens.append(guest["token"])

                barrier = threading.Barrier(n_players)

                def attempt(tok: str):
                    barrier.wait(timeout=3)
                    try:
                        return "win", store.update(
                            lid, "items", {"token": tok, "op": "pickup", "item_id": "item_a1_red_key"}
                        )
                    except ApiError as err:
                        return "conflict", err

                with concurrent.futures.ThreadPoolExecutor(max_workers=n_players) as pool:
                    results = list(pool.map(attempt, tokens))

                wins = [r for kind, r in results if kind == "win"]
                conflicts = [r for kind, r in results if kind == "conflict"]
                self.assertEqual(len(wins), 1)
                self.assertEqual(len(conflicts), n_players - 1)
                winner_id = wins[0]["item"]["owner_player_id"]
                self.assertEqual(wins[0]["item"]["state"], "carried")
                self.assertEqual(wins[0]["item"]["owner_gen"], 1)
                self.assertFalse(wins[0]["item"]["visible_in_world"])
                self.assertEqual(wins[0]["item"]["render_mode"], "attached_to_owner")
                for err in conflicts:
                    self.assertEqual(err.status, 409)
                    self.assertEqual(err.code, "conflict_item_taken")
                    self.assertIsNotNone(err.snapshot)
                    self.assertEqual(
                        err.snapshot["items"]["item_a1_red_key"]["owner_player_id"], winner_id
                    )

    def test_drop_repickup_owner_gen_and_stale_owner_rejection(self):
        eng, (p1, p2, p3) = self._make_engine(3, act=1)
        r1 = eng.item_op(p1, "pickup", "item_a1_red_key")
        self.assertEqual(r1["item"]["owner_player_id"], p1)
        self.assertEqual(r1["item"]["revision"], 1)

        # P2 cannot drop or use P1's key.
        for bad_op in ("drop", "use"):
            with self.assertRaises(SyncError) as ctx:
                eng.item_op(p2, bad_op, "item_a1_red_key", target_id="door_a1_basement")
            self.assertEqual(ctx.exception.code, "not_item_owner")

        # Stale expected_rev fails with snapshot.
        with self.assertRaises(SyncError) as ctx:
            eng.item_op(p1, "drop", "item_a1_red_key", expected_rev=0)
        self.assertEqual(ctx.exception.code, "stale_item_revision")
        self.assertTrue(ctx.exception.include_snapshot)

        # Drop to unsafe location falls back to a valid safe world location (never 'void').
        dropped = eng.item_op(p1, "drop", "item_a1_red_key", location="void")
        self.assertEqual(dropped["item"]["state"], "world")
        self.assertTrue(dropped["item"]["visible_in_world"])
        self.assertIn(
            dropped["item"]["location"],
            (eng.players[p1].location, dropped["item"]["fallback_spawn"]),
        )

        # Re-pickup by P3 updates owner_player_id and increments revision; P1 can no longer drop.
        r2 = eng.item_op(p3, "pickup", "item_a1_red_key")
        self.assertEqual(r2["item"]["owner_player_id"], p3)
        self.assertGreater(r2["item"]["revision"], r1["item"]["revision"])
        with self.assertRaises(SyncError) as ctx:
            eng.item_op(p1, "drop", "item_a1_red_key")
        self.assertEqual(ctx.exception.code, "not_item_owner")

    def test_red_key_unlock_door_consumes_once_and_late_joiner_sees_unlocked(self):
        eng, (p1, p2, p3) = self._make_engine(3, act=1)
        eng.item_op(p2, "pickup", "item_a1_red_key")
        used = eng.item_op(p2, "use", "item_a1_red_key", target_id="door_a1_basement")
        self.assertEqual(used["item"]["state"], "consumed")
        self.assertFalse(used["item"]["visible"])
        self.assertFalse(used["item"]["visible_in_world"])
        self.assertEqual(used["item"]["render_mode"], "hidden")

        snap = eng.snapshot()
        self.assertFalse(snap["world_objects"]["door_a1_basement"]["locked"])
        self.assertFalse(snap["world_objects"]["padlock_a1_basement"]["locked"])
        self.assertIn("A1-DOOR", snap["completed_boundaries"])

        # Second pickup or use is rejected without duplicating key or re-locking door.
        with self.assertRaises(SyncError) as ctx:
            eng.item_op(p3, "pickup", "item_a1_red_key")
        self.assertEqual(ctx.exception.code, "conflict_item_unavailable")

        # Late joiner (4th player) sees consumed key + unlocked door immediately.
        eng.add_player("p4", "Late4", is_host=False)
        late_snap = eng.snapshot()
        self.assertEqual(late_snap["items"]["item_a1_red_key"]["state"], "consumed")
        self.assertFalse(late_snap["items"]["item_a1_red_key"]["visible"])
        self.assertFalse(late_snap["world_objects"]["door_a1_basement"]["locked"])

    def test_red_key_released_on_force_death_disconnect_and_lease_expiry(self):
        # 1. Force Death while holding Red Key.
        eng, (p1, p2, p3) = self._make_engine(3, act=1)
        eng.item_op(p2, "pickup", "item_a1_red_key")
        fd = eng.recovery_op(p2, "request", request_id=1)
        self.assertEqual(fd["status"], "started")
        self.assertIn("item_a1_red_key", fd["released_items"])
        key = eng.snapshot()["items"]["item_a1_red_key"]
        self.assertEqual(key["state"], "world")
        self.assertTrue(key["visible_in_world"])
        self.assertIsNone(key["owner_player_id"])
        self.assertEqual(key["location"], key["fallback_spawn"])

        # 2. Explicit disconnect while holding Red Key.
        eng.item_op(p3, "pickup", "item_a1_red_key")
        eng.remove_player(p3, reason="leave")
        key_after_leave = eng.snapshot()["items"]["item_a1_red_key"]
        self.assertEqual(key_after_leave["state"], "world")
        self.assertIsNone(key_after_leave["owner_player_id"])

        # 3. Lease expiry through LobbyStore while holding Red Key.
        now = 0.0
        store = LobbyStore(clock=lambda: now, idle_timeout=30.0)
        host = store.create({"name": "Lease", "player": "Host", "act": 1, "visibility": "open"})
        lid = host["lobby"]["id"]
        htok = host["token"]
        guest = store.join(lid, {"player": "KeyHolder"})
        gtok = guest["token"]
        store.update(lid, "items", {"token": gtok, "op": "pickup", "item_id": "item_a1_red_key"})
        now = 29.0
        store.update(lid, "snapshot", {"token": htok})  # Host stays alive
        store.expire_idle()
        self.assertEqual(store.get(lid)["lobby"]["players"], 2)
        now = 31.0
        store.expire_idle()
        snap = store.update(lid, "snapshot", {"token": htok})["snapshot"]
        self.assertEqual(len(snap["players"]), 1)
        self.assertEqual(snap["items"]["item_a1_red_key"]["state"], "world")
        self.assertIsNone(snap["items"]["item_a1_red_key"]["owner_player_id"])

    def test_revision_gap_ring_buffer_eviction_and_hash_mismatch_auto_resync(self):
        eng = SyncEngine(session_id="sess-gap", lobby_id="lob-gap", act=1, delta_log_size=20)
        eng.add_player("p1", "Host", is_host=True)
        eng.add_player("p2", "Guest", is_host=False)
        initial_snap = eng.snapshot()
        old_rev = initial_snap["state_rev"]
        old_hash = initial_snap["state_hash"]

        # Generate > delta_log_size mutations so old_rev is evicted.
        for i in range(30):
            eng.water_op("p1", "enter" if i % 2 == 0 else "exit", water_zone="water_a1_flooded_room")
        eng.item_op("p1", "pickup", "item_a1_red_key")
        resync = eng.sync_since(old_rev, client_state_hash=old_hash, actor_id="p2")
        self.assertEqual(resync["mode"], "full")
        self.assertEqual(resync["reason"], "delta_buffer_evicted")
        self.assertEqual(resync["snapshot"]["items"]["item_a1_red_key"]["owner_player_id"], "p1")

        # Same rev with stale/corrupted state_hash forces full resync.
        cur_rev = resync["state_rev"]
        bad_sync = eng.sync_since(cur_rev, client_state_hash="deadbeef00000000", actor_id="p2")
        self.assertEqual(bad_sync["mode"], "full")
        self.assertEqual(bad_sync["reason"], "state_hash_mismatch")

        # End-to-end client self-healing via ClientController.
        ctrl = ClientController(
            "127.0.0.1:8765",
            "Guest",
            transport=lambda addr, route, payload, **kw: (
                eng.sync_since(payload["since_rev"], client_state_hash=payload.get("state_hash"), actor_id="p2")
                if route.endswith("/sync")
                else {"snapshot": eng.snapshot()}
            ),
            async_mode=False,
        )
        ctrl.token = "tok"
        ctrl.current_id = "lob-gap"
        ctrl.session_id = "sess-gap"
        ctrl.player_id = "p2"
        ctrl.apply_snapshot(resync["snapshot"])
        ctrl.state_hash = "0000badhash00000"  # Simulate undetected local drift
        ctrl.force_local_item_tamper_for_check(
            "item_a1_red_key",
            {**ctrl.local_items["item_a1_red_key"], "state": "world", "owner_player_id": None, "visible": True},
        )
        ctrl.poll_session()
        self.assertEqual(ctrl.local_items["item_a1_red_key"]["owner_player_id"], "p1")
        self.assertEqual(ctrl.local_items["item_a1_red_key"]["state"], "carried")
        self.assertEqual(ctrl.state_hash, eng.state_hash())

    def test_cross_op_request_id_does_not_collide(self):
        eng, (p1, _) = self._make_engine(2, act=1)
        r_item = eng.item_op(p1, "pickup", "item_a1_red_key", request_id="shared-req-1")
        r_world = eng.world_op(p1, "door_a1_basement", "unlock", request_id="shared-req-1")
        self.assertIn("item", r_item)
        self.assertIn("object", r_world)
        self.assertFalse(r_world["object"]["locked"])


class WaterAndRouteAndCartSyncTests(unittest.TestCase):
    def test_underwater_wobble_strictly_per_player_across_3p_and_clears(self):
        eng = SyncEngine(session_id="sess-water", lobby_id="lob-water", act=2)
        eng.add_player("p1", "Host", is_host=True)
        eng.add_player("p2", "G1", is_host=False)
        eng.add_player("p3", "G2", is_host=False)

        # Overlapping entry: p1 enters, p2 enters, p3 stays dry.
        eng.water_op("p1", "enter", water_zone="pool_a2_water")
        eng.water_op("p2", "enter", water_zone="pool_a2_water")
        p = eng.snapshot()["players"]
        self.assertTrue(p["p1"]["in_water"] and p["p1"]["water_wobble"])
        self.assertTrue(p["p2"]["in_water"] and p["p2"]["water_wobble"])
        self.assertFalse(p["p3"]["in_water"] or p["p3"]["water_wobble"])

        # p1 exits -> p2 stays wet, p3 dry.
        eng.water_op("p1", "exit", water_zone="pool_a2_water")
        p = eng.snapshot()["players"]
        self.assertFalse(p["p1"]["water_wobble"])
        self.assertTrue(p["p2"]["water_wobble"])
        self.assertFalse(p["p3"]["water_wobble"])

        # Force Death on p1 while wet must NOT clear p2!
        eng.water_op("p1", "enter", water_zone="pool_a2_water")
        fd = eng.recovery_op("p1", "request", request_id=1)
        eng.recovery_op("p1", "ack", ticket_serial=fd["ticket"]["serial"])
        p = eng.snapshot()["players"]
        self.assertFalse(p["p1"]["water_wobble"])
        self.assertEqual(p["p1"]["audio_state"], "normal")
        self.assertTrue(p["p2"]["water_wobble"])

        # Draining pool valve clears p2 cleanly and blocks re-entry.
        eng.item_op("p3", "pickup", "item_a2_valve_wheel")
        eng.world_op("p3", "valve_a2_pool", "set_valve", value=1)
        self.assertFalse(eng.snapshot()["players"]["p2"]["water_wobble"])
        with self.assertRaises(SyncError) as ctx:
            eng.water_op("p3", "enter", water_zone="pool_a2_water")
        self.assertEqual(ctx.exception.code, "water_zone_drained")

        # Disconnect clears water state for departing player without touching survivors.
        eng.water_op("p2", "enter", water_zone="water_a1_flooded_room")
        eng.water_op("p3", "enter", water_zone="water_a1_flooded_room")
        eng.remove_player("p2", reason="disconnect")
        p = eng.snapshot()["players"]
        self.assertNotIn("p2", p)
        self.assertTrue(p["p3"]["water_wobble"])

    def test_act2_alternate_routes_never_relock_or_double_exit(self):
        eng = SyncEngine(session_id="sess-a2", lobby_id="lob-a2", act=2)
        eng.add_player("p1", "Host", is_host=True)
        eng.add_player("p2", "G1", is_host=False)
        eng.add_player("p3", "G2", is_host=False)

        # Complete gate route by p2.
        eng.item_op("p2", "pickup", "item_a2_gate_key")
        eng.world_op("p2", "door_a2_exit_gate", "unlock")
        eng.world_op("p2", "door_a2_exit_gate", "open")
        self.assertIn("route_a2_gate", eng.completed_routes)

        # Complete boards route by p3 -> gate stays open and completed!
        eng.item_op("p3", "pickup", "item_a2_crowbar")
        eng.world_op("p3", "boards_a2_fence", "remove_boards")
        self.assertEqual(eng.completed_routes, {"route_a2_gate", "route_a2_boards"})

        # Attempt to close completed gate route -> stays open!
        eng.world_op("p1", "door_a2_exit_gate", "close")
        self.assertTrue(eng.world_objects["door_a2_exit_gate"]["open"])

        # Complete trampoline route by p1 -> A2-EXIT still not fired automatically.
        eng.world_op("p1", "prop_a2_trampoline", "move_prop", position="fence_edge")
        self.assertEqual(
            eng.completed_routes, {"route_a2_gate", "route_a2_boards", "route_a2_trampoline"}
        )
        self.assertFalse(eng.a2_exit_committed)

        # Trigger A2-EXIT once; simultaneous duplicate trigger commits once.
        t1 = eng.cutscene_op("p2", "trigger", boundary_id="A2-EXIT")
        t2 = eng.cutscene_op("p3", "trigger", boundary_id="A2-EXIT")
        self.assertEqual(t1["outcome"], "started")
        self.assertEqual(t2["outcome"], "already_active")
        tid, ep = t1["transition"]["transition_id"], t1["transition"]["epoch"]
        for pid in ("p1", "p2", "p3"):
            eng.cutscene_op(pid, "ack", transition_id=tid, epoch=ep)
        self.assertTrue(eng.a2_exit_committed)
        self.assertEqual(eng.act, 3)

        # Re-triggering A2-EXIT after completion never fires twice.
        again = eng.cutscene_op("p1", "trigger", boundary_id="A2-EXIT")
        self.assertEqual(again["outcome"], "already_completed")

    def test_supermarket_cart_3p_partial_reconnect_wrong_right_checkout_and_reset(self):
        eng = SyncEngine(session_id="sess-mkt", lobby_id="lob-mkt", act=3)
        eng.add_player("p1", "Host", is_host=True)
        eng.add_player("p2", "G1", is_host=False)
        eng.add_player("p3", "G2", is_host=False)

        eng.cart_op("p1", "add", item_id="cart_milk")
        eng.cart_op("p2", "add", item_id="cart_shoe")  # wrong decoy
        eng.cart_op("p3", "add", item_id="cart_cereal")

        # Duplicate add of same item rejected.
        with self.assertRaises(SyncError) as ctx:
            eng.cart_op("p1", "add", item_id="cart_milk")
        self.assertEqual(ctx.exception.code, "cart_item_already_present")

        # Wrong checkout fails deterministically without granting crouch_concealment.
        bad = eng.cart_op("p2", "checkout")["checkout_result"]
        self.assertFalse(bad["passed"])
        self.assertIn("cart_shoe", bad["wrong_items"])
        self.assertIn("cart_bread", bad["missing_items"])
        self.assertNotIn("crouch_concealment", eng.team_abilities)

        # Late joiner sees partial cart identically.
        eng.add_player("p4", "Late4", is_host=False)
        late_cart = eng.snapshot()["cart"]
        self.assertEqual({s["item_id"] for s in late_cart["slots"]}, {"cart_milk", "cart_shoe", "cart_cereal"})

        # Queued late joiner cannot reset cart mid-transition.
        eng.cutscene_op("p1", "trigger", boundary_id="A3-INTRO")
        eng.add_player("p5", "Queued5", is_host=False)
        with self.assertRaises(SyncError) as ctx:
            eng.cart_op("p5", "reset", reason="queued_attempt")
        self.assertEqual(ctx.exception.code, "player_queued_for_transition")
        eng.cutscene_op("p1", "retry_checkpoint")

        # Capture/reset empties cart consistently and returns items to world.
        reset_res = eng.cart_op("p1", "reset", reason="shopper_capture")
        self.assertEqual(reset_res["cart"]["slots"], [])
        self.assertEqual(eng.items["cart_milk"].state, "world")
        self.assertEqual(eng.items["cart_shoe"].state, "world")

        # Fill exact 5 required items across 3 players and pass checkout.
        for pid, iid in (
            ("p1", "cart_milk"),
            ("p2", "cart_cereal"),
            ("p3", "cart_bread"),
            ("p1", "cart_soup"),
            ("p4", "cart_apple"),
        ):
            eng.cart_op(pid, "add", item_id=iid)
        good = eng.cart_op("p3", "checkout")["checkout_result"]
        self.assertTrue(good["passed"])
        self.assertIn("crouch_concealment", eng.team_abilities)
        for pid in ("p1", "p2", "p3", "p4", "p5"):
            self.assertIn("crouch_concealment", eng.players[pid].abilities)

    def test_neighbor_modifiers_host_only_bounds_and_dual_catch_dedup(self):
        eng = SyncEngine(session_id="sess-mod", lobby_id="lob-mod", act=1)
        eng.add_player("p1", "Host", is_host=True)
        eng.add_player("p2", "Guest", is_host=False)
        eng.set_ready("p2", True)
        eng.start_session("p1")
        eng.set_checkpoint("p1", "door_phase", boundary_id="A1-DOOR")

        # Guest rejected on modifiers & neighbor_op.
        with self.assertRaises(SyncError) as ctx:
            eng.update_modifiers("p2", {"speed_multiplier": 1.5})
        self.assertEqual(ctx.exception.code, "host_only")

        # Out-of-bounds, bool, NaN, Inf, and 10**400 rejected cleanly.
        for bad_val in (0.1, 3.0, True, "fast", float("nan"), float("inf"), 10**400):
            with self.subTest(bad_val=bad_val):
                with self.assertRaises(SyncError) as ctx:
                    eng.update_modifiers("p1", {"speed_multiplier": bad_val})
                self.assertEqual(ctx.exception.code, "invalid_modifier_bounds")

        # Enable Second Neighbor in free-roam A1-DOOR -> active.
        eng.update_modifiers("p1", {"second_neighbor_enabled": True, "speed_preset": "faster"})
        self.assertTrue(eng.neighbor_actors["second_neighbor"]["active"])
        self.assertFalse(eng.second_neighbor_suspended)

        # Dual-Neighbor catch yields EXACTLY 1 catch ticket for p2!
        dc = eng.neighbor_op("p1", "dual_catch", target_player_id="p2")
        self.assertIsNotNone(dc["catch"])
        self.assertFalse(dc["deduplicated"])
        dup = eng.neighbor_op("p1", "catch", target_player_id="p2", neighbor_id="second_neighbor")
        self.assertIsNone(dup["catch"])
        self.assertTrue(dup["deduplicated"])
        eng.recovery_op("p2", "ack", ticket_serial=dc["catch"]["serial"])

        # Cutscene suspends Second Neighbor and restores afterward in free-roam.
        tr = eng.cutscene_op("p1", "trigger", boundary_id="A1-BASE")["transition"]
        self.assertTrue(eng.second_neighbor_suspended)
        self.assertFalse(eng.neighbor_actors["second_neighbor"]["active"])
        eng.cutscene_op("p1", "ack", transition_id=tr["transition_id"], epoch=tr["epoch"])
        eng.cutscene_op("p2", "ack", transition_id=tr["transition_id"], epoch=tr["epoch"])
        # A1-BASE leads into A1-EXIT (still story-only), then jumping to A2-ROUTES restores Second Neighbor.
        self.assertTrue(eng.second_neighbor_suspended)
        eng.set_checkpoint("p1", "a2_yard", boundary_id="A2-ROUTES")
        self.assertFalse(eng.second_neighbor_suspended)
        self.assertTrue(eng.neighbor_actors["second_neighbor"]["active"])

    def test_force_death_missing_neighbor_deferral_and_caught_during_cutscene(self):
        eng = SyncEngine(session_id="sess-fd", lobby_id="lob-fd", act=1)
        eng.add_player("p1", "Host", is_host=True)
        eng.add_player("p2", "G1", is_host=False)
        eng.add_player("p3", "G2", is_host=False)

        # Missing/stuck Neighbor AI must NOT block Force Death (uses synthetic ticket).
        eng.neighbor_op("p1", "set_state", neighbor_id="story_neighbor", ai_state="missing")
        fd = eng.recovery_op("p2", "request", request_id=1)
        self.assertEqual(fd["status"], "started")
        self.assertEqual(fd["ticket"]["source"], "force_death_synthetic")
        # Duplicate & already-caught checks.
        dup = eng.recovery_op("p2", "request", request_id=1)
        self.assertEqual(dup["status"], "duplicate")
        already = eng.recovery_op("p2", "request", request_id=2)
        self.assertEqual(already["status"], "already_caught")
        # p3 stays completely unaffected.
        self.assertFalse(eng.players["p3"].caught)
        self.assertFalse(eng.players["p3"].input_locked)

        # Completing a cutscene while p2 is still caught MUST preserve p2's catch lock!
        tr = eng.cutscene_op("p1", "trigger", boundary_id="A1-INTRO")["transition"]
        # p3 requests Force Death during transition -> QUEUED.
        q3 = eng.recovery_op("p3", "request", request_id=1)
        self.assertEqual(q3["status"], "queued")
        for pid in ("p1", "p2", "p3"):
            eng.cutscene_op(pid, "ack", transition_id=tr["transition_id"], epoch=tr["epoch"])

        p2 = eng.players["p2"]
        self.assertTrue(p2.caught and p2.respawning)
        self.assertTrue(p2.input_locked)
        self.assertEqual(p2.camera_mode, "catch")
        # p3's deferred catch started on unlock!
        p3 = eng.players["p3"]
        self.assertTrue(p3.caught)
        self.assertEqual(eng.recovery.player_state("p3")["last_outcome"], "started")
        # p1 is free!
        p1 = eng.players["p1"]
        self.assertFalse(p1.caught or p1.input_locked)
        self.assertEqual(p1.camera_mode, "gameplay")


if __name__ == "__main__":
    unittest.main()
