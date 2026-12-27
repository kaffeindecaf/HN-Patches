"""Exercise the host-side N-player personal recovery (Force Death) state machine."""

import unittest

from recovery import CatchTicket, PersonalRecovery, RequestStatus
from sync_engine import SyncEngine


class PersonalRecoveryTests(unittest.TestCase):
    def setUp(self):
        self.recovery = PersonalRecovery()
        self.recovery.add_player("host")
        self.recovery.add_player("guest")

    def test_guest_request_catches_only_guest_and_replay_stays_consumed(self):
        catch = self.recovery.request_force_death("guest", 1)
        self.assertEqual(catch.status, RequestStatus.STARTED)
        self.assertEqual(catch.catch.player_id, "guest")
        self.assertEqual(self.recovery.unlock_transition(), ())
        self.assertEqual(
            self.recovery.request_force_death("guest", 2).status,
            RequestStatus.ALREADY_CAUGHT,
        )
        self.assertTrue(self.recovery.finish_catch(catch.catch))
        self.assertEqual(
            self.recovery.request_force_death("guest", 1).status,
            RequestStatus.DUPLICATE,
        )
        self.assertEqual(
            self.recovery.request_force_death("guest", 2).status,
            RequestStatus.DUPLICATE,
        )
        self.assertEqual(
            self.recovery.request_force_death("guest", 3).status,
            RequestStatus.STARTED,
        )

    def test_transition_coalesces_separate_players_and_removes_departed_player(self):
        self.recovery.add_player("departed")
        self.recovery.lock_transition()
        for player, number in (("host", 1), ("guest", 1), ("guest", 2), ("departed", 1)):
            with self.subTest(player=player, number=number):
                response = self.recovery.request_force_death(player, number)
                self.assertEqual(response.status, RequestStatus.QUEUED)
                self.assertIsNone(response.catch)
        self.assertEqual(
            self.recovery.request_force_death("guest", 2).status,
            RequestStatus.DUPLICATE,
        )
        self.recovery.remove_player("departed")
        catches = self.recovery.unlock_transition()
        self.assertEqual({catch.player_id for catch in catches}, {"host", "guest"})
        self.assertEqual(len(catches), 2)
        for pid in ("host", "guest"):
            self.assertEqual(self.recovery.player_state(pid)["last_outcome"], "started")
        self.assertEqual(self.recovery.unlock_transition(), ())

    def test_ordinary_catch_consumes_queued_recovery(self):
        self.recovery.lock_transition()
        self.recovery.request_force_death("guest", 1)
        natural_catch = self.recovery.observe_neighbor_catch("guest")
        self.assertIsNotNone(natural_catch)
        self.assertEqual(self.recovery.unlock_transition(), ())
        self.assertEqual(
            self.recovery.request_force_death("guest", 2).status,
            RequestStatus.ALREADY_CAUGHT,
        )
        self.assertTrue(self.recovery.finish_catch(natural_catch))
        self.assertEqual(
            self.recovery.request_force_death("guest", 3).status,
            RequestStatus.STARTED,
        )

    def test_rejects_unknown_player_and_invalid_sequences(self):
        for player, number in (("unknown", 1), ("guest", 0), ("guest", True), ("guest", -5)):
            with self.subTest(player=player, number=number):
                self.assertEqual(
                    self.recovery.request_force_death(player, number).status,
                    RequestStatus.REJECTED,
                )
        self.assertEqual(
            self.recovery.request_force_death("guest", 1).status,
            RequestStatus.STARTED,
        )

    def test_late_completion_cannot_clear_a_new_catch(self):
        first = self.recovery.request_force_death("guest", 1).catch
        self.recovery.remove_player("guest")
        self.recovery.add_player("guest")
        second = self.recovery.request_force_death("guest", 1).catch
        self.assertNotEqual(first.member_gen, second.member_gen)
        self.assertFalse(self.recovery.finish_catch(first))
        self.assertTrue(self.recovery.finish_catch(second))

    def test_n_player_simultaneous_requests_stay_isolated(self):
        for pid in ("guest2", "guest3", "guest4"):
            self.recovery.add_player(pid)
        tickets = {}
        for pid in ("host", "guest", "guest2", "guest3", "guest4"):
            reply = self.recovery.request_force_death(pid, 1)
            self.assertEqual(reply.status, RequestStatus.STARTED)
            self.assertEqual(reply.catch.player_id, pid)
            tickets[pid] = reply.catch
        self.assertEqual(len({t.serial for t in tickets.values()}), 5)

        # Completing one player's catch does not release the others.
        self.assertTrue(self.recovery.finish_catch(tickets["guest2"]))
        self.assertIsNone(self.recovery.active_catch_for("guest2"))
        for other in ("host", "guest", "guest3", "guest4"):
            self.assertEqual(self.recovery.active_catch_for(other), tickets[other])

    def test_dual_neighbor_catch_deduplicates_to_single_ticket(self):
        ticket = self.recovery.observe_dual_neighbor_catch(
            "guest", ("story_neighbor", "second_neighbor")
        )
        self.assertIsNotNone(ticket)
        self.assertEqual(ticket.neighbor_id, "story_neighbor")
        # A simultaneous catch from the second Neighbor is ignored while active.
        self.assertIsNone(
            self.recovery.observe_neighbor_catch("guest", neighbor_id="second_neighbor")
        )
        self.assertEqual(self.recovery.active_catch_for("guest"), ticket)
        self.assertTrue(self.recovery.finish_catch(ticket))
        # Subsequent catch by second_neighbor works once prior catch finishes.
        next_ticket = self.recovery.observe_neighbor_catch("guest", neighbor_id="second_neighbor")
        self.assertIsNotNone(next_ticket)
        self.assertEqual(next_ticket.neighbor_id, "second_neighbor")

    def test_missing_or_stuck_neighbor_does_not_block_force_death(self):
        self.recovery.set_neighbor_ai_available(False)
        reply = self.recovery.request_force_death("guest", 1)
        self.assertEqual(reply.status, RequestStatus.STARTED)
        self.assertIsNotNone(reply.catch)
        self.assertEqual(reply.catch.source, "force_death_synthetic")
        self.assertEqual(reply.reason, "synthetic_catch_neighbor_unavailable")
        self.assertTrue(self.recovery.finish_catch(reply.catch))

    def test_global_reset_only_reports_unavailable_until_unlocked(self):
        self.recovery.lock_transition(reason="team_reset_required", global_reset_only=True)
        reply = self.recovery.request_force_death("guest", 1)
        self.assertEqual(reply.status, RequestStatus.UNAVAILABLE)
        self.assertEqual(reply.reason, "team_reset_required")
        self.assertIsNone(reply.catch)
        self.assertEqual(self.recovery.unlock_transition(), ())
        after = self.recovery.request_force_death("guest", 2)
        self.assertEqual(after.status, RequestStatus.STARTED)

    def test_failed_catch_releases_lock_and_allows_retry(self):
        started = self.recovery.request_force_death("guest", 1)
        self.assertEqual(started.status, RequestStatus.STARTED)
        self.assertTrue(self.recovery.fail_catch(started.catch, reason="pawn_missing"))
        state = self.recovery.player_state("guest")
        self.assertEqual(state["last_outcome"], "failed")
        self.assertEqual(state["last_reason"], "pawn_missing")
        self.assertIsNone(state["active_catch"])
        retry = self.recovery.request_force_death("guest", 2)
        self.assertEqual(retry.status, RequestStatus.STARTED)
        self.assertIsNotNone(self.recovery.finish_catch_by_serial("guest", retry.catch.serial))

    def test_sync_engine_force_death_releases_red_key_and_water_for_requester_only(self):
        now = [0.0]
        engine = SyncEngine(session_id="sess-rec", lobby_id="lob-rec", act=1, clock=lambda: now[0])
        engine.add_player("p-1", "Host", is_host=True)
        engine.add_player("p-2", "Guest1", is_host=False)
        engine.add_player("p-3", "Guest2", is_host=False)

        # Guest1 picks up Act 1 Red Key and both Guest1 & Guest2 enter water.
        engine.item_op("p-2", "pickup", "item_a1_red_key")
        engine.water_op("p-2", "enter", water_zone="water_a1_flooded_room")
        engine.water_op("p-3", "enter", water_zone="water_a1_flooded_room")

        # Mark Story Neighbor stuck; Guest1 uses Force Death.
        engine.neighbor_op("p-1", "set_state", neighbor_id="story_neighbor", ai_state="stuck")
        res = engine.recovery_op("p-2", "request", request_id=1)
        self.assertEqual(res["status"], "started")
        self.assertEqual(res["ticket"]["source"], "force_death_synthetic")
        self.assertIn("item_a1_red_key", res["released_items"])

        snap = engine.snapshot()
        # Red Key safely returned to world fallback spawn, visible to everyone!
        key = snap["items"]["item_a1_red_key"]
        self.assertEqual(key["state"], "world")
        self.assertIsNone(key["owner_player_id"])
        self.assertTrue(key["visible"])
        self.assertTrue(key["visible_in_world"])
        self.assertEqual(key["location"], key["fallback_spawn"])

        # Only Guest1 is caught and cleared of water; Host and Guest2 are unaffected!
        self.assertTrue(snap["players"]["p-2"]["caught"])
        self.assertFalse(snap["players"]["p-2"]["in_water"])
        self.assertFalse(snap["players"]["p-2"]["water_wobble"])
        self.assertFalse(snap["players"]["p-1"]["caught"])
        self.assertFalse(snap["players"]["p-3"]["caught"])
        self.assertTrue(snap["players"]["p-3"]["in_water"])
        self.assertTrue(snap["players"]["p-3"]["water_wobble"])

        # Ack restores Guest1 controls and spawn.
        ack = engine.recovery_op("p-2", "ack", ticket_serial=res["ticket"]["serial"])
        self.assertEqual(ack["status"], "completed")
        after = engine.snapshot()
        self.assertFalse(after["players"]["p-2"]["caught"])
        self.assertFalse(after["players"]["p-2"]["input_locked"])
        self.assertEqual(after["players"]["p-2"]["camera_mode"], "gameplay")
        self.assertEqual(after["players"]["p-2"]["audio_state"], "normal")


if __name__ == "__main__":
    unittest.main()
