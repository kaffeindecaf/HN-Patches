"""Headless controller tests and desktop UI tests for Kaffeins Patches client."""

from copy import deepcopy
import threading
import time
import tkinter as tk
import unittest
from unittest.mock import patch

import app
from app import (
    ClientController,
    LobbyClient,
    LobbyRequestError,
    _try_default_hash_verifier,
    describe_error,
    parse_address,
    scrub_trace_value,
)
from server import create_server
from sync_engine import SyncEngine


def _make_engine_snapshot():
    engine = SyncEngine(session_id="sess_1", lobby_id="lob1", act=1)
    host, _ = engine.add_player("p_host", "Host", is_host=True)
    guest, _ = engine.add_player("p_guest", "Guest", is_host=False)
    third, _ = engine.add_player("p_third", "Third", is_host=False)
    return engine, host, guest, third


class HeadlessClientTests(unittest.TestCase):
    def test_parse_address_valid_and_invalid(self):
        self.assertEqual(parse_address("127.0.0.1:8765"), ("127.0.0.1", 8765))
        self.assertEqual(parse_address("http://127.0.0.1:9000"), ("127.0.0.1", 9000))
        self.assertEqual(parse_address("localhost"), ("localhost", 8765))
        self.assertEqual(parse_address("[::1]:8765"), ("::1", 8765))
        for bad in (
            "",
            "   ",
            "https://127.0.0.1:8765",
            "user:pass@127.0.0.1:8765",
            "127.0.0.1:8765/api",
            "127.0.0.1:8765?x=1",
            "127.0.0.1:99999",
            "127.0.0.1:notaport",
            "127.0.0.1:8765 extra",
        ):
            with self.assertRaises(ValueError, msg=bad):
                parse_address(bad)

    def test_describe_error_codes_and_firewall_hints(self):
        code, msg, retry = describe_error(LobbyRequestError(403, "bad", code="wrong_password"))
        self.assertEqual(code, "wrong_password")
        self.assertIn("password", msg.lower())
        self.assertTrue(retry)

        code, msg, retry = describe_error(
            LobbyRequestError(
                409,
                "mismatch",
                code="build_mismatch",
                details={"host_build": "4340169", "client_build": "9999999"},
            )
        )
        self.assertEqual(code, "build_mismatch")
        self.assertIn("4340169", msg)
        self.assertIn("9999999", msg)
        self.assertFalse(retry)

        code, msg, retry = describe_error(LobbyRequestError(403, "denied", code="friends_only_denied"))
        self.assertEqual(code, "friends_only_denied")
        self.assertFalse(retry)

        code, msg, retry = describe_error(TimeoutError("timed out"))
        self.assertEqual(code, "timeout")
        self.assertIn("firewall", msg.lower())
        self.assertTrue(retry)

        code, msg, retry = describe_error(ConnectionRefusedError("refused"))
        self.assertEqual(code, "connection_refused")
        self.assertIn("firewall", msg.lower())
        self.assertTrue(retry)

    def test_scrub_trace_removes_secrets_and_non_finite_floats(self):
        raw = {
            "kind": "login",
            "password": "my-secret-password",
            "token": "tok_abc123",
            "password_hash": "deadbeef",
            "state_hash": "0123456789abcdef",
            "note": "wrong_password=TOP_SECRET access_token=TOK999",
            "nan_val": float("nan"),
            "inf_val": float("inf"),
        }
        cleaned = scrub_trace_value(raw)
        self.assertNotIn("password", cleaned)
        self.assertNotIn("token", cleaned)
        self.assertNotIn("password_hash", cleaned)
        self.assertEqual(cleaned["state_hash"], "0123456789abcdef")
        self.assertNotIn("TOP_SECRET", cleaned["note"])
        self.assertNotIn("TOK999", cleaned["note"])
        self.assertIsNone(cleaned["nan_val"])
        self.assertIsNone(cleaned["inf_val"])

    def test_sync_engine_hash_verifier_accepts_clean_and_rejects_tampered(self):
        engine, host, guest, _ = _make_engine_snapshot()
        snap = engine.snapshot()
        ok, reason = _try_default_hash_verifier(snap)
        self.assertTrue(ok, reason)

        # Simulate a stale/tampered Act 1 Red Key visibility divergence.
        tampered = deepcopy(snap)
        tampered["items"]["item_a1_red_key"]["visible"] = False
        ok, reason = _try_default_hash_verifier(tampered)
        self.assertFalse(ok)
        self.assertIn("hash mismatch", reason)

        # Also test mutation via SyncEngine (pickup -> new rev & hash).
        engine.item_op(host.player_id, "pickup", "item_a1_red_key")
        snap2 = engine.snapshot()
        ok, reason = _try_default_hash_verifier(snap2)
        self.assertTrue(ok, reason)
        self.assertNotEqual(snap["state_hash"], snap2["state_hash"])

    def test_monotonic_rev_guard_drops_stale_snapshots_and_resyncs_on_hash_mismatch(self):
        engine, host, guest, _ = _make_engine_snapshot()
        snap_v0 = engine.snapshot()
        engine.item_op(host.player_id, "pickup", "item_a1_red_key")
        snap_v1 = engine.snapshot()

        calls = []

        def fake_transport(addr, route, payload, **kwargs):
            calls.append((route, payload))
            if route.endswith("/snapshot"):
                return {"snapshot": deepcopy(snap_v1)}
            return {"lobby": None}

        ctrl = ClientController("127.0.0.1:8765", "Guest", transport=fake_transport, async_mode=False)
        ctrl.token = "tok"
        ctrl.current_id = "lob1"
        ctrl.session_id = snap_v1["session_id"]
        ctrl.player_id = guest.player_id

        # Apply newer rev first.
        self.assertTrue(ctrl.apply_snapshot(snap_v1, source="test"))
        self.assertEqual(ctrl.state_rev, snap_v1["state_rev"])
        self.assertEqual(ctrl.local_items["item_a1_red_key"]["state"], "carried")

        # Older snapshot must be rejected!
        self.assertFalse(ctrl.apply_snapshot(snap_v0, source="late_packet"))
        self.assertEqual(ctrl.stale_dropped_count, 1)
        self.assertEqual(ctrl.state_rev, snap_v1["state_rev"])
        self.assertEqual(ctrl.local_items["item_a1_red_key"]["state"], "carried")

        # Corrupted snapshot hash must be rejected and trigger resync flag.
        bad = deepcopy(snap_v1)
        bad["state_rev"] = snap_v1["state_rev"] + 1
        bad["items"]["item_a1_red_key"]["state"] = "world"
        self.assertFalse(ctrl.apply_snapshot(bad, source="corrupt"))
        self.assertEqual(ctrl.mismatch_count, 1)
        self.assertTrue(ctrl.pending_full_resync)
        self.assertEqual(ctrl.sync_status, "mismatch")

        # Tick triggers automatic full-snapshot resync and heals state.
        ctrl.tick()
        self.assertTrue(any(r.endswith("/snapshot") for r, _ in calls))
        self.assertEqual(ctrl.sync_status, "synced")
        self.assertFalse(ctrl.pending_full_resync)
        self.assertEqual(ctrl.local_items["item_a1_red_key"]["state"], "carried")

    def test_delta_gap_and_noop_drift_trigger_full_resync(self):
        engine, host, guest, _ = _make_engine_snapshot()
        snap0 = engine.snapshot()
        engine.item_op(host.player_id, "pickup", "item_a1_red_key")
        engine.water_op(guest.player_id, "enter", water_zone="act2_pool")
        snap2 = engine.snapshot()

        calls = []

        def fake_transport(addr, route, payload, **kwargs):
            calls.append(route)
            if route.endswith("/snapshot"):
                return {"snapshot": deepcopy(snap2)}
            return {"ok": True}

        ctrl = ClientController("127.0.0.1:8765", "Guest", transport=fake_transport, async_mode=False)
        ctrl.token = "tok"
        ctrl.current_id = "lob1"
        ctrl.session_id = snap0["session_id"]
        ctrl.player_id = guest.player_id
        ctrl.apply_snapshot(snap0)

        # Delta starting at rev gap triggers mismatch + auto full snapshot.
        ctrl.apply_sync_response({
            "mode": "delta",
            "state_rev": snap2["state_rev"],
            "state_hash": snap2["state_hash"],
            "events": [{"rev": snap0["state_rev"] + 5, "kind": "item_pickup"}],
        })
        self.assertEqual(ctrl.mismatch_count, 1)
        self.assertEqual(ctrl.state_rev, snap2["state_rev"])
        self.assertTrue(calls[-1].endswith("/snapshot"))

        # Noop with mismatched hash triggers auto full snapshot.
        calls.clear()
        ctrl.apply_sync_response({
            "mode": "noop",
            "state_rev": snap2["state_rev"],
            "state_hash": "deadbeefdeadbeef",
        })
        self.assertEqual(ctrl.mismatch_count, 2)
        self.assertTrue(calls[-1].endswith("/snapshot"))

    def test_local_item_drift_detector_auto_resyncs(self):
        engine, host, guest, _ = _make_engine_snapshot()
        engine.item_op(host.player_id, "pickup", "item_a1_red_key")
        snap = engine.snapshot()
        calls = []

        def fake_transport(addr, route, payload, **kwargs):
            calls.append(route)
            return {"snapshot": deepcopy(snap)}

        ctrl = ClientController("127.0.0.1:8765", "Guest", transport=fake_transport, async_mode=False)
        ctrl.token = "tok"
        ctrl.current_id = "lob1"
        ctrl.session_id = snap["session_id"]
        ctrl.player_id = guest.player_id
        ctrl.apply_snapshot(snap)

        # Simulate stale client UI cache still showing Red Key in world.
        stale = dict(ctrl.local_items["item_a1_red_key"])
        stale["state"] = "world"
        stale["owner_player_id"] = None
        ctrl.force_local_item_tamper_for_check("item_a1_red_key", stale)

        self.assertFalse(ctrl.verify_local_items_against_snapshot())
        self.assertEqual(ctrl.mismatch_count, 1)
        self.assertTrue(calls[-1].endswith("/snapshot"))
        self.assertEqual(ctrl.local_items["item_a1_red_key"]["state"], "carried")

    def test_force_death_idempotency_and_retry_reuses_request_id(self):
        sent_ids = []
        mode = {"behavior": "timeout"}

        def fake_transport(addr, route, payload, **kwargs):
            sent_ids.append(payload["request_id"])
            if mode["behavior"] == "timeout":
                raise TimeoutError("drop")
            return {"ok": True, "status": "started", "ticket": {"serial": 1}}

        ctrl = ClientController("127.0.0.1:8765", "Guest", transport=fake_transport, async_mode=False)
        ctrl.token = "tok"
        ctrl.current_id = "lob1"
        ctrl.player_id = "p_guest"

        # First call times out -> keeps request_id=1 pending.
        ctrl.request_force_death()
        self.assertEqual(sent_ids, [1])

        # Retry after timeout MUST replay request_id=1.
        mode["behavior"] = "ok"
        ctrl.request_force_death(retry_pending=True)
        self.assertEqual(sent_ids, [1, 1])
        self.assertEqual(ctrl.last_force_death_outcome["status"], "started")

        # Next fresh Force Death gets request_id=2.
        ctrl.request_force_death()
        self.assertEqual(sent_ids, [1, 1, 2])

    def test_stale_browse_from_old_address_discarded_and_enter_binds_submitted_addr(self):
        gate = threading.Event()
        release = threading.Event()

        def slow_transport(addr, route, payload, **kwargs):
            if addr == "127.0.0.1:9001" and route == "lobbies":
                gate.set()
                release.wait(2)
                return {"lobbies": [{"id": "old", "name": "Old Server"}]}
            return {
                "token": "tok1",
                "player_id": "p1",
                "member_gen": 1,
                "is_host": True,
                "session_id": "s1",
                "lobby": {"id": "new1", "name": "Room", "act": 1, "capacity": 4, "members": []},
            }

        ctrl = ClientController("127.0.0.1:9001", "Host", transport=slow_transport, async_mode=True)
        ctrl.refresh_lobbies()
        self.assertTrue(gate.wait(1))
        # Switch address while old browse is still running.
        ctrl.set_address("127.0.0.1:9002")
        release.set()
        time.sleep(0.1)
        ctrl.drain_events()
        self.assertNotIn("old", ctrl.available)

        # Verify join/create binds current_address to submitted address, not mutated address.
        ctrl.create_lobby(name="Room", act=1, visibility="open")
        ctrl.address = "127.0.0.1:9999"
        deadline = time.monotonic() + 2
        while not ctrl.joined and time.monotonic() < deadline:
            ctrl.drain_events()
            time.sleep(0.01)
        self.assertTrue(ctrl.joined)
        self.assertEqual(ctrl.current_address, "127.0.0.1:9002")

    def test_offline_leave_and_non_reconnect_403_clear_dead_session(self):
        def expired_transport(addr, route, payload, **kwargs):
            raise LobbyRequestError(403, "Expired", code="invalid_membership")

        ctrl = ClientController("127.0.0.1:8765", "Guest", transport=expired_transport, async_mode=False)
        ctrl.token = "tok"
        ctrl.current_id = "lob1"
        ctrl.player_id = "p2"
        ctrl.item_op("pickup", "item_a1_red_key")
        self.assertFalse(ctrl.joined)
        self.assertEqual(ctrl.last_error["code"], "invalid_membership")

        def offline_transport(addr, route, payload, **kwargs):
            raise ConnectionRefusedError("offline")

        ctrl2 = ClientController("127.0.0.1:8765", "Guest", transport=offline_transport, async_mode=False)
        ctrl2.token = "tok"
        ctrl2.current_id = "lob1"
        ctrl2.leave_lobby()
        self.assertFalse(ctrl2.joined)
        self.assertIn("unreachable", ctrl2.status_message.lower())

    def test_self_member_matches_by_player_id_not_display_name(self):
        ctrl = ClientController("127.0.0.1:8765", "  alice  ", async_mode=False)
        ctrl.player_id = "p_42"
        ctrl.current_player = "DifferentDisplay"
        ctrl.current_lobby = {
            "id": "lob1",
            "members": [
                {"player_id": "p_1", "name": "Host", "host": True, "ready": False},
                {"player_id": "p_42", "name": "Alice", "host": False, "ready": True},
            ],
        }
        me = ctrl.self_member()
        self.assertIsNotNone(me)
        self.assertEqual(me["player_id"], "p_42")
        self.assertTrue(me["ready"])

    def test_conflict_error_applies_authoritative_snapshot(self):
        engine, host, guest, _ = _make_engine_snapshot()
        engine.item_op(host.player_id, "pickup", "item_a1_red_key")
        winner_snap = engine.snapshot()

        def conflict_transport(addr, route, payload, **kwargs):
            raise LobbyRequestError(
                409,
                "Already carried by Host.",
                code="conflict_item_taken",
                snapshot=winner_snap,
            )

        ctrl = ClientController("127.0.0.1:8765", "Guest", transport=conflict_transport, async_mode=False)
        ctrl.token = "tok"
        ctrl.current_id = "lob1"
        ctrl.session_id = winner_snap["session_id"]
        ctrl.player_id = guest.player_id
        ctrl.item_op("pickup", "item_a1_red_key")

        # Client immediately synced to winner's snapshot instead of showing stale key!
        self.assertEqual(ctrl.local_items["item_a1_red_key"]["owner_player_id"], host.player_id)
        self.assertEqual(ctrl.local_items["item_a1_red_key"]["state"], "carried")
        self.assertIn("Item conflict", ctrl.last_conflict_message)

    def test_session_enter_clears_prior_lobby_state(self):
        engine, host, guest, _ = _make_engine_snapshot()
        engine.item_op(host.player_id, "pickup", "item_a1_red_key")
        old_snap = engine.snapshot()

        def transport(addr, route, payload, **kwargs):
            return {
                "token": "tok_new",
                "player_id": "p_new",
                "member_gen": 1,
                "is_host": True,
                "session_id": "new_sess",
                "lobby": {"id": "lob_new", "name": "Fresh", "act": 2, "capacity": 4, "members": []},
            }

        ctrl = ClientController("127.0.0.1:8765", "Host", transport=transport, async_mode=False)
        ctrl.token = "tok_old"
        ctrl.current_id = "lob1"
        ctrl.session_id = old_snap["session_id"]
        ctrl.player_id = guest.player_id
        ctrl.apply_snapshot(old_snap)
        ctrl.server_trace_events = [{"kind": "old"}]
        ctrl.pending_full_resync = True
        ctrl.last_mismatch_reason = "old_mismatch"

        ctrl.create_lobby(name="Fresh", act=2, visibility="open")
        self.assertEqual(ctrl.session_id, "new_sess")
        self.assertIsNone(ctrl.snapshot)
        self.assertEqual(ctrl.local_items, {})
        self.assertEqual(ctrl.server_trace_events, [])
        self.assertFalse(ctrl.pending_full_resync)
        self.assertIsNone(ctrl.last_mismatch_reason)

    def test_reconnect_prefers_snapshot_over_sync_without_extra_resync(self):
        engine, host, guest, _ = _make_engine_snapshot()
        snap = engine.snapshot()
        calls = []

        def transport(addr, route, payload, **kwargs):
            calls.append(route)
            if route.endswith("/reconnect"):
                return {
                    "token": "tok",
                    "player_id": guest.player_id,
                    "member_gen": 1,
                    "session_id": snap["session_id"],
                    "snapshot": deepcopy(snap),
                    "sync": {
                        "mode": "delta",
                        "state_rev": snap["state_rev"] + 5,
                        "state_hash": "deadbeef",
                        "events": [{"rev": snap["state_rev"] + 5, "kind": "item_pickup"}],
                    },
                }
            return {"snapshot": deepcopy(snap)}

        ctrl = ClientController("127.0.0.1:8765", "Guest", transport=transport, async_mode=False)
        ctrl.token = "tok"
        ctrl.current_id = "lob1"
        ctrl.session_id = snap["session_id"]
        ctrl.player_id = guest.player_id
        ctrl.poll_session(force_reconnect=True)
        self.assertEqual(calls, ["lobbies/lob1/reconnect"])
        self.assertEqual(ctrl.mismatch_count, 0)
        self.assertEqual(ctrl.sync_status, "synced")

    def test_force_death_keeps_pending_id_on_500_and_429_and_advances_from_snapshot(self):
        sent = []
        mode = {"err": LobbyRequestError(500, "boom", code="server_error")}

        def transport(addr, route, payload, **kwargs):
            sent.append(payload["request_id"])
            if mode["err"] is not None:
                raise mode["err"]
            return {"ok": True, "status": "started"}

        ctrl = ClientController("127.0.0.1:8765", "Guest", transport=transport, async_mode=False)
        ctrl.token = "tok"
        ctrl.current_id = "lob1"
        ctrl.player_id = "p_guest"

        ctrl.request_force_death()
        self.assertEqual(sent, [1])
        self.assertEqual(ctrl._pending_force_death_id, 1)

        mode["err"] = LobbyRequestError(429, "slow down", code="rate_limited")
        ctrl.request_force_death()
        self.assertEqual(sent, [1, 1])
        self.assertEqual(ctrl._pending_force_death_id, 1)

        # If server snapshot confirms latest_request >= pending, clear & advance.
        ctrl.apply_snapshot({
            "session_id": "s1",
            "state_rev": 2,
            "recovery": {"players": {"p_guest": {"latest_request": 1}}},
        })
        self.assertIsNone(ctrl._pending_force_death_id)
        mode["err"] = None
        ctrl.request_force_death()
        self.assertEqual(sent, [1, 1, 2])

    def test_request_full_snapshot_cancels_superseded_poll(self):
        gate = threading.Event()
        release = threading.Event()

        def transport(addr, route, payload, **kwargs):
            if route.endswith("/sync"):
                gate.set()
                release.wait(2)
                return {"mode": "noop", "state_rev": 0, "state_hash": "old"}
            return {"lobby": None}

        ctrl = ClientController("127.0.0.1:8765", "Guest", transport=transport, async_mode=True)
        ctrl.token = "tok"
        ctrl.current_id = "lob1"
        ctrl.state_rev = 0
        ctrl.poll_session()
        self.assertTrue(gate.wait(1))
        old_req = ctrl.inflight["poll"]
        ctrl.request_full_snapshot(reason="manual")
        self.assertTrue(old_req.cancel_event.is_set())
        release.set()

    def test_late_noop_and_delta_cannot_overwrite_newer_lobby(self):
        engine, host, _, _ = _make_engine_snapshot()
        old = engine.snapshot()
        engine.item_op(host.player_id, "pickup", "item_a1_red_key")
        latest = engine.snapshot()
        ctrl = ClientController(async_mode=False)
        lobby = {"id": "lob1", "checkpoint": "new"}
        self.assertTrue(ctrl.apply_snapshot(latest, lobby=lobby))

        for mode in ("noop", "delta"):
            ctrl.apply_sync_response({
                "mode": mode,
                "state_rev": old["state_rev"],
                "state_hash": old["state_hash"],
                "lobby": {"id": "lob1", "checkpoint": "old"},
                "events": [{"rev": old["state_rev"], "kind": "old"}],
            })

        self.assertEqual(ctrl.stale_dropped_count, 2)
        self.assertEqual(ctrl.mismatch_count, 0)
        self.assertEqual(list(ctrl.delta_events), [])
        self.assertFalse(ctrl.pending_full_resync)
        self.assertEqual(ctrl.current_lobby, lobby)

    def test_failed_resync_observes_backoff_then_reconnects(self):
        engine, _, guest, _ = _make_engine_snapshot()
        snapshot = engine.snapshot()
        attempted = []
        now = [100.0]

        def transport(_address, route, _payload):
            attempted.append(route)
            if route.endswith("/snapshot"):
                raise TimeoutError("Timed out.")
            return {"snapshot": snapshot}

        ctrl = ClientController(transport=transport, clock=lambda: now[0], async_mode=False)
        ctrl.current_id = "lob1"
        ctrl.token = "tok"
        ctrl.player_id = guest.player_id
        ctrl.apply_snapshot(snapshot)
        ctrl.pending_full_resync = True
        ctrl.tick()
        self.assertEqual(ctrl.sync_status, "offline")
        ctrl.tick()
        self.assertEqual(attempted, ["lobbies/lob1/snapshot"])
        now[0] = ctrl.next_poll_at
        ctrl.tick()
        self.assertEqual(attempted, ["lobbies/lob1/snapshot", "lobbies/lob1/reconnect"])
        self.assertFalse(ctrl.pending_full_resync)
        self.assertEqual(ctrl.reconnect_attempts, 0)
        self.assertEqual(ctrl.sync_status, "synced")

    def test_unrelated_reconnect_reply_cannot_replace_session_identity(self):
        engine, _, guest, _ = _make_engine_snapshot()
        snapshot = engine.snapshot()
        unrelated = SyncEngine(session_id="unrelated", lobby_id="another", act=1).snapshot()

        def transport(_address, _route, _payload):
            return {"snapshot": unrelated, "session_id": "unrelated", "player_id": "other"}

        ctrl = ClientController(transport=transport, async_mode=False)
        ctrl.current_id = "lob1"
        ctrl.token = "tok"
        ctrl.player_id = guest.player_id
        ctrl.apply_snapshot(snapshot)
        ctrl.poll_session(force_reconnect=True)

        self.assertEqual(ctrl.session_id, snapshot["session_id"])
        self.assertEqual(ctrl.player_id, guest.player_id)
        self.assertEqual(ctrl.snapshot, snapshot)
        self.assertEqual(ctrl.sync_status, "offline")
        self.assertTrue(ctrl.reconnect_paused)
        self.assertEqual(ctrl.last_error["code"], "reconnect_identity_mismatch")

    def test_hash_verifier_rejects_malformed_snapshot_structure(self):
        engine, _, _, _ = _make_engine_snapshot()
        bad = deepcopy(engine.snapshot())
        bad["items"] = ["not", "a", "dict"]
        ok, reason = _try_default_hash_verifier(bad)
        self.assertFalse(ok)
        self.assertIn("verification error", reason)

    def test_lobby_not_found_clears_session_on_action_route(self):
        def transport(addr, route, payload, **kwargs):
            raise LobbyRequestError(404, "Closed", code="lobby_not_found")

        ctrl = ClientController("127.0.0.1:8765", "Guest", transport=transport, async_mode=False)
        ctrl.token = "tok"
        ctrl.current_id = "lob1"
        ctrl.player_id = "p2"
        ctrl.item_op("pickup", "item_a1_red_key")
        self.assertFalse(ctrl.joined)
        self.assertEqual(ctrl.last_error["code"], "lobby_not_found")


