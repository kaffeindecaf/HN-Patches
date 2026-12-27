"""Tests for cross-player snapshot and trace diffing (trace_diff.py)."""

import copy
import json
from pathlib import Path
import tempfile
import unittest

import sync_engine
import trace_diff


def _make_snapshot() -> dict:
    engine = sync_engine.SyncEngine(lobby_id="lob-test", session_id="sess-test", act=1)
    engine.add_player("p1", "Host", is_host=True, member_gen=1)
    engine.add_player("p2", "Guest1", is_host=False, member_gen=1)
    return engine.snapshot()


class TraceDiffTests(unittest.TestCase):
    def test_identical_snapshots_report_ok(self) -> None:
        host = _make_snapshot()
        guest = copy.deepcopy(host)
        rep = trace_diff.diff_snapshots(host, guest, host_label="host", guest_label="guest1")
        self.assertTrue(rep.ok)
        self.assertEqual(rep.mismatches, [])
        self.assertTrue(rep.same_revision)

    def test_red_key_visibility_split_brain_detected(self) -> None:
        host = _make_snapshot()
        guest = copy.deepcopy(host)
        guest["items"]["item_a1_red_key"]["visible_in_world"] = False
        guest["items"]["item_a1_red_key"]["state"] = "carried"
        guest["items"]["item_a1_red_key"]["owner_player_id"] = "p2"
        rep = trace_diff.diff_snapshots(host, guest, guest_label="guest1")
        self.assertFalse(rep.ok)
        cats = {m.category for m in rep.mismatches}
        self.assertIn("item_visibility_split_brain", cats)
        red = [m for m in rep.mismatches if m.target == "item_a1_red_key"]
        self.assertEqual(len(red), 1)
        self.assertEqual(red[0].severity, "critical")

    def test_world_object_state_mismatch_detected(self) -> None:
        host = _make_snapshot()
        guest = copy.deepcopy(host)
        guest["world_objects"]["door_a1_basement"] = {"state": "open", "locked": False}
        host["world_objects"]["door_a1_basement"] = {"state": "closed", "locked": True}
        rep = trace_diff.diff_snapshots(host, guest)
        self.assertIn("world_object_state_mismatch", {m.category for m in rep.mismatches})

    def test_water_wobble_leak_and_cross_peer_mismatch(self) -> None:
        host = _make_snapshot()
        guest = copy.deepcopy(host)
        guest["players"]["p2"]["in_water"] = False
        guest["players"]["p2"]["water_wobble"] = True
        guest["players"]["p2"]["audio_state"] = "underwater"
        rep = trace_diff.diff_snapshots(host, guest)
        water = [m for m in rep.mismatches if m.category == "water_effect_leak"]
        self.assertGreaterEqual(len(water), 2)

    def test_locker_catch_ability_modifier_cart_and_cutscene_mismatches(self) -> None:
        host = _make_snapshot()
        guest = copy.deepcopy(host)
        guest["players"]["p2"]["locker_id"] = "locker_school_1"
        guest["players"]["p2"]["caught"] = True
        guest["players"]["p2"]["abilities"] = ["double_jump"]
        guest["team_abilities"] = ["double_jump"]
        guest["modifiers"]["speed_multiplier"] = 1.35
        guest["cart"]["items"] = ["cart_apple"]
        guest["epoch"] = host["epoch"] + 1
        guest["hashes"]["items"] = "deadbeefdeadbeef"
        guest["act"] = 2

        rep = trace_diff.diff_snapshots(host, guest)
        cats = {m.category for m in rep.mismatches}
        self.assertIn("locker_occupancy_desync", cats)
        self.assertIn("catch_or_recovery_desync", cats)
        self.assertIn("ability_state_mismatch", cats)
        self.assertIn("neighbor_modifier_mismatch", cats)
        self.assertIn("cart_state_mismatch", cats)
        self.assertIn("cutscene_barrier_desync", cats)
        self.assertIn("subsystem_hash_mismatch", cats)
        self.assertIn("checkpoint_or_act_drift", cats)

    def test_first_divergence_on_ue4ss_jsonl_logs(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            host_log = Path(tmp) / "host_ue4ss.log"
            guest_log = Path(tmp) / "guest_ue4ss.log"
            ev1 = {"session_id": "s1", "state_rev": 1, "transition_id": "t1", "event_id": "e1", "kind": "item_pickup", "outcome": "ok"}
            ev2_h = {"session_id": "s1", "state_rev": 2, "transition_id": "t1", "event_id": "e2", "kind": "item_visibility", "outcome": "hidden"}
            ev2_g = {"session_id": "s1", "state_rev": 2, "transition_id": "t1", "event_id": "e2", "kind": "item_visibility", "outcome": "visible"}
            marker = trace_diff.RETAIL_TRACE_MARKER
            host_log.write_text(f"unrelated noise\n{marker} {json.dumps(ev1)}\n{marker} {json.dumps(ev2_h)}\n", encoding="utf-8")
            guest_log.write_text(f"noise\n{marker} {json.dumps(ev1)}\n{marker} {json.dumps(ev2_g)}\n", encoding="utf-8")

            rep = trace_diff.compare_captures(host_log, [guest_log])
            self.assertFalse(rep.ok)
            self.assertEqual(len(rep.first_divergences), 1)
            self.assertEqual(rep.first_divergences[0].key["event_id"], "e2")
            self.assertEqual(rep.first_divergences[0].reason, "event_payload_mismatch")

    def test_privacy_scrubbing_and_cli_exit_codes(self) -> None:
        host = _make_snapshot()
        guest = copy.deepcopy(host)
        guest["world_objects"]["door_secret"] = "password=hunter2 steam=76561198000000001 ip=192.168.1.42"
        with tempfile.TemporaryDirectory() as tmp:
            hp = Path(tmp) / "host.json"
            gp = Path(tmp) / "guest.json"
            hp.write_text(json.dumps(host), encoding="utf-8")
            gp.write_text(json.dumps(guest), encoding="utf-8")

            self.assertEqual(trace_diff.main(["--host", str(hp), "--guest", str(hp), "--text"]), 0)
            self.assertEqual(trace_diff.main(["--host", str(hp), "--guest", str(gp), "--json"]), 1)

            rep = trace_diff.compare_captures(hp, [gp])
            dumped = json.dumps(rep.to_dict())
            self.assertNotIn("hunter2", dumped)
            self.assertNotIn("76561198000000001", dumped)
            self.assertNotIn("192.168.1.42", dumped)

    def test_sync_capture_compares_same_object_revision_without_collapsing_history(self) -> None:
        trace_id = "ab12cd34ef56ab12cd34ef56"
        common = dict(sync_schema=1, trace_id=trace_id, epoch=1, obj_id="Act1_Main:FrontDoor")
        with tempfile.TemporaryDirectory() as tmp:
            host = Path(tmp) / "host.log"
            guest = Path(tmp) / "guest.log"

            def write(path, records):
                path.write_text("".join(f"[SYNC] {json.dumps(r)}\n" for r in records), encoding="utf-8")

            def wrote(rev, state):
                return dict(common, side="py", event="observe_mutate",
                            extra=dict(object_rev=rev, expected={"s": state}))

            def read(rev, state):
                return dict(common, side="lua", event="actor_readback", rev=rev,
                            after={"s": state}, outcome="applied")
            write(host, [wrote(2, 0), wrote(3, 2)])
            write(guest, [read(2, 2), read(3, 2)])
            report = trace_diff.compare_captures(host, [guest])
            self.assertFalse(report.ok)
            self.assertEqual(report.sync_coverage["guest"]["paired_object_revisions"], 2)
            self.assertEqual(report.mismatches[0].state_rev_guest, 2)

            write(guest, [read(2, 0), read(3, 2)])
            self.assertTrue(trace_diff.compare_captures(host, [guest]).ok)
            write(guest, [dict(common, side="py", event="session_join", trace_id="0" * 24)])
            report = trace_diff.compare_captures(host, [guest])
            self.assertFalse(report.ok)
            self.assertEqual(report.mismatches[0].category, "capture_incomplete")

    def test_plain_game_logs_cannot_pass_as_a_trace(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            game_log = Path(tmp) / "UE4SS.log"
            game_log.write_text("Game loaded.\n", encoding="utf-8")
            report = trace_diff.compare_captures(game_log, [game_log])
            self.assertFalse(report.ok)
            self.assertEqual(report.mismatches[0].category, "capture_incomplete")


if __name__ == "__main__":
    unittest.main()
