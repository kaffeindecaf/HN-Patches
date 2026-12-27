"""Retail packet, world and admission tests. No Steam client or game required."""
import json
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch
import zlib

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "native-menu/bridge"))
import coop_sync as net

HOST, A, B = (str(76561198000000001 + i) for i in range(3))
KEY = "NeighborHouseContent:BP_Key_Universal_2"
BOX = "NeighborHouseContent:BP_Box_11"
OTHER_KEY = "NeighborHouseContent:BP_Key_Universal_3"


def pos(x):
    return dict(x=x, y=12, z=120, a=90)


def observe(x=0, **changes):
    return dict({"map":"Act1_Main", "p":pos(x), "epoch":1, "objects":{}}, **changes)


def item(held, revision=1, kind="item"):
    return dict(k=kind, p=pos(20), s=int(held), v=revision)


class Endpoint:
    def __init__(self, me):
        self.me, self.queue, self.pending = me, [], {}

    def send(self, peer, data, reliable):
        assert self.other.me == peer
        self.other.queue.append((self.me, data))

    def receive(self):
        queue, self.queue = self.queue, []
        return queue


class SplitEndpoint(Endpoint):
    def __init__(self, me):
        super().__init__(me)
        self.motion = []
        self.queued_bytes = 0
        self.hold_world = False

    def receive(self):
        return [] if self.hold_world else super().receive()

    def send_motion(self, peer, data):
        assert self.other.me == peer and len(data) <= 450
        self.other.motion.append((self.me, data))
        return True

    def receive_motion(self):
        queue, self.motion = self.motion, []
        return queue

    def connection_state(self, peer):
        return SimpleNamespace(queued_bytes=self.queued_bytes)