class DesktopLobbyTests(unittest.TestCase):
    def setUp(self):
        try:
            self.root = tk.Tk()
        except tk.TclError as error:
            self.skipTest(f"Tk display unavailable: {error}")
        self.root.withdraw()
        self.addCleanup(self.root.destroy)
        self.server = create_server("127.0.0.1", 0)
        self.addCleanup(self.server.server_close)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.addCleanup(self.server.shutdown)
        self.address = f"127.0.0.1:{self.server.server_port}"

    def client(self, name):
        window = tk.Toplevel(self.root)
        window.withdraw()
        return LobbyClient(window, self.address, name)

    def wait_for(self, condition):
        deadline = time.monotonic() + 6
        while not condition():
            self.root.update()
            self.assertLess(time.monotonic(), deadline, "The desktop client did not update.")
            time.sleep(0.01)

    def test_create_join_start_late_join_and_guest_leave(self):
        host = self.client("Host")
        guest = self.client("Guest")
        late = self.client("Late")
        self.wait_for(lambda: not any(c.busy for c in (host, guest, late)))
        host.act.set("2")
        host.create_button.invoke()
        self.wait_for(lambda: host.token is not None)
        self.wait_for(lambda: "Act 2" in host.session.get())

        guest.refresh()
        self.wait_for(lambda: host.current_id in guest.available)
        guest.listing.selection_set(host.current_id)
        guest.update_buttons()
        guest.join_button.invoke()
        self.wait_for(lambda: guest.token is not None)
        guest.ready_button.invoke()
        self.wait_for(lambda: not guest.busy)
        host.refresh()
        self.wait_for(lambda: not host.start_button.instate(["disabled"]))
        host.start_button.invoke()
        self.wait_for(lambda: host.current_lobby["started"])
        host.post("checkpoint", checkpoint="Act 2 basement exit")
        self.wait_for(lambda: "Act 2 basement exit" in host.session.get())

        late.refresh()
        self.wait_for(lambda: host.current_id in late.available)
        late.listing.selection_set(host.current_id)
        late.update_buttons()
        late.join_button.invoke()
        self.wait_for(lambda: late.token is not None)
        self.wait_for(lambda: "Act 2 basement exit" in late.session.get())

        guest.leave_button.invoke()
        self.wait_for(lambda: guest.token is None)
        host.refresh()
        self.wait_for(lambda: host.current_lobby["players"] == 2 and not host.busy)
        host.leave_button.invoke()
        self.wait_for(lambda: host.token is None)
        late.refresh()
        self.wait_for(lambda: late.token is None)

    def test_guest_reconnects_after_temporary_connection_failure(self):
        host = self.client("Host")
        guest = self.client("Guest")
        self.wait_for(lambda: not host.busy and not guest.busy)
        host.create_button.invoke()
        self.wait_for(lambda: host.token is not None)
        guest.refresh()
        self.wait_for(lambda: host.current_id in guest.available)
        guest.listing.selection_set(host.current_id)
        guest.update_buttons()
        guest.join_button.invoke()
        self.wait_for(lambda: guest.token is not None)

        token = guest.token
        with patch("app.request", side_effect=ConnectionError("Temporary test disconnect")):
            guest.refresh()
            self.wait_for(lambda: guest.status.get().startswith("Connection interrupted"))
            self.assertEqual(guest.token, token)

        self.wait_for(lambda: guest.status.get() == "Connected to lobby service.")
        self.assertEqual(guest.token, token)
        self.assertEqual(guest.current_lobby["players"], 2)

    def test_password_cleared_on_submit_failure_and_address_change(self):
        client = self.client("Host")
        self.wait_for(lambda: not client.busy)
        client.access.set("Password only")
        client.password.set("SuperSecret123")
        client.update_buttons()
        with patch("app.request", side_effect=ConnectionRefusedError("down")):
            client.create_button.invoke()
            self.assertEqual(client.password.get(), "")
        client.password.set("AnotherSecret")
        client.address.set("127.0.0.1:9998")
        self.assertEqual(client.password.get(), "")

    def test_nplayer_snapshot_rendering_water_isolation_cart_and_finale(self):
        engine, host_p, guest_p, third_p = _make_engine_snapshot()
        engine.water_op(guest_p.player_id, "enter", water_zone="act2_pool")
        engine.cart_op(host_p.player_id, "add", item_id="cart_milk")
        engine.item_op(third_p.player_id, "pickup", "item_a1_red_key")
        snap = engine.snapshot()

        client = self.client("Guest")
        self.wait_for(lambda: not client.busy)
        client.controller.token = "tok"
        client.controller.current_id = "lob1"
        client.controller.player_id = guest_p.player_id
        client.controller.session_id = snap["session_id"]
        client.controller.current_lobby = {
            "id": "lob1",
            "name": "Test House",
            "act": 1,
            "capacity": 4,
            "started": True,
            "checkpoint": None,
            "members": [
                {"player_id": host_p.player_id, "name": "Host", "host": True, "ready": False},
                {"player_id": guest_p.player_id, "name": "Guest", "host": False, "ready": True},
                {"player_id": third_p.player_id, "name": "Third", "host": False, "ready": True},
            ],
        }
        self.assertTrue(client.controller.apply_snapshot(snap))
        client._render_session()

        # Verify strictly per-player water wobble indicator across 3 players.
        water_by_name = {}
        for iid in client.roster_tree.get_children():
            vals = client.roster_tree.item(iid, "values")
            water_by_name[vals[0]] = vals[5]
        self.assertEqual(water_by_name["Host"], "dry")
        self.assertEqual(water_by_name["Guest"], "WOBBLE")
        self.assertEqual(water_by_name["Third"], "dry")

        # Verify authoritative cart dict rendering & Act 1 Red Key display (including real item revision).
        self.assertIn("cart_milk", client.cart_summary.get())
        red_key_vals = client.items_tree.item("item_a1_red_key", "values")
        self.assertEqual(red_key_vals[3], "carried")
        self.assertEqual(red_key_vals[4], "Third")
        self.assertEqual(int(red_key_vals[7]), snap["items"]["item_a1_red_key"]["revision"])
        self.assertGreater(int(red_key_vals[7]), 0)
        self.assertIn("Finale-1 hits: 0/3", client.finale_summary.get())
        # Verify Finale-1 device default & default_catalog match canonical campaign_data.
        from campaign_data import WORLD_OBJECT_SPECS, catalog_summary

        self.assertEqual(client.finale_device.get(), "device_finale_umbrella_launcher")
        self.assertEqual(WORLD_OBJECT_SPECS[client.finale_device.get()].kind, "finale_device")
        self.assertEqual(app.default_catalog(), catalog_summary())
        # Prevent periodic poll from hitting real server with fake token.
        client.controller.close()

    def test_close_waits_for_inflight_leave_past_single_tick(self):
        gate = threading.Event()
        release = threading.Event()
        leave_done = threading.Event()

        def slow_leave(addr, route, payload, **kwargs):
            if route.endswith("/leave"):
                gate.set()
                release.wait(1)
                leave_done.set()
                return {"lobby": None}
            return {"lobbies": []}

        client = self.client("Host")
        self.wait_for(lambda: not client.busy)
        client.controller._transport = slow_leave
        client.controller.token = "tok"
        client.controller.current_id = "lob1"
        client.close()
        self.assertTrue(gate.wait(1))
        # Calling tick while leave is still in-flight must NOT destroy the window prematurely.
        client.tick()
        self.assertTrue(client.root.winfo_exists())
        release.set()
        self.assertTrue(leave_done.wait(1))
        self.wait_for(lambda: not client.root.winfo_exists())


