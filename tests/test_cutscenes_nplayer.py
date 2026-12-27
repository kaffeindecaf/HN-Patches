"""Adversarial N-player cutscene & transition barrier tests across all 15 boundaries.

Covers host-first, guest-first, 3-player staggered, simultaneous triggers,
disconnect/lease-expiry mid-cutscene, late-join queueing & release, timeout
fallback, duplicate notifications, stale transition_id/epoch/act rejection,
skip handling, and input/camera/audio lock restoration.
"""

from __future__ import annotations

import itertools
import unittest

from campaign_data import BOUNDARY_LIST
from server import LobbyStore
from sync_engine import SyncEngine, SyncError


class All15BoundariesTests(unittest.TestCase):
    def _new_engine(self, act: int, n_players: int = 3, *, clock=None) -> tuple[SyncEngine, list[str]]:
        kwargs = {"session_id": f"sess-cs-{act}-{n_players}", "lobby_id": "lob-cs", "act": act}
        if clock is not None:
            kwargs["clock"] = clock
        eng = SyncEngine(**kwargs)
        ids = []
        for i in range(n_players):
            pid = f"p{i + 1}"
            eng.add_player(pid, f"P{i + 1}", is_host=(i == 0))
            ids.append(pid)
        eng.started = True
        eng.phase = "playing"
        return eng, ids

    def test_all_15_boundaries_host_first_guest_first_and_3p_staggered(self):
        self.assertEqual(len(BOUNDARY_LIST), 15)
        for spec in BOUNDARY_LIST:
            orderings = [
                ("host_first", ("p1", "p2", "p3")),
                ("guest_first", ("p2", "p1", "p3")),
                ("guest3_staggered", ("p3", "p2", "p1")),
            ]
            for label, trigger_order in orderings:
                with self.subTest(boundary=spec.boundary_id, ordering=label):
                    eng, ids = self._new_engine(spec.act, 3)
                    eng.set_checkpoint("p1", "setup", boundary_id=spec.boundary_id)
                    first, second, third = trigger_order
                    res1 = eng.cutscene_op(first, "trigger", boundary_id=spec.boundary_id)
                    if spec.barrier_mode == "checkpoint_only":
                        self.assertEqual(res1["outcome"], "completed")
                        for pid in ids:
                            p = eng.players[pid]
                            self.assertFalse(p.input_locked)
                            self.assertEqual(p.camera_mode, "gameplay")
                            self.assertEqual(p.audio_state, "normal")
                        continue

                    self.assertEqual(res1["outcome"], "started")
                    tid = res1["transition"]["transition_id"]
                    ep = res1["transition"]["epoch"]
                    # Simultaneous/subsequent triggers from other players commit only once.
                    res2 = eng.cutscene_op(second, "trigger", boundary_id=spec.boundary_id)
                    res3 = eng.cutscene_op(third, "trigger", boundary_id=spec.boundary_id)
                    self.assertEqual(res2["outcome"], "already_active")
                    self.assertEqual(res3["outcome"], "already_active")
                    self.assertEqual(res2["transition"]["transition_id"], tid)

                    # Story-Neighbor-only boundaries suspend Second Neighbor.
                    if spec.requires_story_neighbor_only:
                        self.assertTrue(eng.story_neighbor_only)

                    # Staggered ready -> loaded -> ack; completes only after LAST participant ACKs.
                    eng.cutscene_op(first, "ready", transition_id=tid, epoch=ep)
                    eng.cutscene_op(second, "loaded", transition_id=tid, epoch=ep)
                    r_a1 = eng.cutscene_op(first, "ack", transition_id=tid, epoch=ep)
                    r_a2 = eng.cutscene_op(second, "ack", transition_id=tid, epoch=ep)
                    self.assertEqual(r_a1["outcome"], "recorded")
                    self.assertEqual(r_a2["outcome"], "recorded")
                    self.assertIsNotNone(eng.active_transition)

                    r_a3 = eng.cutscene_op(third, "ack", transition_id=tid, epoch=ep)
                    self.assertEqual(r_a3["outcome"], "completed")
                    self.assertIsNone(eng.active_transition)
                    self.assertIn(spec.boundary_id, eng.completed_boundaries)
                    self.assertEqual(eng.epoch, ep + 1)

                    # Verify input/camera/audio restored on ALL 3 players.
                    for pid in ids:
                        p = eng.players[pid]
                        self.assertFalse(p.input_locked)
                        self.assertEqual(p.camera_mode, "gameplay")
                        self.assertEqual(p.audio_state, "normal")
                        self.assertEqual(p.barrier_state, "none")

    def test_peer_disconnect_and_lease_expiry_mid_cutscene_auto_release(self):
        # Disconnect via SyncEngine.
        eng, (p1, p2, p3) = self._new_engine(1, 3)
        tr = eng.cutscene_op(p1, "trigger", boundary_id="A1-BASE")["transition"]
        tid, ep = tr["transition_id"], tr["epoch"]
        eng.cutscene_op(p1, "ack", transition_id=tid, epoch=ep)
        eng.cutscene_op(p2, "ack", transition_id=tid, epoch=ep)
        # p3 disconnects while still pending -> barrier auto-completes for p1 & p2!
        eng.remove_player(p3, reason="disconnect")
        self.assertIsNone(eng.active_transition)
        for pid in (p1, p2):
            self.assertFalse(eng.players[pid].input_locked)
            self.assertEqual(eng.players[pid].camera_mode, "gameplay")
            self.assertEqual(eng.players[pid].audio_state, "normal")

        # Lease expiry mid-cutscene through LobbyStore.
        now = 0.0
        store = LobbyStore(clock=lambda: now, idle_timeout=20.0)
        host = store.create({"name": "CS", "player": "H", "act": 1, "visibility": "open"})
        lid, htok = host["lobby"]["id"], host["token"]
        g1 = store.join(lid, {"player": "G1"})["token"]
        g2 = store.join(lid, {"player": "G2"})["token"]
        store.update(lid, "ready", {"token": g1, "ready": True})
        store.update(lid, "ready", {"token": g2, "ready": True})
        store.update(lid, "start", {"token": htok})
        tr2 = store.update(lid, "cutscene", {"token": htok, "op": "trigger", "boundary_id": "A1-EXIT"})["transition"]
        store.update(lid, "cutscene", {"token": htok, "op": "ack", "transition_id": tr2["transition_id"], "epoch": tr2["epoch"]})
        store.update(lid, "cutscene", {"token": g1, "op": "ack", "transition_id": tr2["transition_id"], "epoch": tr2["epoch"]})
        now = 25.0
        store.update(lid, "snapshot", {"token": htok})
        store.update(lid, "snapshot", {"token": g1})
        store.expire_idle()
        snap = store.update(lid, "snapshot", {"token": htok})["snapshot"]
        self.assertIsNone(snap["cutscene"]["active"])
        self.assertEqual(snap["act"], 2)
        for p in snap["players"].values():
            self.assertFalse(p["input_locked"])
            self.assertEqual(p["camera_mode"], "gameplay")

    def test_late_join_mid_cutscene_queued_safely_and_released_after_completion(self):
        eng, (p1, p2) = self._new_engine(2, 2)
        tr = eng.cutscene_op(p1, "trigger", boundary_id="A2-EXIT")["transition"]
        tid, ep = tr["transition_id"], tr["epoch"]
        late, queued = eng.add_player("p3", "LateJoin", is_host=False)
        self.assertTrue(queued)
        self.assertEqual(late.queued_for_transition, tid)
        self.assertTrue(late.input_locked)
        self.assertEqual(late.camera_mode, "menu_queued")
        self.assertIn("p3", eng.active_transition.late_join_queued)

        # Queued player cannot trigger or ACK the active transition.
        with self.assertRaises(SyncError) as ctx:
            eng.cutscene_op("p3", "ack", transition_id=tid, epoch=ep)
        self.assertEqual(ctx.exception.code, "not_transition_participant")
        with self.assertRaises(SyncError) as ctx:
            eng.cutscene_op("p3", "trigger", boundary_id="A3-HOUSE")
        self.assertEqual(ctx.exception.code, "not_transition_participant")

        # Complete transition -> p3 auto-released into Act 3 safe spawn with restored controls!
        eng.cutscene_op(p1, "ack", transition_id=tid, epoch=ep)
        eng.cutscene_op(p2, "ack", transition_id=tid, epoch=ep)
        self.assertIsNone(late.queued_for_transition)
        self.assertEqual(late.act, 3)
        self.assertFalse(late.input_locked)
        self.assertEqual(late.camera_mode, "gameplay")
        self.assertEqual(late.audio_state, "normal")

    def test_delayed_client_ack_hits_timeout_fallback_and_stale_callback_rejected(self):
        now = 10.0
        eng, (p1, p2, p3) = self._new_engine(1, 3, clock=lambda: now)
        tr = eng.cutscene_op(p1, "trigger", boundary_id="A1-BASE", timeout_s=5.0)["transition"]
        tid, ep = tr["transition_id"], tr["epoch"]
        eng.cutscene_op(p1, "ack", transition_id=tid, epoch=ep)
        eng.cutscene_op(p2, "ack", transition_id=tid, epoch=ep)
        now = 14.9
        self.assertFalse(eng.check_timeouts())
        now = 15.0
        self.assertTrue(eng.check_timeouts())
        self.assertIsNone(eng.active_transition)
        self.assertEqual(eng.last_completed_transition["status"], "timed_out_fallback")
        self.assertIn("p3", eng.last_completed_transition["fallback_reason"])
        for pid in (p1, p2, p3):
            self.assertFalse(eng.players[pid].input_locked)
            self.assertEqual(eng.players[pid].camera_mode, "gameplay")
            self.assertEqual(eng.players[pid].audio_state, "normal")

        # Delayed ACK from p3 for old transition rejected.
        with self.assertRaises(SyncError) as ctx:
            eng.cutscene_op(p3, "ack", transition_id=tid, epoch=ep)
        self.assertEqual(ctx.exception.code, "no_active_transition")

    def test_duplicate_stale_epoch_wrong_act_and_skip_handling(self):
        eng, (p1, p2, p3) = self._new_engine(1, 3)
        tr1 = eng.cutscene_op(p1, "trigger", boundary_id="A1-INTRO")["transition"]
        tid1, ep1 = tr1["transition_id"], tr1["epoch"]

        # Duplicate ready/ack idempotent.
        r1 = eng.cutscene_op(p1, "ready", transition_id=tid1, epoch=ep1)
        r1_dup = eng.cutscene_op(p1, "ready", transition_id=tid1, epoch=ep1)
        self.assertEqual(r1["outcome"], "recorded")
        self.assertEqual(r1_dup["outcome"], "duplicate")
        self.assertTrue(r1_dup["duplicate"])

        # Wrong transition_id, stale epoch, and wrong act strictly rejected.
        with self.assertRaises(SyncError) as ctx:
            eng.cutscene_op(p2, "ack", transition_id="tr-999-FAKE", epoch=ep1)
        self.assertEqual(ctx.exception.code, "stale_transition_id")
        with self.assertRaises(SyncError) as ctx:
            eng.cutscene_op(p2, "ack", transition_id=tid1, epoch=ep1 - 1)
        self.assertEqual(ctx.exception.code, "invalid_epoch")
        with self.assertRaises(SyncError) as ctx:
            eng.cutscene_op(p2, "ack", transition_id=tid1, epoch=ep1, act=2)
        self.assertEqual(ctx.exception.code, "wrong_world_act")

        # Skip after ACK stays acked (does not downgrade/overwrite acked state).
        eng.cutscene_op(p1, "ack", transition_id=tid1, epoch=ep1)
        rev_before_skip = eng.state_rev
        skip_after_ack = eng.cutscene_op(p1, "skip", transition_id=tid1, epoch=ep1)
        self.assertEqual(skip_after_ack["outcome"], "duplicate")
        self.assertEqual(eng.active_transition.participants[p1], "acked")
        self.assertEqual(eng.state_rev, rev_before_skip)

        # Remaining players skip -> completes cleanly with controls restored.
        eng.cutscene_op(p2, "skip", transition_id=tid1, epoch=ep1)
        done = eng.cutscene_op(p3, "skip", transition_id=tid1, epoch=ep1)
        self.assertEqual(done["outcome"], "completed")
        for pid in (p1, p2, p3):
            self.assertFalse(eng.players[pid].input_locked)
            self.assertEqual(eng.players[pid].camera_mode, "gameplay")
            self.assertEqual(eng.players[pid].audio_state, "normal")

        # Start second transition; callbacks carrying tr1/ep1 must be rejected!
        tr2 = eng.cutscene_op(p1, "trigger", boundary_id="A1-BASE")["transition"]
        with self.assertRaises(SyncError) as ctx:
            eng.cutscene_op(p2, "ack", transition_id=tid1, epoch=tr2["epoch"])
        self.assertEqual(ctx.exception.code, "stale_transition_id")
        with self.assertRaises(SyncError) as ctx:
            eng.cutscene_op(p2, "ack", transition_id=tr2["transition_id"], epoch=ep1)
        self.assertEqual(ctx.exception.code, "invalid_epoch")

    def test_all_participants_disconnect_releases_queued_late_joiner(self):
        eng, (p1,) = self._new_engine(2, 1)
        eng.cutscene_op(p1, "trigger", boundary_id="A2-EXIT")
        late, queued = eng.add_player("p2", "Late", is_host=False)
        self.assertTrue(queued)
        eng.remove_player(p1, reason="disconnect")
        self.assertIsNone(eng.active_transition)
        self.assertIsNone(late.queued_for_transition)
        self.assertFalse(late.input_locked)
        self.assertEqual(late.camera_mode, "gameplay")
        self.assertEqual(late.act, 3)


if __name__ == "__main__":
    unittest.main()