class RetailCoop(unittest.TestCase):
    def setUp(self):
        self.w = net.World()
        self.w.observe(HOST, observe(objects={KEY:item(False)}), True)

    def test_overlapping_catches_preserve_first_recovery_and_other_players(self):
        self.w.observe(A, observe(10, underwater=True, objects={KEY:item(True)}), False)
        self.w.observe(B, observe(20, cut=True), False)
        before = dict(self.w.players[B])
        first = self.w.request_catch(A, "force_death")
        self.assertIn(KEY, first["dropped"])
        self.assertFalse(self.w.players[A]["underwater"])
        self.assertIs(self.w.request_catch(A, "neighbor"), first)
        self.assertIsNone(self.w.request_catch(B, "force_death"))
        self.assertEqual(self.w.players[B], before)
        second = self.w.request_catch(HOST, "force_death")
        self.assertEqual(second["seq"], first["seq"] + 1)
        self.assertFalse(self.w.ack_recovery(A, second["seq"]))
        self.assertTrue(self.w.ack_recovery(A, first["seq"]))
        self.assertFalse(second["acked"])
        self.w.barrier = {"state": "proceeding"}
        self.assertIsNone(self.w.request_catch(A, "force_death"))

    def test_red_key_same_revision_and_disconnect(self):
        for who in [A, B, HOST]:
            self.w.observe(who, observe(objects={KEY:item(True)}), who == HOST)
        self.assertEqual(self.w.objects[KEY]["owner"], A)
        self.w.leave(A)
        self.assertEqual(self.w.objects[KEY]["owner"], "")
        self.assertEqual(self.w.objects[KEY]["s"], 0)
        self.w.observe(B, observe(objects={KEY:item(True, 3)}), False)
        self.assertEqual(self.w.objects[KEY]["owner"], B)

    def test_guest_pickup_contention_releases_key_and_interaction_locks_on_leave(self):
        locker = "NeighborHouseContent:BP_Locker_1"
        cart = "NeighborHouseContent:BP_CartSpline_26"
        self.w.observe(HOST, observe(objects={
            locker: dict(item(False, kind="locker"), s=net.DS_CLOSE),
            cart: item(False, kind="cart"),
        }), True)
        self.w.observe(A, observe(30), False)
        self.w.observe(B, observe(35), False)
        pickup = dict(req_id=1, obj_id=KEY, intent="pickup_item", epoch=1, expected_rev=1)
        won = self.w.apply_intent(A, pickup, False)
        lost = self.w.apply_intent(B, pickup, False)
        self.assertTrue(won["ok"])
        self.assertEqual(lost["code"], "stale_rev")
        self.assertEqual(lost["state"]["owner"], A)
        self.assertEqual(self.w.apply_intent(A, pickup, False), won)
        self.assertEqual(self.w.objects[KEY]["v"], 2)

        for req_id, (obj_id, intent) in enumerate(((locker, "locker_enter"), (cart, "cart_claim")), 2):
            claim = dict(req_id=req_id, obj_id=obj_id, intent=intent, epoch=1, expected_rev=1)
            self.assertTrue(self.w.apply_intent(A, claim, False)["ok"])
            self.assertEqual(self.w.apply_intent(B, claim, False)["code"], "stale_rev")

        self.w.observe(A, observe(95), False)
        self.w.leave(A)
        self.assertEqual(self.w.objects[KEY]["p"], pos(95))
        self.assertEqual(self.w.objects[KEY]["owner"], "")
        self.assertEqual(self.w.objects[KEY]["s"], 0)
        self.assertEqual(self.w.objects[locker]["occupant"], "")
        self.assertEqual(self.w.objects[cart]["s"], 0)
        self.assertEqual(self.w.lockers, {})
        self.assertEqual(self.w.cart_pusher, {})
        self.assertTrue(self.w.keyring)
        revision = self.w.revision
        self.w.leave(A)
        self.assertEqual(self.w.revision, revision)

        for req_id, (obj_id, intent) in enumerate(
            ((KEY, "pickup_item"), (locker, "locker_enter"), (cart, "cart_claim")), 4
        ):
            self.assertEqual(self.w.objects[obj_id]["v"], 3)
            ack = self.w.apply_intent(B, dict(req_id=req_id, obj_id=obj_id, intent=intent,
                                               epoch=1, expected_rev=3), False)
            self.assertTrue(ack["ok"])

    def test_guests_cannot_change_map_neighbor_or_another_camera(self):
        self.w.observe(HOST, observe(neighbor=pos(100)), True)
        self.w.observe(A, observe(800, neighbor=pos(0), water=True, objects={KEY:item(True)}), False)
        self.assertEqual(self.w.neighbor, pos(100))
        self.assertNotIn("water", self.w.players[A])
        self.assertEqual(self.w.objects[KEY]["owner"], "")
        self.assertFalse(self.w.observe(A, observe(map="Fear_School"), False))
        self.assertEqual(self.w.map,"Act1_Main")

    def test_epoch_and_cart(self):
        self.w.observe(HOST, observe(map="Act1_Basement_Main", cut=True), True)
        self.assertIsNone(self.w.checkpoint)
        self.assertFalse(self.w.observe(A, observe(), False))
        self.w.observe(HOST, observe(81, map="Act2_Main", flags={"bFinishBasement":True}), True)
        self.assertEqual(self.w.checkpoint,pos(81))
        self.assertEqual(self.w.epoch,3)
        cart = "Fear_Supermarket:BP_CartSpline_26"
        self.w.observe(HOST, observe(map="Fear_Supermarket", objects={cart:item(0,1,"cart")}), True)
        self.w.observe(A, observe(map="Fear_Supermarket", epoch=4, objects={cart:item(1,1,"cart")}), False)
        self.assertEqual(self.w.objects[cart]["s"],0)
        self.assertNotIn(KEY,self.w.objects)

    def test_packet_bounds(self):
        self.assertIsNone(net.decode(net.HEADER + zlib.compress(b" " * 200000 + b"{}")))
        self.assertIsNone(net.decode(b"junk"))
        self.assertIsNone(net.clean_snapshot(dict(epoch=1,map="bad")))
        self.assertFalse(net.position(pos(float("nan"))))

    def prepare_throw(self, *, target_x=360, cut=False):
        self.w.observe(HOST, observe(-250, objects={BOX:item(False), OTHER_KEY:item(False)}), True)
        self.w.observe(A, observe(held=BOX, objects={BOX:item(True)}), False)
        self.w.observe(B, observe(40, held=KEY, objects={KEY:item(True), OTHER_KEY:item(True)}), False)
        self.w.observe(B, observe(target_x, held=KEY, cut=cut), False)

    def release(self, speed=1600, x=110):
        self.w.observe(A, observe(held="", objects={BOX:dict(item(False, 2), p=pos(x), throw_speed=speed)}), False)

    def test_guest_throw_knocks_nearest_player_and_drops_only_selected_item(self):
        self.prepare_throw()
        self.release()
        self.assertEqual(self.w.objects[BOX]["thrower"], A)
        self.assertEqual(self.w.snapshot()["impacts"], {})
        self.w.observe(A, observe(objects={BOX:dict(item(False, 3), p=pos(470), throw_speed=1600)}), False)
        view = self.w.snapshot()
        self.assertEqual(view["objects"][KEY]["owner"], "")
        self.assertEqual(view["objects"][OTHER_KEY]["owner"], B)
        self.assertEqual(view["impacts"][B]["drop"], KEY)
        self.assertNotIn(HOST, view["impacts"])
        self.assertNotIn("thrower", view["objects"][BOX])
        self.assertEqual(net.clean_snapshot(view)["impacts"], view["impacts"])
        self.w.observe(A, observe(objects={BOX:dict(item(False, 3), p=pos(470), throw_speed=1600)}), False)
        self.assertEqual(self.w.impact_serial, 1)

    def test_drop_slow_or_cutscene_never_knocks_a_player(self):
        self.prepare_throw(target_x=90)
        self.release(speed=300)
        self.assertEqual(self.w.snapshot()["impacts"], {})
        self.assertNotIn("thrower", self.w.objects[BOX])
        self.w.observe(A, observe(objects={BOX:item(True, 3)}), False)
        self.w.observe(B, observe(90, cut=True), False)
        self.w.observe(A, observe(objects={BOX:dict(item(False, 4), p=pos(110), throw_speed=1600)}), False)
        self.assertEqual(self.w.snapshot()["impacts"], {})
        self.assertEqual(self.w.objects[KEY]["owner"], B)

    def test_guest_cannot_fabricate_throw_for_unowned_prop_or_teleport_projectile(self):
        self.w.observe(HOST, observe(objects={BOX:item(False)}), True)
        self.w.observe(A, observe(objects={BOX:dict(item(False), p=pos(50), throw_speed=3000)}), False)
        self.assertEqual(self.w.objects[BOX]["p"], pos(20))
        self.w.observe(A, observe(objects={BOX:item(True)}), False)
        self.release()
        self.w.observe(A, observe(objects={BOX:dict(item(False, 3), p=pos(1000), throw_speed=3000)}), False)
        self.assertEqual(self.w.objects[BOX]["p"], pos(110))
        self.assertEqual(self.w.snapshot()["impacts"], {})

    def test_knockdown_and_throw_lease_expire(self):
        self.prepare_throw(target_x=90)
        with patch.object(net.time, "monotonic", return_value=100):
            self.release()
        self.assertIn(B, self.w.snapshot()["impacts"])
        self.w.expire_impacts(102)
        self.assertEqual(self.w.snapshot()["impacts"], {})
        self.assertNotIn("thrower", self.w.objects[BOX])

    def test_pair_handshake_motion_and_repair(self):
        with tempfile.TemporaryDirectory() as tmp:
            a,b = SplitEndpoint(HOST),Endpoint(A)
            a.other,b.other = b,a
            def session(io, host):
                return net.Session(io,host,Path(tmp),lambda *args:None,json.dumps)
            h,g = session(a,""), session(b,HOST)
            h.frame = observe(objects={KEY:item(False)})
            g.frame = observe(15)
            def step():
                for client in (g,h):
                    client.next_send = 0
                    client.tick()
            for _ in range(5):
                step()
            self.assertEqual(g.view["players"][A]["p"],pos(15))
            h.frame = observe(170,objects={KEY:item(True)})
            step()
            b.queue.clear()
            step()
            step()
            self.assertEqual(g.view["players"][HOST]["p"],pos(170))
            self.assertEqual(g.view["objects"][KEY]["owner"],HOST)
            h.frame = observe(map="Act2_Main")
            h.baseline.clear()
            step()
            step()
            self.assertEqual(g.view["map"],"Act2_Main")
            self.assertNotIn(KEY,g.view["objects"])

    def test_motion_continues_while_reliable_world_is_delayed(self):
        with tempfile.TemporaryDirectory() as tmp:
            a, b = SplitEndpoint(HOST), SplitEndpoint(A)
            a.other, b.other = b, a
            now = 100.0
            with patch.object(net.time, "monotonic", lambda: now):
                h = net.Session(a, "", Path(tmp), lambda *_: None, json.dumps)
                g = net.Session(b, HOST, Path(tmp), lambda *_: None, json.dumps)

                def step(count):
                    nonlocal now
                    for _ in range(count):
                        now += 0.008
                        g.tick()
                        h.tick()

                h.frame, g.frame = observe(objects={KEY: item(False)}), observe(15)
                step(40)
                self.assertEqual(h.modern, {A})
                self.assertEqual(g.modern, {HOST})
                self.assertEqual(h.trace_id, g.trace_id)
                self.assertNotEqual(h.trace_id, h.room)
                self.assertNotEqual(h.trace_id, g.token)
                trace_records = [json.loads(line) for line in h.sync_log_path.read_text(encoding="utf-8").splitlines()]
                self.assertTrue(any(r["event"] == "session_join" and r["trace_id"] == h.trace_id
                                    and r["role"] == "guest" for r in trace_records))
                self.assertEqual(g.view["players"][A]["p"], pos(15))
                self.assertEqual(g.emote_peers, {HOST})
                self.assertEqual(h.emote_peers, {A})
                h.frame["emote"], g.frame["emote"] = 1, 2
                step(20)
                self.assertEqual(g.view["players"][HOST]["emote"], 1)
                self.assertEqual(h.world.players[A]["emote"], 2)
                self.assertEqual(g.view["players"][A]["emote"], 2)
                h.frame["emote"], g.frame["emote"] = 0, 0
                step(20)
                self.assertNotIn("emote", g.view["players"][HOST])
                self.assertNotIn("emote", h.world.players[A])

                b.hold_world = True
                h.frame = observe(100, objects={KEY: item(True)})
                step(20)
                self.assertTrue(b.queue)
                self.assertEqual(g.view["players"][HOST]["p"], pos(100))
                self.assertEqual(g.view["objects"][KEY]["owner"], "")
                h.frame = observe(170, neighbor=pos(200))
                step(10)
                self.assertEqual(g.view["players"][HOST]["p"], pos(170))
                self.assertEqual(g.view["neighbor"], pos(200))

                stale = net.encode_motion(g.token, h.motion_seq + 1, 0,
                                          {HOST: dict(p=pos(999), cut=False)})
                g.receive_motion(HOST, stale, now)
                self.assertEqual(g.view["players"][HOST]["p"], pos(170))
                spoof = net.encode_motion(g.token, g.motion_seq + 1, 1,
                                          {HOST: dict(p=pos(0), cut=False)}, pos(0))
                h.receive_motion(A, spoof, now)
                self.assertEqual(h.world.players[A]["p"], pos(15))
                self.assertEqual(h.world.neighbor, pos(200))

                b.hold_world = False
                step(10)
                self.assertEqual(g.view["objects"][KEY]["owner"], HOST)
                self.assertEqual(g.view["players"][HOST]["p"], pos(170))

                a.queued_bytes = net.WORLD_QUEUE_LIMIT
                h.frame = observe(200, map="Act2_Main")
                step(20)
                self.assertEqual(g.view["map"], "Act1_Main")
                a.queued_bytes = 0
                step(40)
                self.assertEqual(g.view["map"], "Act2_Main")
                self.assertNotIn(KEY, g.view["objects"])

    def test_split_stream_delivers_guest_throw_and_host_drop(self):
        with tempfile.TemporaryDirectory() as tmp:
            a, b = SplitEndpoint(HOST), SplitEndpoint(A)
            a.other, b.other = b, a
            now = 100.0
            with patch.object(net.time, "monotonic", lambda: now):
                h = net.Session(a, "", Path(tmp), lambda *_: None, json.dumps)
                g = net.Session(b, HOST, Path(tmp), lambda *_: None, json.dumps)

                def step(count=35):
                    nonlocal now
                    for _ in range(count):
                        now += 0.008
                        g.tick()
                        h.tick()

                h.frame = observe(360, held=KEY, objects={BOX: item(False), KEY: item(True)})
                g.frame = observe()
                step()
                g.frame = observe(held=BOX, objects={BOX: item(True)})
                step()
                self.assertEqual(h.world.objects[BOX]["owner"], A)
                g.frame = observe(held="", objects={BOX: dict(item(False, 2), p=pos(110), throw_speed=1600)})
                step()
                self.assertEqual(g.view["objects"][BOX]["thrower"], A)
                g.frame = observe(held="", objects={BOX: dict(item(False, 3), p=pos(415), throw_speed=1600)})
                step()
                self.assertEqual(g.view["impacts"][HOST]["drop"], KEY)
                self.assertEqual(g.view["objects"][KEY]["owner"], "")
                step(150)
                self.assertEqual(g.view["impacts"], {})
                self.assertEqual(h.world.impact_serial, 1)

    def test_emotes_are_optional_cosmetic_motion_flags(self):
        room = "1234567890abcdef"
        players = {HOST: dict(p=pos(0), cut=False, emote=1), A: dict(p=pos(5), cut=False, emote=2)}
        data = net.encode_motion(room, 1, 1, players)
        self.assertEqual(net.decode_motion(data, room)[2], players)
        old = net.encode_motion(room, 1, 1, players, emotes=False)
        self.assertEqual(len(old), len(data))
        self.assertFalse(any("emote" in p for p in net.decode_motion(old, room)[2].values()))
        for flag in (3, 5, 6, 255):
            self.assertIsNone(net.decode_motion(data[:-1]+bytes([flag]), room))
        players[A]["cut"] = True
        players[HOST]["underwater"] = True
        decoded = net.decode_motion(net.encode_motion(room, 1, 1, players), room)[2]
        self.assertTrue(decoded[A]["cut"])
        self.assertFalse(any("emote" in p for p in decoded.values()))

    def test_motion_packet_room_size_and_field_bounds(self):
        room = "1234567890abcdef"
        players = {str(int(HOST) + i): dict(p=pos(i), cut=False) for i in range(16)}
        data = net.encode_motion(room, 1, 1, players, pos(4))
        self.assertEqual(len(data), 450)
        self.assertEqual(net.decode_motion(data, room), (1, 1, players, pos(4)))
        self.assertIsNone(net.decode_motion(data + b"x", room))
        self.assertIsNone(net.decode_motion(data, "0" * 16))
        bad = net.encode_motion(room, 1, 1, {A: dict(p=pos(float("nan")), cut=False)})
        self.assertIsNone(net.decode_motion(bad, room))

    def test_world_batches_rotate_across_continuously_moving_props(self):
        with tempfile.TemporaryDirectory() as tmp:
            a, b = SplitEndpoint(HOST), SplitEndpoint(A)
            a.other, b.other = b, a
            session = net.Session(a, "", Path(tmp), lambda *_: None, json.dumps)
            props = {f"House:Prop_{i}": item(False) for i in range(40)}
            session.world.observe(HOST, observe(objects=props), True)
            session.object_keys = tuple(session.world.objects)
            for tick in range(3):
                session.send_world(A, tick)
            self.assertEqual(len(session.world_sent[A][3]), 40)
            b.queue.clear()
            sent = set()
            for tick in range(3, 6):
                for obj in session.world.objects.values():
                    obj["v"] += 1
                    obj["p"] = pos(tick * 10)
                session.send_world(A, tick)
                _, packet = b.queue.pop()
                objects = net.decode(packet)["world"]["objects"]
                self.assertLessEqual(len(objects), net.WORLD_BATCH)
                sent.update(objects)
            self.assertEqual(sent, set(props))

    # ------------------------------------------------------------------
    # Phase 3 Comprehensive Sync Core Tests
    # ------------------------------------------------------------------

    def test_verified_modkit_enums_and_maps(self):
        # EDoorState: 0=OPEN, 1=CLOSING, 2=CLOSE, 3=OPENING (4/5 invalid)
        self.assertEqual((net.DS_OPEN, net.DS_CLOSING, net.DS_CLOSE, net.DS_OPENING), (0, 1, 2, 3))
        self.assertEqual((net.TUMBLER_ON, net.TUMBLER_OFF), (0, 1))
        self.assertEqual((net.FM_FREE, net.FM_HOLD), (0, 11))
        self.assertEqual((net.TS_OPEN, net.TS_CLOSING_GRAB), (0, 5))
        self.assertEqual((net.TM_STOP, net.TM_BACK), (0, 2))
        self.assertEqual((net.TRAIN_OPENDOOR, net.TRAIN_BRAKING), (0, 4))
        self.assertEqual((net.MS_OPEN, net.MS_CLOSING), (0, 3))
        self.assertEqual((net.NS_IDLE, net.NS_TUTORIAL), (0, 4))
        self.assertIsNotNone(net.clean_item(dict(k="door", p=pos(0), s=net.DS_OPEN)))
        self.assertIsNotNone(net.clean_item(dict(k="door", p=pos(0), s=net.DS_CLOSE)))
        self.assertIsNone(net.clean_item(dict(k="door", p=pos(0), s=4)))
        self.assertIsNotNone(net.clean_item(dict(k="tumbler", p=pos(0), s=net.TUMBLER_ON)))
        self.assertIsNotNone(net.clean_item(dict(k="tumbler", p=pos(0), s=net.TUMBLER_OFF)))
        self.assertIsNone(net.clean_item(dict(k="tumbler", p=pos(0), s=2)))
        for expected_map in (
            "Act3_Intro", "Apartments", "FinaleMain", "Final",
            "FinalBattle_Scene", "Final_Thing", "Fear_Factory", "Error_Main",
        ):
            self.assertIn(expected_map, net.MAPS)
            self.assertTrue(net.MAPS[expected_map].startswith("/Game/Maps/"))

    def test_intent_to_state_ack_doors_tumblers_vents_and_no_toggle(self):
        door = "NeighborHouseContent:BP_Door_2"
        tumbler = "NeighborHouseContent:BP_Tumbler_1"
        vent = "Act2_NeighborHouse:BP_Ventilation_door_3"
        self.w.observe(HOST, observe(objects={
            door: dict(k="door", p=pos(20), s=net.DS_CLOSE, v=1, locked=True),
            tumbler: dict(k="tumbler", p=pos(25), s=net.TUMBLER_OFF, v=1),
            vent: dict(k="vent", p=pos(30), s=net.FM_FIXED, v=1),
        }), True)
        self.w.observe(A, observe(10), False)

        # Toggle intent MUST be explicitly rejected
        ack_toggle = self.w.apply_intent(A, dict(req_id=1, obj_id=door, kind="door", intent="toggle", args={}, epoch=1, expected_rev=1), False)
        self.assertFalse(ack_toggle["ok"])
        self.assertEqual(ack_toggle["code"], "invalid_intent")

        # Locked door rejects guest open with typed code
        ack_locked = self.w.apply_intent(A, dict(req_id=2, obj_id=door, kind="door", intent="set_door_state",
                                                 args={"state": net.DS_OPEN}, epoch=1, expected_rev=1), False)
        self.assertFalse(ack_locked["ok"])
        self.assertEqual(ack_locked["code"], "door_locked")

        # Unlock door from host, then guest opens using explicit DS_OPEN=0
        self.w.objects[door]["locked"] = False
        ack_open = self.w.apply_intent(A, dict(req_id=3, obj_id=door, kind="door", intent="set_door_state",
                                               args={"state": net.DS_OPEN}, epoch=1, expected_rev=1), False)
        self.assertTrue(ack_open["ok"])
        self.assertEqual(self.w.objects[door]["s"], net.DS_OPEN)
        self.assertEqual(ack_open["rev"], 2)

        # Idempotent req_id replay does not double-bump revision
        ack_replay = self.w.apply_intent(A, dict(req_id=3, obj_id=door, kind="door", intent="set_door_state",
                                                 args={"state": net.DS_CLOSE}, epoch=1, expected_rev=1), False)
        self.assertEqual(ack_replay["rev"], 2)
        self.assertEqual(self.w.objects[door]["s"], net.DS_OPEN)

        # Stale expected_rev rejected with authoritative state
        ack_stale = self.w.apply_intent(A, dict(req_id=4, obj_id=door, kind="door", intent="set_door_state",
                                                args={"state": net.DS_CLOSE}, epoch=1, expected_rev=1), False)
        self.assertFalse(ack_stale["ok"])
        self.assertEqual(ack_stale["code"], "stale_rev")
        self.assertEqual(ack_stale["state"]["s"], net.DS_OPEN)

        # Out-of-range guest rejected
        self.w.observe(A, observe(2000), False)
        ack_far = self.w.apply_intent(A, dict(req_id=5, obj_id=door, kind="door", intent="set_door_state",
                                              args={"state": net.DS_CLOSE}, epoch=1, expected_rev=2), False)
        self.assertFalse(ack_far["ok"])
        self.assertEqual(ack_far["code"], "out_of_range")

        # Tumbler ON=0 and Vent FM_FREE=0
        self.w.observe(A, observe(20), False)
        ack_t = self.w.apply_intent(A, dict(req_id=6, obj_id=tumbler, kind="tumbler", intent="set_tumbler_state",
                                            args={"state": net.TUMBLER_ON}, epoch=1, expected_rev=1), False)
        self.assertTrue(ack_t["ok"])
        self.assertEqual(self.w.objects[tumbler]["s"], net.TUMBLER_ON)
        ack_v = self.w.apply_intent(A, dict(req_id=7, obj_id=vent, kind="vent", intent="set_vent_state",
                                            args={"state": net.FM_FREE, "p": pos(55)}, epoch=1, expected_rev=1), False)
        self.assertTrue(ack_v["ok"])
        self.assertEqual(self.w.objects[vent]["s"], net.FM_FREE)
        self.assertEqual(self.w.objects[vent]["p"], pos(55))

    def test_streamed_sublevel_ids_runtime_spawns_and_no_400_cap_chunked_sync(self):
        # 650 objects (>400 old cap and >600 old observe skip) including streamed sublevel IDs
        objs = {}
        objs["Act3/Act3PlayerHouse:BP_Door_1"] = dict(k="door", p=pos(10), s=net.DS_CLOSE, v=1)
        objs["Act2_NeighborHouse:BP_Ventilation_door_3"] = dict(k="vent", p=pos(12), s=net.FM_FIXED, v=1)
        for i in range(648):
            objs[f"NeighborHouseContent:BP_Goods_{i}"] = dict(k="goods", p=pos(20 + i), s=0, v=1)
        self.assertTrue(self.w.observe(HOST, observe(objects=objs), True))
        # Plus runtime spawn ID
        spawn_id = self.w.register_spawn("item", pos(30), 0)
        self.assertEqual(spawn_id, "spawn:1:1")
        self.assertEqual(len(self.w.objects), 652)  # KEY + 650 + spawn

        # Verify chunked full snapshot delivers >400 objects cleanly across split stream with Tier 0 first
        with tempfile.TemporaryDirectory() as tmp:
            a, b = SplitEndpoint(HOST), SplitEndpoint(A)
            a.other, b.other = b, a
            now = 100.0
            with patch.object(net.time, "monotonic", lambda: now):
                h = net.Session(a, "", Path(tmp), lambda *_: None, json.dumps)
                g = net.Session(b, HOST, Path(tmp), lambda *_: None, json.dumps)
                big = {f"NeighborHouseContent:BP_Goods_{i}": dict(k="goods", p=pos(i), s=0, v=1) for i in range(440)}
                big["Act3/Act3PlayerHouse:BP_Door_1"] = dict(k="door", p=pos(10), s=net.DS_CLOSE, v=1)
                h.frame = observe(objects=big)
                g.frame = observe(15)
                first_chunk_has_door = False
                for _ in range(450):
                    now += 0.01
                    g.tick()
                    h.tick()
                    if g.view and not first_chunk_has_door and len(g.view["objects"]) <= net.WORLD_BATCH:
                        first_chunk_has_door = "Act3/Act3PlayerHouse:BP_Door_1" in g.view["objects"]
                self.assertTrue(first_chunk_has_door)
                self.assertEqual(len(g.view["objects"]), 441)
                self.assertEqual(g.view["state_hash"], h.world.snapshot()["state_hash"])

    def test_tombstones_object_keys_staleness_and_hash_drift_resync(self):
        with tempfile.TemporaryDirectory() as tmp:
            a, b = SplitEndpoint(HOST), SplitEndpoint(A)
            a.other, b.other = b, a
            now = 100.0
            with patch.object(net.time, "monotonic", lambda: now):
                h = net.Session(a, "", Path(tmp), lambda *_: None, json.dumps)
                g = net.Session(b, HOST, Path(tmp), lambda *_: None, json.dumps)
                h.frame = observe(objects={KEY: item(False), BOX: item(False)})
                g.frame = observe(15)
                for _ in range(40):
                    now += 0.01
                    g.tick()
                    h.tick()
                self.assertIn(BOX, g.view["objects"])

                # Remove BOX and add OTHER_KEY -> len stays equal (2), object_keys must still rebuild!
                self.assertTrue(h.world.remove_object(BOX))
                h.world.register_spawn("item", pos(40), 0)
                for _ in range(40):
                    now += 0.01
                    g.tick()
                    h.tick()
                self.assertNotIn(BOX, g.view["objects"])
                self.assertIn("spawn:1:1", g.view["objects"])
                self.assertIn(BOX, g.view["removed"])

                # Corrupt guest view state to force SHA-256 hash drift -> guest auto-requests resync
                g.view["objects"][KEY]["s"] = 1
                for _ in range(60):
                    now += 0.08
                    g.tick()
                    h.tick()
                self.assertEqual(g.view["objects"][KEY]["s"], 0)
                self.assertEqual(g.view["state_hash"], h.world.snapshot()["state_hash"])

    def test_host_v0_init_race_preserves_guest_mutations(self):
        door = "NeighborHouseContent:BP_Door_7"
        self.w.observe(HOST, observe(objects={door: dict(k="door", p=pos(20), s=net.DS_CLOSE, v=0)}), True)
        self.assertEqual(self.w.objects[door]["v"], 1)
        # Host sends v=0 before first replica returns; no guest intervened -> accepted!
        self.w.observe(HOST, observe(objects={door: dict(k="door", p=pos(20), s=net.DS_OPEN, v=0)}), True)
        self.assertEqual(self.w.objects[door]["s"], net.DS_OPEN)
        self.assertEqual(self.w.objects[door]["v"], 2)
        # Guest closes the door -> v=3
        self.w.observe(A, observe(20), False)
        ack = self.w.apply_intent(A, dict(req_id=10, obj_id=door, kind="door", intent="set_door_state",
                                          args={"state": net.DS_CLOSE}, epoch=1, expected_rev=2), False)
        self.assertTrue(ack["ok"])
        self.assertEqual(self.w.objects[door]["v"], 3)
        # Host stale v=0 must NOT clobber guest's accepted change!
        self.w.observe(HOST, observe(objects={door: dict(k="door", p=pos(20), s=net.DS_OPEN, v=0)}), True)
        self.assertEqual(self.w.objects[door]["s"], net.DS_CLOSE)
        self.assertEqual(self.w.objects[door]["v"], 3)

    def test_team_keyring_and_safe_recoverable_drops(self):
        red_key = "NeighborHouseContent:BP_Key_Red_1"
        red_lock = "NeighborHouseContent:BP_Lock_Red_1"
        blue_lock = "NeighborHouseContent:BP_Lock_Blue_1"
        self.w.observe(HOST, observe(objects={
            red_key: dict(k="key", p=pos(20), s=0, v=1, code="Red"),
            red_lock: dict(k="lock", p=pos(25), s=0, v=1, code="Red"),
            blue_lock: dict(k="lock", p=pos(30), s=0, v=1, code="Blue"),
        }), True)
        self.w.observe(A, observe(20), False)
        self.w.observe(B, observe(25), False)

        # Guest B cannot unlock red lock before anyone has the red key
        ack_no_key = self.w.apply_intent(B, dict(req_id=1, obj_id=red_lock, kind="lock", intent="set_lock_state",
                                                 args={"state": 1}, epoch=1, expected_rev=1), False)
        self.assertFalse(ack_no_key["ok"])
        self.assertEqual(ack_no_key["code"], "missing_key")

        # Guest A picks up red key -> private owner=A, shared keyring gets "Red"
        ack_pick = self.w.apply_intent(A, dict(req_id=1, obj_id=red_key, kind="key", intent="pickup_item",
                                               args={}, epoch=1, expected_rev=1), False)
        self.assertTrue(ack_pick["ok"])
        self.assertEqual(self.w.objects[red_key]["owner"], A)
        self.assertIn("Red", self.w.keyring)

        # Guest B unlocks red lock via team keyring, still blocked on blue lock
        ack_unlock = self.w.apply_intent(B, dict(req_id=2, obj_id=red_lock, kind="lock", intent="set_lock_state",
                                                 args={"state": 1}, epoch=1, expected_rev=1), False)
        self.assertTrue(ack_unlock["ok"])
        self.assertEqual(self.w.objects[red_lock]["s"], 1)
        ack_blue = self.w.apply_intent(B, dict(req_id=3, obj_id=blue_lock, kind="lock", intent="set_lock_state",
                                               args={"state": 1}, epoch=1, expected_rev=1), False)
        self.assertFalse(ack_blue["ok"])
        self.assertEqual(ack_blue["code"], "missing_key")

        # Guest A moves underwater/void and disconnects -> key drops at last safe pose (NOT void!)
        self.w.observe(A, observe(125), False)
        self.w.observe(A, observe(p=dict(x=500, y=500, z=-9500, a=0), underwater=True), False)
        self.w.leave(A)
        self.assertEqual(self.w.objects[red_key]["owner"], "")
        self.assertGreaterEqual(self.w.objects[red_key]["p"]["z"], net.SAFE_Z_MIN)
        self.assertEqual(self.w.objects[red_key]["p"], pos(125))

    def test_cutscene_barrier_finishes_once_when_required_player_leaves(self):
        self.w.observe(A, observe(10), False)
        self.w.observe(B, observe(20), False)
        barrier = self.w.start_barrier("act1-basement", initiator=HOST)
        for who in (A, B):
            ready = dict(req_id=1, intent="barrier_ready", epoch=1,
                         args={"transition_id": "act1-basement", "phase": "ready"})
            ack = self.w.apply_intent(who, ready, False)
            self.assertTrue(ack["ok"])
            revision = self.w.revision
            self.assertEqual(self.w.apply_intent(who, ready, False), ack)
            self.assertEqual(self.w.revision, revision)
        self.assertEqual(barrier["state"], "proceeding")
        for who in (HOST, B):
            self.assertEqual(self.w.update_barrier(who, "act1-basement", "acked"), (True, "ok"))
        self.assertEqual(barrier["state"], "proceeding")

        self.w.leave(A)
        self.assertEqual(barrier["state"], "completed")
        self.assertEqual(barrier["participants"], [HOST, B])
        revision = self.w.revision
        self.w.leave(A)
        self.assertEqual(self.w.revision, revision)

    def test_guest_goodbye_drops_key_at_last_safe_split_motion_pose(self):
        with tempfile.TemporaryDirectory() as tmp:
            host = net.Session(SplitEndpoint(HOST), "", Path(tmp), lambda *_: None, json.dumps)
            host.world.observe(HOST, observe(objects={KEY: item(False)}), True)
            host.world.observe(A, observe(objects={KEY: item(True)}), False)
            host.view = host.world.snapshot()
            host.accepted[A] = host.room
            host.modern.add(A)
            host.last[A] = 100.0
            for seq, location in enumerate((pos(130), dict(pos(190), z=-9500)), 1):
                packet = net.encode_motion(host.room, seq, 1, {A: dict(p=location, cut=False)})
                host.receive_motion(A, packet, 100.0 + seq)

            host.receive(A, dict(room=host.room, seq=1, goodbye=True, reason="guest_left"), 103.0)
            self.assertNotIn(A, host.last)
            self.assertNotIn(A, host.world.players)
            self.assertEqual(host.world.objects[KEY]["owner"], "")
            self.assertEqual(host.world.objects[KEY]["p"], pos(130))

    def test_cutscene_barrier_all_ready_timeout_and_late_join(self):
        self.w.observe(A, observe(10), False)
        self.w.observe(B, observe(20), False)

        # Barrier 1: all participants ready -> proceeds immediately
        b1 = self.w.start_barrier("act1-basement", boundary_id="A1-BASE", target_map="Act1_Basement_Main",
                                  timeout_s=10.0, initiator=HOST, now=100.0)
        self.assertEqual(b1["state"], "waiting")
        self.w.update_barrier(A, "act1-basement", "ready", now=101.0)
        self.assertEqual(self.w.barrier["state"], "waiting")
        self.w.update_barrier(B, "act1-basement", "ready", now=102.0)
        self.assertEqual(self.w.barrier["state"], "proceeding")

        # Barrier 2: B never readies -> timeout lets HOST & A proceed, queues B in delayed
        self.w.start_barrier("act2-intro", boundary_id="A2-INTRO", target_map="Act2_Main",
                             timeout_s=10.0, initiator=HOST, now=200.0)
        self.w.update_barrier(A, "act2-intro", "ready", now=201.0)
        self.w.tick_barrier(210.5)
        self.assertEqual(self.w.barrier["state"], "proceeding")
        self.assertIn(B, self.w.barrier["delayed"])

        # Late-joiner C while proceeding -> queued in delayed for safe post-transition checkpoint
        C = str(76561198000000099)
        self.w.observe(C, observe(30), False)
        self.assertIn(C, self.w.barrier["delayed"])

    def test_personal_catch_force_death_and_host_team_reset(self):
        red_key = "NeighborHouseContent:BP_Key_Red_1"
        locker = "Fear_School:BP_Locker_1"
        self.w.observe(HOST, observe(objects={
            red_key: dict(k="key", p=pos(20), s=0, v=1, code="Red"),
            BOX: item(False),
            locker: dict(k="locker", p=pos(25), s=net.DS_CLOSE, v=1),
        }), True)
        self.w.observe(A, observe(20), False)
        self.w.observe(B, observe(30), False)
        self.w.apply_intent(A, dict(req_id=1, obj_id=red_key, kind="key", intent="pickup_item", args={}, epoch=1, expected_rev=1), False)
        self.w.apply_intent(A, dict(req_id=2, obj_id=locker, kind="locker", intent="locker_enter", args={}, epoch=1, expected_rev=1), False)
        self.w.apply_intent(B, dict(req_id=1, obj_id=BOX, kind="item", intent="pickup_item", args={}, epoch=1, expected_rev=1), False)

        # Personal catch on A drops A's key safely, frees A's locker, preserves keyring and B's item!
        rec = self.w.request_catch(A, reason="neighbor")
        self.assertIsNotNone(rec)
        self.assertEqual(self.w.objects[red_key]["owner"], "")
        self.assertNotIn(locker, self.w.lockers)
        self.assertIn("Red", self.w.keyring)
        self.assertEqual(self.w.objects[BOX]["owner"], B)
        self.assertTrue(self.w.ack_recovery(A, rec["seq"]))
        self.assertTrue(self.w.recoveries[A]["acked"])

        # Explicit host team_reset clears world and bumps epoch
        new_epoch = self.w.team_reset()
        self.assertEqual(new_epoch, 2)
        self.assertEqual(self.w.objects, {})
        self.assertEqual(self.w.keyring, set())

    def test_locker_one_player_exclusivity_and_release(self):
        locker = "Fear_School:BP_Locker_2"
        self.w.observe(HOST, observe(objects={locker: dict(k="locker", p=pos(20), s=net.DS_CLOSE, v=1)}), True)
        self.w.observe(A, observe(20), False)
        self.w.observe(B, observe(22), False)

        # Simultaneous claim: A wins, B rejected with locker_occupied
        ack_a = self.w.apply_intent(A, dict(req_id=1, obj_id=locker, kind="locker", intent="locker_enter", args={}, epoch=1, expected_rev=1), False)
        ack_b = self.w.apply_intent(B, dict(req_id=1, obj_id=locker, kind="locker", intent="locker_enter", args={}, epoch=1, expected_rev=0), False)
        self.assertTrue(ack_a["ok"])
        self.assertFalse(ack_b["ok"])
        self.assertEqual(ack_b["code"], "locker_occupied")
        self.assertEqual(self.w.lockers[locker], A)
        self.assertFalse(self.w.snapshot()["mods"]["teammate_collision"])

        # A exits -> B can enter
        ack_exit = self.w.apply_intent(A, dict(req_id=2, obj_id=locker, kind="locker", intent="locker_exit", args={}, epoch=1, expected_rev=0), False)
        self.assertTrue(ack_exit["ok"])
        ack_b2 = self.w.apply_intent(B, dict(req_id=2, obj_id=locker, kind="locker", intent="locker_enter", args={}, epoch=1, expected_rev=0), False)
        self.assertTrue(ack_b2["ok"])
        self.assertEqual(self.w.lockers[locker], B)

    def test_upgraded_throw_lease_settle_early_and_5s_max_cap(self):
        self.w.observe(HOST, observe(-250, objects={BOX: item(False)}), True)
        self.w.observe(A, observe(0, held=BOX, objects={BOX: item(True)}), False)
        with patch.object(net.time, "monotonic", return_value=100.0):
            self.w.observe(A, observe(0, held="", objects={BOX: dict(item(False, 2), p=pos(100), throw_speed=1600)}), False)
        self.assertEqual(self.w.objects[BOX]["thrower"], A)

        # Keep moving at t=101.5 and t=103.0 -> extends past 2s settle up to 5s max cap!
        with patch.object(net.time, "monotonic", return_value=101.5):
            self.w.observe(A, observe(0, objects={BOX: dict(item(False, 3), p=pos(250), throw_speed=1200)}), False)
        self.assertEqual(self.w.objects[BOX]["thrower"], A)
        with patch.object(net.time, "monotonic", return_value=103.0):
            self.w.observe(A, observe(0, objects={BOX: dict(item(False, 4), p=pos(400), throw_speed=1200)}), False)
        self.assertEqual(self.w.objects[BOX]["thrower"], A)
        # Hard cap at t=105.0 (100.0 + THROW_LEASE_MAX)
        self.w.expire_impacts(105.0)
        self.assertNotIn("thrower", self.w.objects[BOX])

        # Second throw settles early when speed drops below settle threshold and stops moving
        self.w.observe(A, observe(400, held=BOX, objects={BOX: dict(item(True, 6), p=pos(400))}), False)
        with patch.object(net.time, "monotonic", return_value=200.0):
            self.w.observe(A, observe(400, held="", objects={BOX: dict(item(False, 7), p=pos(480), throw_speed=1500)}), False)
        self.assertEqual(self.w.objects[BOX]["thrower"], A)
        with patch.object(net.time, "monotonic", return_value=200.3):
            self.w.observe(A, observe(400, objects={BOX: dict(item(False, 8), p=pos(480), throw_speed=5)}), False)
        self.assertNotIn("thrower", self.w.objects[BOX])

    def test_guest_cart_claim_push_goods_and_checkout(self):
        cart = "Fear_Supermarket:BP_CartSpline_26"
        goods = {f"Fear_Supermarket:BP_Goods_{i}": dict(k="goods", p=pos(20 + i), s=0, v=1) for i in range(5)}
        self.w.observe(HOST, observe(map="Fear_Supermarket", objects={cart: item(0, 1, "cart"), **goods}), True)
        self.w.observe(A, observe(20, map="Fear_Supermarket", epoch=2), False)
        self.w.observe(B, observe(25, map="Fear_Supermarket", epoch=2), False)

        # Guest A claims cart; Guest B rejected with cart_busy
        ack_a = self.w.apply_intent(A, dict(req_id=1, obj_id=cart, kind="cart", intent="cart_claim", args={}, epoch=2, expected_rev=1), False)
        ack_b = self.w.apply_intent(B, dict(req_id=1, obj_id=cart, kind="cart", intent="cart_claim", args={}, epoch=2, expected_rev=0), False)
        self.assertTrue(ack_a["ok"])
        self.assertFalse(ack_b["ok"])
        self.assertEqual(ack_b["code"], "cart_busy")

        # Guest A pushes CurPos and loads goods
        ack_push = self.w.apply_intent(A, dict(req_id=2, obj_id=cart, kind="cart", intent="cart_push",
                                               args={"cur_pos": 42.5}, epoch=2, expected_rev=0), False)
        self.assertTrue(ack_push["ok"])
        self.assertEqual(self.w.objects[cart]["p"]["a"], 42.5)

        # Checkout before 5 goods rejected with cart_incomplete
        ack_early = self.w.apply_intent(A, dict(req_id=3, obj_id=cart, kind="cart", intent="cart_checkout",
                                                args={"required": 5}, epoch=2, expected_rev=0), False)
        self.assertFalse(ack_early["ok"])
        self.assertEqual(ack_early["code"], "cart_incomplete")

        for idx, gid in enumerate(goods, 10):
            ack_g = self.w.apply_intent(A, dict(req_id=idx, obj_id=cart, kind="cart", intent="cart_goods",
                                                args={"goods_id": gid, "action": "add"}, epoch=2, expected_rev=0), False)
            self.assertTrue(ack_g["ok"])

        # Checkout with 5 goods succeeds and sets supermarket flags
        ack_done = self.w.apply_intent(A, dict(req_id=20, obj_id=cart, kind="cart", intent="cart_checkout",
                                               args={"required": 5}, epoch=2, expected_rev=0), False)
        self.assertTrue(ack_done["ok"])
        self.assertTrue(self.w.flags["bAllFound"])
        self.assertTrue(self.w.flags["HumanFinishedSupermarket"])

        # Release lets Guest B claim
        self.w.apply_intent(A, dict(req_id=21, obj_id=cart, kind="cart", intent="cart_release", args={}, epoch=2, expected_rev=0), False)
        ack_b2 = self.w.apply_intent(B, dict(req_id=2, obj_id=cart, kind="cart", intent="cart_claim", args={}, epoch=2, expected_rev=0), False)
        self.assertTrue(ack_b2["ok"])

    def test_clean_host_leave_and_kick_immediate_goodbye(self):
        # Test 1: Host close() sends immediate goodbye("host_left") — no 45s wait!
        with tempfile.TemporaryDirectory() as tmp:
            a, b = SplitEndpoint(HOST), SplitEndpoint(A)
            a.other, b.other = b, a
            published = []
            now = 100.0
            with patch.object(net.time, "monotonic", lambda: now):
                h = net.Session(a, "", Path(tmp), lambda *_: None, json.dumps)
                g = net.Session(b, HOST, Path(tmp), lambda p, txt: published.append((p.name, txt)), json.dumps)
                h.frame, g.frame = observe(objects={KEY: item(False)}), observe(15)
                for _ in range(30):
                    now += 0.01
                    g.tick()
                    h.tick()
                h.close()
                with self.assertRaises(net.SessionClosed) as ctx:
                    g.tick()
                self.assertEqual(ctx.exception.reason, "host_left")
                self.assertEqual(g.disconnect_reason, "host_left")
                self.assertTrue(any('"goodbye": "host_left"' in txt or '"goodbye":"host_left"' in txt
                                    for name, txt in published if name == "replica.lua"))

        # Test 2: Host kick_peer("peer-1") sends immediate goodbye("kicked") and clears roster
        with tempfile.TemporaryDirectory() as tmp:
            a, b = SplitEndpoint(HOST), SplitEndpoint(A)
            a.other, b.other = b, a
            now = 100.0
            with patch.object(net.time, "monotonic", lambda: now):
                h = net.Session(a, "", Path(tmp), lambda *_: None, json.dumps)
                g = net.Session(b, HOST, Path(tmp), lambda *_: None, json.dumps)
                h.frame, g.frame = observe(objects={KEY: item(False)}), observe(15)
                for _ in range(30):
                    now += 0.01
                    g.tick()
                    h.tick()
                self.assertEqual(len(h.peers_summary()), 1)
                label = h.peers_summary()[0]["label"]
                ok, _ = h.kick_peer(label)
                self.assertTrue(ok)
                self.assertEqual(h.peers_summary(), [])
                with self.assertRaises(net.SessionClosed) as ctx:
                    g.tick()
                self.assertEqual(ctx.exception.reason, "kicked")

    def test_ipc_seq_drops_staleness_bak_fallback_rtt_and_sync_jsonl_scrubbing(self):
        with tempfile.TemporaryDirectory() as tmp:
            rt = Path(tmp)
            a, b = SplitEndpoint(HOST), SplitEndpoint(A)
            a.other, b.other = b, a
            now = 100.0
            with patch.object(net.time, "monotonic", lambda: now):
                h = net.Session(a, "", rt, lambda *_: None, json.dumps)
                g = net.Session(b, HOST, rt / "guest", lambda *_: None, json.dumps)
                (rt / "guest").mkdir()

                # Write observation with obs_seq=1, then obs_seq=4 -> 2 IPC drops detected
                f1 = observe(objects={KEY: item(False)}, token=h.token, obs_seq=1, lua_ts=10.0)
                h.source.write_text(json.dumps(f1), encoding="utf-8")
                self.assertIsNotNone(h.read_local(h.source, 512000))
                self.assertEqual(h.ack_seq, 1)
                self.assertEqual(h.ipc_drops, 0)

                # Test .bak fallback when primary observation.json is temporarily missing during swap
                h.source.unlink()
                f4 = observe(objects={KEY: item(False)}, token=h.token, obs_seq=4, lua_ts=10.5)
                Path(str(h.source) + ".bak").write_text(json.dumps(f4) + " ", encoding="utf-8")
                self.assertIsNotNone(h.read_local(h.source, 512000))
                self.assertEqual(h.ack_seq, 4)
                self.assertEqual(h.ipc_drops, 2)

                # Stale detection after IPC_STALE_SECONDS
                h.frame = f4
                g.frame = observe(15)
                for _ in range(30):
                    now += 0.02
                    g.tick()
                    h.tick()
                now += net.IPC_STALE_SECONDS + 0.5
                h.tick_world(now)
                self.assertTrue(h.ipc_stale)
                self.assertGreater(h.ipc_stats()["obs_age_ms"], 2000.0)

                # Ping/pong RTT tracking works across split stream
                for _ in range(40):
                    now += 0.03
                    g.tick()
                    h.tick()
                self.assertGreater(h.ipc_stats()["rtt_ms"], 0.0)

                # Verify [SYNC] JSONL log exists, has structured keys, and NEVER leaks raw 17-digit SteamIDs
                h.world.apply_intent(A, dict(req_id=99, obj_id=KEY, kind="item", intent="pickup_item",
                                             args={}, epoch=1, expected_rev=1), False)
                log_text = h.sync_log_path.read_text(encoding="utf-8")
                self.assertTrue(log_text.strip())
                self.assertNotIn(HOST, log_text)
                self.assertNotIn(A, log_text)
                records = [json.loads(line) for line in log_text.splitlines() if line.strip()]
                pickup = [r for r in records if r["event"] == "pickup_item"][-1]
                for field in ("epoch", "rev", "req_id", "obj_id", "before", "after", "outcome"):
                    self.assertIn(field, pickup)
                self.assertEqual(pickup["req_id"], 99)
                self.assertEqual(pickup["outcome"], "ok")

    def test_session_split_stream_intents_acks_force_death_gather_and_team_reset(self):
        door = "NeighborHouseContent:BP_Door_9"
        with tempfile.TemporaryDirectory() as tmp:
            a, b = SplitEndpoint(HOST), SplitEndpoint(A)
            a.other, b.other = b, a
            now = 100.0
            with patch.object(net.time, "monotonic", lambda: now):
                h = net.Session(a, "", Path(tmp), lambda *_: None, json.dumps)
                g = net.Session(b, HOST, Path(tmp), lambda *_: None, json.dumps)

                def step(count=35):
                    nonlocal now
                    for _ in range(count):
                        now += 0.01
                        g.tick()
                        h.tick()

                h.frame = observe(objects={KEY: item(False), door: dict(k="door", p=pos(20), s=net.DS_CLOSE, v=1)})
                g.frame = observe(15)
                step()

                # Guest sends door intent -> host applies DS_OPEN=0 -> ACK delivered to guest
                g.frame = observe(15, intents=[
                    dict(req_id=501, obj_id=door, kind="door", intent="set_door_state",
                         args={"state": net.DS_OPEN}, epoch=1, expected_rev=1)
                ])
                step()
                self.assertEqual(h.world.objects[door]["s"], net.DS_OPEN)
                self.assertEqual(g.view["objects"][door]["s"], net.DS_OPEN)
                self.assertTrue(any(ack["req_id"] == 501 and ack["ok"] for ack in g.recent_acks))

                # Guest calls force_death() -> host creates personal recovery for A
                ok, _ = g.force_death()
                self.assertTrue(ok)
                step()
                self.assertIn(A, g.view["recoveries"])
                self.assertEqual(g.view["recoveries"][A]["reason"], "force_death")

                # Host starts gather barrier, guest marks ready -> barrier transitions to proceeding
                ok_h, _ = h.request_gather("Act1_Basement_Main", boundary_id="A1-BASE", zone_id="zone-base")
                self.assertTrue(ok_h)
                step()
                self.assertEqual(g.view["barrier"]["state"], "waiting")
                ok_g, _ = g.request_gather("Act1_Basement_Main", boundary_id="A1-BASE", zone_id="zone-base")
                self.assertTrue(ok_g)
                step()
                self.assertEqual(h.world.barrier["state"], "proceeding")
                self.assertEqual(g.view["barrier"]["state"], "proceeding")

                # Guest cannot call team_reset; Host team_reset bumps epoch across split stream
                ok_guest_reset, _ = g.team_reset()
                self.assertFalse(ok_guest_reset)
                ok_host_reset, _ = h.team_reset()
                self.assertTrue(ok_host_reset)
                step()
                self.assertEqual(g.view["epoch"], 2)
                self.assertEqual(g.view["objects"], {})

    def test_bridge_req_id_disjoint_from_lua_intents(self):
        door = "NeighborHouseContent:BP_Door_11"
        with tempfile.TemporaryDirectory() as tmp:
            a, b = SplitEndpoint(HOST), SplitEndpoint(A)
            a.other, b.other = b, a
            now = 100.0
            with patch.object(net.time, "monotonic", lambda: now):
                h = net.Session(a, "", Path(tmp), lambda *_: None, json.dumps)
                g = net.Session(b, HOST, Path(tmp), lambda *_: None, json.dumps)
                h.frame = observe(objects={door: dict(k="door", p=pos(20), s=net.DS_CLOSE, v=1)})
                g.frame = observe(15)
                for _ in range(35):
                    now += 0.01
                    g.tick()
                    h.tick()

                # Guest Lua sends intent req_id=1 (door open)
                g.frame = observe(15, intents=[
                    dict(req_id=1, obj_id=door, kind="door", intent="set_door_state",
                         args={"state": net.DS_OPEN}, epoch=1, expected_rev=1)
                ])
                for _ in range(25):
                    now += 0.01
                    g.tick()
                    h.tick()
                self.assertEqual(h.world.objects[door]["s"], net.DS_OPEN)

                # Now guest clicks Pause -> Force Death and Gather (bridge-originated intents)
                ok_fd, _ = g.force_death()
                ok_g, _ = g.request_gather("Act1_Basement_Main", boundary_id="A1-BASE", zone_id="zone-a1")
                self.assertTrue(ok_fd and ok_g)
                self.assertGreater(g._local_req_seq, net.BRIDGE_REQ_ID_BASE)
                for _ in range(25):
                    now += 0.01
                    g.tick()
                    h.tick()
                # Must NOT collide with req_id=1 door ACK: both recovery and barrier MUST apply!
                self.assertIn(A, h.world.recoveries)
                self.assertEqual(h.world.recoveries[A]["reason"], "force_death")
                self.assertIsNotNone(h.world.barrier)
                self.assertIn(A, h.world.barrier["ready"])

    def test_cart_checkout_flags_latched_across_host_observe(self):
        cart = "Fear_Supermarket:BP_CartSpline_26"
        goods = {f"Fear_Supermarket:BP_Goods_{i}": dict(k="goods", p=pos(20 + i), s=0, v=1) for i in range(5)}
        self.w.observe(HOST, observe(map="Fear_Supermarket", objects={cart: item(0, 1, "cart"), **goods}), True)
        self.w.observe(A, observe(20, map="Fear_Supermarket", epoch=2), False)
        for idx, gid in enumerate(goods, 1):
            self.assertTrue(self.w.apply_intent(A, dict(req_id=idx, obj_id=cart, kind="cart", intent="cart_goods",
                                                        args={"goods_id": gid, "action": "add"}, epoch=2, expected_rev=0), False)["ok"])
        self.assertTrue(self.w.apply_intent(A, dict(req_id=10, obj_id=cart, kind="cart", intent="cart_checkout",
                                                    args={"required": 5}, epoch=2, expected_rev=0), False)["ok"])
        # Next tick: host cashbox still reports False before writeback — latched flags MUST survive!
        self.w.observe(HOST, observe(map="Fear_Supermarket",
                                     flags={"bAllFound": False, "HumanFinishedSupermarket": False}), True)
        self.assertTrue(self.w.flags["bAllFound"])
        self.assertTrue(self.w.flags["HumanFinishedSupermarket"])
        # Team reset clears latch
        self.w.team_reset()
        self.assertEqual(self.w.flags, {})
        self.assertEqual(self.w.latched_flags, {})

    def test_team_reset_preserves_checkpoint_and_emits_recoveries(self):
        self.w.observe(HOST, observe(81, checkpoint=True, checkpoint_pose=pos(81)), True)
        self.w.observe(A, observe(300), False)
        self.assertEqual(self.w.checkpoint, pos(81))
        new_epoch = self.w.team_reset()
        self.assertEqual(new_epoch, 2)
        self.assertEqual(self.w.checkpoint, pos(81))
        for who in (HOST, A):
            self.assertIn(who, self.w.recoveries)
            self.assertEqual(self.w.recoveries[who]["reason"], "force_death")
            self.assertEqual(self.w.recoveries[who]["spawn"], pos(81))
            self.assertFalse(self.w.recoveries[who]["acked"])

    def test_readded_object_clears_guest_tombstone_without_hash_drift(self):
        with tempfile.TemporaryDirectory() as tmp:
            a, b = SplitEndpoint(HOST), SplitEndpoint(A)
            a.other, b.other = b, a
            now = 100.0
            with patch.object(net.time, "monotonic", lambda: now):
                h = net.Session(a, "", Path(tmp), lambda *_: None, json.dumps)
                g = net.Session(b, HOST, Path(tmp), lambda *_: None, json.dumps)
                h.frame = observe(objects={KEY: item(False), BOX: item(False)})
                g.frame = observe(15)
                for _ in range(35):
                    now += 0.01
                    g.tick()
                    h.tick()
                self.assertIn(BOX, g.view["objects"])

                # Host removes BOX -> tombstone synced to guest
                h.world.remove_object(BOX)
                for _ in range(35):
                    now += 0.01
                    g.tick()
                    h.tick()
                self.assertNotIn(BOX, g.view["objects"])
                self.assertIn(BOX, g.view["removed"])

                # Host re-adds BOX -> host pops BOX from self.removed; guest must also clear BOX from removed
                h.world.observe(HOST, observe(objects={BOX: item(False)}), True)
                for _ in range(35):
                    now += 0.01
                    g.tick()
                    h.tick()
                self.assertIn(BOX, g.view["objects"])
                self.assertNotIn(BOX, g.view["removed"])
                self.assertEqual(g.view["state_hash"], h.world.snapshot()["state_hash"])

    def test_replica_flushes_new_acks_past_max_acks_history_plateau(self):
        with tempfile.TemporaryDirectory() as tmp:
            a, b = SplitEndpoint(HOST), SplitEndpoint(A)
            a.other, b.other = b, a
            publishes = []
            now = 100.0
            with patch.object(net.time, "monotonic", lambda: now):
                h = net.Session(a, "", Path(tmp), lambda p, txt: publishes.append((p.name, txt)), json.dumps)
                h.frame = observe(objects={KEY: item(False)})
                h.tick_world(now)
                # Fill recent_acks to MAX_ACKS_HISTORY (128)
                for rid in range(1, net.MAX_ACKS_HISTORY + 1):
                    h.world.apply_intent(HOST, dict(req_id=rid, obj_id="", kind="", intent="toggle",
                                                    args={}, epoch=1, expected_rev=0), True)
                h.frame = observe(objects={KEY: item(False)})
                now += 0.1
                h.tick_world(now)
                self.assertEqual(len(h.recent_acks), net.MAX_ACKS_HISTORY)
                count_before = sum(1 for name, _ in publishes if name == "replica.lua")

                # 129th ACK (len stays 128!): MUST flush replica.lua immediately without 2s wait!
                h.frame = observe(objects={KEY: item(False)}, intents=[
                    dict(req_id=net.MAX_ACKS_HISTORY + 1, obj_id="", kind="", intent="toggle",
                         args={}, epoch=1, expected_rev=0)
                ])
                now += 0.1
                h.tick_world(now)
                count_after = sum(1 for name, _ in publishes if name == "replica.lua")
                self.assertEqual(len(h.recent_acks), net.MAX_ACKS_HISTORY)
                self.assertEqual(count_after, count_before + 1)
                self.assertEqual(h.recent_acks[-1]["req_id"], net.MAX_ACKS_HISTORY + 1)