class LiveServerV2ClientTests(unittest.TestCase):
    """Exercise ClientController end-to-end against the real v2 loopback HTTP server."""

    def setUp(self):
        self.server = create_server("127.0.0.1", 0)
        self.addCleanup(self.server.server_close)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.addCleanup(self.server.shutdown)
        self.address = f"127.0.0.1:{self.server.server_port}"

    def make_ctrl(self, name, steam_id=""):
        return ClientController(self.address, name, steam_id=steam_id, async_mode=False)

    def test_four_player_sync_conflicts_cutscene_water_cart_modifiers_recovery_and_trace(self):
        host = self.make_ctrl("Host", steam_id="steam_host")
        guest = self.make_ctrl("Guest", steam_id="steam_guest")
        third = self.make_ctrl("Third", steam_id="steam_third")
        fourth = self.make_ctrl("Fourth", steam_id="steam_fourth")

        host.load_catalog()
        self.assertEqual(len(host.catalog["boundaries"]), 15)

        # Host creates Act 1 room with Second Neighbor enabled.
        host.create_lobby(
            name="Coop Run",
            act=1,
            visibility="open",
            capacity=4,
            region="na-east",
            modifiers={"speed_preset": "faster", "speed_multiplier": 1.35, "second_neighbor_enabled": True},
        )
        self.assertTrue(host.joined)
        self.assertTrue(host.is_host)
        lid = host.current_id

        # Browser filter matches na-east + search query; incompatible build fails join.
        guest.set_filters(region="na-east", q="Coop", act="1", compatible_only=True)
        guest.refresh_lobbies()
        self.assertIn(lid, guest.available)
        self.assertTrue(guest.available[lid]["modifiers"]["second_neighbor_enabled"])

        bad_build = self.make_ctrl("BadBuild")
        bad_build.steam_build_id = "0000000"
        bad_build.join_lobby(lid)
        self.assertFalse(bad_build.joined)
        self.assertEqual(bad_build.last_error["code"], "build_mismatch")

        # Guest & Third join, ready up, Host starts.
        guest.join_lobby(lid)
        third.join_lobby(lid)
        self.assertTrue(guest.joined and third.joined)
        guest.set_ready(True)
        third.set_ready(True)
        host.poll_session(force_reconnect=True)
        self.assertTrue(host.can_start())
        host.start_session()
        self.assertTrue(host.current_lobby["started"])

        # Act 1 Red Key pickup conflict: Guest grabs, Third attempts stale grab -> immediately synced to Guest!
        guest.poll_session(force_reconnect=True)
        third.poll_session(force_reconnect=True)
        guest.item_op("pickup", "item_a1_red_key")
        self.assertEqual(guest.local_items["item_a1_red_key"]["owner_player_id"], guest.player_id)
        # Stale expected_rev fails with stale_item_revision + authoritative snapshot!
        third.item_op("pickup", "item_a1_red_key")
        self.assertEqual(third.last_error["code"], "stale_item_revision")
        self.assertEqual(third.local_items["item_a1_red_key"]["owner_player_id"], guest.player_id)
        self.assertEqual(third.local_items["item_a1_red_key"]["state"], "carried")
        # Retrying with current synced revision yields conflict_item_taken!
        third.item_op("pickup", "item_a1_red_key")
        self.assertEqual(third.last_error["code"], "conflict_item_taken")
        self.assertEqual(third.local_items["item_a1_red_key"]["owner_player_id"], guest.player_id)

        # Per-player water wobble isolation across 3 players.
        guest.water_op("enter", "act2_pool")
        host.poll_session()
        third.poll_session()
        self.assertTrue(host.snapshot["players"][guest.player_id]["water_wobble"])
        self.assertFalse(host.snapshot["players"][host.player_id]["water_wobble"])
        self.assertFalse(host.snapshot["players"][third.player_id]["water_wobble"])

        # Guest Force Death drops Red Key safely and clears Guest water wobble only!
        guest.request_force_death()
        self.assertEqual(guest.last_force_death_outcome["status"], "started")
        self.assertFalse(guest.snapshot["players"][guest.player_id]["water_wobble"])
        self.assertEqual(guest.local_items["item_a1_red_key"]["state"], "world")
        self.assertTrue(guest.local_items["item_a1_red_key"]["visible"])

        # Host-only modifier enforcement.
        guest.update_modifiers(speed_multiplier=1.8)
        self.assertEqual(guest.last_error["code"], "host_only")
        host.update_modifiers(second_neighbor_enabled=True, speed_preset="slower", speed_multiplier=0.75)
        self.assertEqual(host.snapshot["modifiers"]["speed_preset"], "slower")

        # Cutscene trigger suspends Second Neighbor, queues 4th player, and releases after ACKs.
        host.cutscene_op("trigger", boundary_id="A1-INTRO")
        self.assertTrue(host.snapshot["neighbors"]["second_neighbor_suspended"])
        fourth.join_lobby(lid)
        self.assertTrue(fourth.joined)
        self.assertTrue(fourth.queued_for_transition)
        for ctrl in (host, guest, third):
            ctrl.poll_session()
            ctrl.cutscene_op("ack")
        fourth.poll_session()
        self.assertFalse(fourth.queued_for_transition)
        self.assertIsNone(fourth.snapshot["cutscene"]["active"])

        # Fear Supermarket cart wrong vs right checkout + reset.
        host.cart_op("add", item_id="cart_shoe")
        host.cart_op("checkout")
        self.assertIn("rejected", host.last_checkout_message.lower())
        host.cart_op("reset", reason="shopper_capture")
        for item_id in ("cart_milk", "cart_cereal", "cart_bread", "cart_soup", "cart_apple"):
            host.cart_op("add", item_id=item_id)
        host.cart_op("checkout")
        self.assertIn("passed", host.last_checkout_message.lower())
        self.assertIn("crouch_concealment", host.snapshot["team_abilities"])

        # Fetch server diagnostics and verify no tokens leaked.
        host.fetch_diagnostics(limit=50)
        traces = host.get_exportable_traces()
        self.assertTrue(len(traces) > 0)
        serialized = str(traces)
        self.assertNotIn(host.token, serialized)
        self.assertNotIn(guest.token, serialized)

    def test_friends_only_and_password_modes_via_client_controller(self):
        host = self.make_ctrl("Host", steam_id="steam_h")
        friend = self.make_ctrl("Friend", steam_id="steam_f")
        stranger = self.make_ctrl("Stranger", steam_id="steam_s")

        host.create_lobby(
            name="Friends Only",
            act=2,
            visibility="friends_only",
            allowed_friends=["steam_f"],
        )
        lid = host.current_id
        stranger.refresh_lobbies()
        self.assertNotIn(lid, stranger.available)
        stranger.join_lobby(lid)
        self.assertFalse(stranger.joined)
        self.assertEqual(stranger.last_error["code"], "friends_only_denied")

        friend.refresh_lobbies()
        self.assertIn(lid, friend.available)
        friend.join_lobby(lid)
        self.assertTrue(friend.joined)

        # Password lobby rejects wrong password and succeeds with right password without leaking secret.
        pw_host = self.make_ctrl("PwHost")
        pw_host.create_lobby(name="Locked Room", act=3, visibility="password", password="TestPassword!42")
        pw_id = pw_host.current_id
        stranger.join_lobby(pw_id, password="WrongPassword")
        self.assertFalse(stranger.joined)
        self.assertEqual(stranger.last_error["code"], "wrong_password")
        self.assertNotIn("TestPassword!42", str(stranger.get_exportable_traces()))
        self.assertNotIn("WrongPassword", str(stranger.get_exportable_traces()))
        stranger.join_lobby(pw_id, password="TestPassword!42")
        self.assertTrue(stranger.joined)


if __name__ == "__main__":
    unittest.main()
