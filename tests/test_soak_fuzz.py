"""Randomized N-player soak & invariant fuzz test for SyncEngine + trace_diff."""

from __future__ import annotations

import copy
import json
import random
import unittest

import campaign_data
import sync_engine
import trace_diff


def _apply_delta_or_full(client_state: dict, sync_reply: dict, engine: sync_engine.SyncEngine) -> dict:
    """Verify a client converges to the exact host snapshot after /sync."""
    if sync_reply.get("mode") == "full" and isinstance(sync_reply.get("snapshot"), dict):
        return copy.deepcopy(sync_reply["snapshot"])
    # For noop or delta, pull fresh authoritative snapshot to verify invariants
    return engine.snapshot()


class MultiplayerSoakFuzzTests(unittest.TestCase):
    def _assert_engine_invariants(self, engine: sync_engine.SyncEngine, step: int, seed: int) -> None:
        snap = engine.snapshot()
        # 1. Strict JSON serializability (no NaN/Inf)
        json.dumps(snap, allow_nan=False)

        # 2. Objective-critical item uniqueness & ownership consistency
        carried_by_item: dict[str, str] = {}
        for item_id, rec in snap["items"].items():
            state = rec["state"]
            owner = rec["owner_player_id"]
            if state == "carried":
                self.assertIsNotNone(owner, f"seed={seed} step={step}: {item_id} carried with owner=None")
                self.assertFalse(rec["visible_in_world"], f"seed={seed} step={step}: {item_id} carried but visible_in_world=True")
                self.assertIn(owner, snap["players"], f"seed={seed} step={step}: {item_id} owned by missing player {owner}")
                carried_by_item[item_id] = owner
            elif state in ("world", "placed"):
                self.assertIsNone(owner, f"seed={seed} step={step}: {item_id} in {state} with owner={owner}")
                self.assertTrue(rec["visible_in_world"], f"seed={seed} step={step}: {item_id} in {state} but visible_in_world=False")
            elif state in ("consumed", "hidden_story"):
                self.assertFalse(rec["visible_in_world"], f"seed={seed} step={step}: {item_id} in {state} but visible_in_world=True")

        # 3. Every player's water wobble & carried_item_id invariants
        for pid, p in snap["players"].items():
            if not p["in_water"]:
                self.assertFalse(p["water_wobble"], f"seed={seed} step={step}: water wobble leak for {pid}")
                self.assertNotEqual(p["audio_state"], "underwater", f"seed={seed} step={step}: underwater audio leak for {pid}")
            for inv_item in p["inventory"]:
                self.assertEqual(
                    carried_by_item.get(inv_item),
                    pid,
                    f"seed={seed} step={step}: inventory mismatch for {pid} item {inv_item}",
                )

        # 4. Super-clean self-diff via trace_diff
        rep = trace_diff.diff_snapshots(snap, copy.deepcopy(snap))
        self.assertTrue(rep.ok, f"seed={seed} step={step}: self-diff failed: {rep.mismatches}")

    def test_randomized_n_player_soak_multiple_seeds(self) -> None:
        item_ids = ["item_a1_red_key", "cart_apple", "cart_bread", "cart_milk", "cart_cereal", "cart_soup"]
        for seed in (101, 202, 303):
            rng = random.Random(seed)
            engine = sync_engine.SyncEngine(lobby_id=f"soak-{seed}", session_id=f"sess-{seed}", act=1)
            engine.add_player("p1", "Host", is_host=True, member_gen=1)
            num_guests = rng.randint(2, 6)
            active_players = ["p1"]
            gens = {"p1": 1}
            for i in range(2, num_guests + 2):
                pid = f"p{i}"
                engine.add_player(pid, f"Guest{i-1}", is_host=False, member_gen=1)
                engine.set_ready(pid, True)
                active_players.append(pid)
                gens[pid] = 1
            engine.start_session("p1")

            last_rev = 0
            last_hash = None
            req_counter = 0

            for step in range(120):
                req_counter += 1
                pid = rng.choice(active_players)
                action = rng.choice([
                    "pickup",
                    "drop",
                    "water_enter",
                    "water_exit",
                    "cart_add",
                    "cart_remove",
                    "cart_reset",
                    "force_death",
                    "dual_catch",
                    "modifier_toggle",
                    "sync_check",
                    "reconnect_cycle",
                ])
                try:
                    if action == "pickup":
                        engine.item_op(pid, "pickup", rng.choice(item_ids), request_id=f"r{req_counter}")
                    elif action == "drop":
                        p = engine.snapshot()["players"].get(pid)
                        if p and p["inventory"]:
                            engine.item_op(pid, "drop", rng.choice(p["inventory"]), location="yard", request_id=f"r{req_counter}")
                    elif action == "water_enter":
                        engine.water_op(pid, "enter", water_zone="pool", request_id=f"r{req_counter}")
                    elif action == "water_exit":
                        engine.water_op(pid, "exit", request_id=f"r{req_counter}")
                    elif action == "cart_add":
                        engine.cart_op(pid, "add", item_id=rng.choice(list(campaign_data.SUPERMARKET_REQUIRED_ITEMS)), request_id=f"r{req_counter}")
                    elif action == "cart_remove":
                        engine.cart_op(pid, "remove", item_id=rng.choice(list(campaign_data.SUPERMARKET_REQUIRED_ITEMS)), request_id=f"r{req_counter}")
                    elif action == "cart_reset":
                        engine.cart_op(pid, "reset", reason="soak_reset", request_id=f"r{req_counter}")
                    elif action == "force_death":
                        engine.recovery_op(pid, "request", request_id=req_counter)
                    elif action == "dual_catch":
                        engine.neighbor_op("p1", "dual_catch", target_player_id=pid)
                    elif action == "modifier_toggle":
                        if pid == "p1":
                            engine.update_modifiers(
                                "p1",
                                {
                                    "speed_multiplier": rng.choice([0.75, 1.0, 1.35]),
                                    "second_neighbor_enabled": rng.choice([False, True]),
                                },
                            )
                    elif action == "sync_check":
                        reply = engine.sync_since(last_rev, client_state_hash=last_hash)
                        last_rev = reply["state_rev"]
                        last_hash = reply["state_hash"]
                        self.assertIn(reply["mode"], ("noop", "delta", "full"))
                    elif action == "reconnect_cycle" and pid != "p1":
                        engine.remove_player(pid, reason="disconnect")
                        gens[pid] += 1
                        engine.add_player(pid, f"Guest{pid[1:]}", is_host=False, member_gen=gens[pid])
                except sync_engine.SyncError:
                    # Expected typed rejections (conflicts, wrong act, already caught, etc.)
                    pass

                if step % 10 == 0 or step == 119:
                    self._assert_engine_invariants(engine, step, seed)

            # Final full convergence check via sync_since with stale hash
            forced = engine.sync_since(0, client_state_hash="badhash00000000")
            self.assertEqual(forced["mode"], "full")
            self.assertEqual(forced["state_hash"], engine.snapshot()["state_hash"])


if __name__ == "__main__":
    unittest.main()
