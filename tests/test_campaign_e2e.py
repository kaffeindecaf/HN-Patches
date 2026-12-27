"""Full linked N-player campaign E2E tests (A1-INTRO through FINALE-2) over real HTTP server.

Exercises 3- and 4-player flows end-to-end via ClientController against the live loopback
HTTP server, verifying progression, Red Key, alternate routes, all 3 Fear rooms, abilities,
water isolation, Second Neighbor suspension/restoration, Force Death, Finale-1/2 commit-once,
diagnostics correlation IDs, and privacy-scrubbed diagnostic bundle export.
"""

from __future__ import annotations

import json
from threading import Thread
import unittest

from app import ClientController
import diagnostics_export
from server import create_server


class FullCampaignE2ETests(unittest.TestCase):
    def setUp(self):
        self.now = 0.0
        self.server = create_server("127.0.0.1", 0, clock=lambda: self.now)
        self.thread = Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.addCleanup(self._stop)
        self.addr = f"127.0.0.1:{self.server.server_port}"

    def _stop(self):
        self.server.shutdown()
        self.thread.join(timeout=3)
        self.server.server_close()

    def _client(self, name: str, steam_id: str = "") -> ClientController:
        return ClientController(self.addr, name, steam_id=steam_id, async_mode=False)

    def _complete_barrier(self, trigger_ctrl: ClientController, participants: list[ClientController], boundary_id: str):
        trigger_ctrl.cutscene_op("trigger", boundary_id=boundary_id)
        for c in participants:
            c.poll_session(force_reconnect=True)
        active = trigger_ctrl.snapshot["cutscene"]["active"]
        self.assertIsNotNone(active, f"Expected active transition for {boundary_id}")
        tid, ep = active["transition_id"], active["epoch"]
        for c in participants:
            c.cutscene_op("ready", transition_id=tid, epoch=ep)
            c.cutscene_op("loaded", transition_id=tid, epoch=ep)
            c.cutscene_op("ack", transition_id=tid, epoch=ep)
        for c in participants:
            c.poll_session(force_reconnect=True)
            self.assertIsNone(c.snapshot["cutscene"]["active"])

    def _assert_converged(self, clients: list[ClientController]):
        for c in clients:
            c.request_full_snapshot(reason="e2e_check")
        hashes = {c.state_hash for c in clients}
        self.assertEqual(len(hashes), 1, f"Clients diverged: {[(c.player_name, c.state_rev, c.state_hash) for c in clients]}")
        revs = {c.state_rev for c in clients}
        self.assertEqual(len(revs), 1)

    def test_full_linked_campaign_3p_with_4th_late_join_and_diagnostics_bundle(self):
        host = self._client("Host", "steam_p1")
        g1 = self._client("Guest1", "steam_p2")
        g2 = self._client("Guest2", "steam_p3")
        late = self._client("Late4", "steam_p4")

        # Create Act 1 lobby with Second Neighbor enabled.
        host.create_lobby(
            name="Full Campaign",
            act=1,
            visibility="password",
            password="CampaignSecret!123",
            capacity=4,
            region="na-east",
            modifiers={"speed_preset": "default", "second_neighbor_enabled": True},
        )
        lid = host.current_id
        g1.join_lobby(lid, password="CampaignSecret!123")
        g2.join_lobby(lid, password="CampaignSecret!123")
        g1.set_ready(True)
        g2.set_ready(True)
        host.start_session()
        party = [host, g1, g2]

        # A1-INTRO (Second Neighbor suspended during cutscene).
        host.cutscene_op("trigger", boundary_id="A1-INTRO")
        self.assertTrue(host.snapshot["neighbors"]["second_neighbor_suspended"])
        for c in party:
            c.poll_session(force_reconnect=True)
        tr = host.snapshot["cutscene"]["active"]
        for c in party:
            c.cutscene_op("ack", transition_id=tr["transition_id"], epoch=tr["epoch"])

        # A1-DOOR: Guest1 grabs Red Key, Guest2 hits conflict, Guest1 Force-Dies dropping key, Host unlocks door.
        for c in party:
            c.poll_session(force_reconnect=True)
        self.assertFalse(host.snapshot["neighbors"]["second_neighbor_suspended"])  # Restored in free-roam!
        g1.item_op("pickup", "item_a1_red_key")
        g2.item_op("pickup", "item_a1_red_key")
        self.assertEqual(g2.last_error["code"], "stale_item_revision")
        self.assertEqual(g2.local_items["item_a1_red_key"]["owner_player_id"], g1.player_id)
        g2.item_op("pickup", "item_a1_red_key")
        self.assertEqual(g2.last_error["code"], "conflict_item_taken")
        g1.water_op("enter", "water_a1_flooded_room")
        g1.request_force_death()
        self.assertEqual(g1.local_items["item_a1_red_key"]["state"], "world")
        self.assertFalse(g1.snapshot["players"][g1.player_id]["water_wobble"])
        g1.recovery_finish("ack", ticket_serial=g1.last_force_death_outcome["ticket"]["serial"])
        host.poll_session(force_reconnect=True)
        host.item_op("pickup", "item_a1_red_key")
        host.item_op("use", "item_a1_red_key", target_id="door_a1_basement")
        self.assertEqual(host.local_items["item_a1_red_key"]["state"], "consumed")
        self._assert_converged(party)

        # A1-BASE and A1-EXIT -> Act 2.
        self._complete_barrier(g1, party, "A1-BASE")
        self._complete_barrier(g2, party, "A1-EXIT")
        self.assertEqual(host.snapshot["act"], 2)

        # A2-INTRO -> A2-ROUTES (4th player late joins during A2-INTRO and is released afterward!).
        host.cutscene_op("trigger", boundary_id="A2-INTRO")
        late.join_lobby(lid, password="CampaignSecret!123")
        self.assertTrue(late.queued_for_transition)
        for c in party:
            c.poll_session(force_reconnect=True)
        tr_a2 = host.snapshot["cutscene"]["active"]
        for c in party:
            c.cutscene_op("ack", transition_id=tr_a2["transition_id"], epoch=tr_a2["epoch"])
        party.append(late)
        late.poll_session(force_reconnect=True)
        self.assertFalse(late.queued_for_transition)
        self.assertFalse(late.snapshot["players"][late.player_id]["input_locked"])

        # Complete two alternate routes + drain pool + verify water scoping.
        g2.water_op("enter", "pool_a2_water")
        g1.item_op("pickup", "item_a2_crowbar")
        g1.world_op("boards_a2_fence", "remove_boards")
        late.world_op("prop_a2_trampoline", "move_prop", position="fence_edge")
        self.assertTrue(set(["route_a2_boards", "route_a2_trampoline"]).issubset(
            set(late.snapshot["routes"]["completed_routes"])
        ))
        host.poll_session(force_reconnect=True)
        host.item_op("pickup", "item_a2_valve_wheel")
        host.world_op("valve_a2_pool", "set_valve", value=1)
        g2.poll_session(force_reconnect=True)
        self.assertFalse(g2.snapshot["players"][g2.player_id]["water_wobble"])
        self._assert_converged(party)

        # A2-EXIT -> Act 3 (commit once).
        self._complete_barrier(late, party, "A2-EXIT")
        self.assertEqual(host.snapshot["act"], 3)
        self.assertTrue(host.snapshot["routes"]["a2_exit_committed"])

        # A3-INTRO -> F-MARKET (wrong then right checkout grants crouch_concealment).
        self._complete_barrier(host, party, "A3-INTRO")
        self._complete_barrier(g1, party, "F-MARKET")
        g1.cart_op("add", item_id="cart_milk")
        g2.cart_op("add", item_id="cart_paint")
        host.cart_op("checkout")
        self.assertIn("rejected", host.last_checkout_message.lower())
        g2.cart_op("reset", reason="shopper_capture")
        for ctrl, item_id in (
            (host, "cart_milk"),
            (g1, "cart_cereal"),
            (g2, "cart_bread"),
            (late, "cart_soup"),
            (host, "cart_apple"),
        ):
            ctrl.cart_op("add", item_id=item_id)
        late.cart_op("checkout")
        self.assertIn("crouch_concealment", late.snapshot["team_abilities"])

        # F-SCHOOL: lockers protect occupant from catch + completion grants shove.
        self._complete_barrier(g2, party, "F-SCHOOL")
        host.poll_session(force_reconnect=True)
        g1.world_op("locker_f_school_1", "enter_locker")
        host.neighbor_op("catch", target_player_id=g1.player_id)
        g1.poll_session(force_reconnect=True)
        self.assertFalse(g1.snapshot["players"][g1.player_id]["caught"])
        g1.world_op("locker_f_school_1", "exit_locker")
        self.assertIn("shove", host.snapshot["team_abilities"])

        # F-DARK grants double_jump.
        self._complete_barrier(late, party, "F-DARK")
        self.assertIn("double_jump", host.snapshot["team_abilities"])

        # A3-BASE (all 3 abilities present across all 4 players).
        for c in party:
            c.poll_session(force_reconnect=True)
            self.assertEqual(
                set(c.snapshot["players"][c.player_id]["abilities"]),
                {"crouch_concealment", "shove", "double_jump"},
            )
        self._complete_barrier(host, party, "A3-BASE")

        # FINALE-1: activate 3 devices (dedup duplicate device), enter upper house.
        host.finale_op("activate_device", device_id="device_finale_umbrella_launcher")
        g1.finale_op("activate_device", device_id="device_finale_umbrella_launcher")  # duplicate dedup
        self.assertEqual(g1.snapshot["finale"]["finale_1_hits"], 1)
        g1.finale_op("activate_device", device_id="device_finale_switch_left")
        g2.finale_op("activate_device", device_id="device_finale_switch_right")
        self.assertTrue(g2.snapshot["finale"]["finale_1_upper_house_unlocked"])
        g2.finale_op("enter_upper_house")
        late.finale_op("enter_upper_house")
        self.assertEqual(len(late.snapshot["finale"]["finale_1_players_in_upper_house"]), 2)

        # FINALE-2: advance defense phases 1..4 sequentially (out-of-order rejected) and commit once!
        host.finale_op("advance_defense", phase=3)
        self.assertEqual(host.last_error["code"], "invalid_finale_phase")
        for phase in (1, 2, 3, 4):
            party[phase % len(party)].finale_op("advance_defense", phase=phase)
        host.finale_op("complete")
        g1.finale_op("complete")  # duplicate commit-once check
        self.assertTrue(g1.snapshot["finale"]["finale_2_credits_committed"])
        self.assertEqual(g1.snapshot["phase"], "completed")
        self._assert_converged(party)

        # Verify diagnostics trace + privacy-scrubbed bundle export contain zero secrets/tokens.
        host.fetch_diagnostics(limit=200)
        bundle = diagnostics_export.build_diagnostic_bundle(
            stability_report={"steam": {"build_id": "4340169", "executable_present": True}},
            server_trace_events=host.server_trace_events,
            client_trace_events=host.client_trace_events,
        )
        raw = json.dumps(bundle, allow_nan=False)
        for secret in ("CampaignSecret!123", host.token, g1.token, g2.token, late.token):
            self.assertNotIn(secret, raw)
        self.assertGreater(bundle["trace_summary"]["total_events"], 20)
        self.assertIn("FINALE-2", bundle["trace_summary"]["observed_boundaries"])


if __name__ == "__main__":
    unittest.main()
