"""Tests for the headless native-menu bridge (mods, patches, and in-menu multiplayer)."""

from __future__ import annotations

import importlib.util
import json
import os
from unittest.mock import Mock, patch
from pathlib import Path
import socket
import sys
import tempfile
import unittest

REPO_ROOT = Path(__file__).resolve().parents[1]
BRIDGE_PATH = REPO_ROOT / "native-menu" / "bridge" / "native_menu_bridge.py"

spec = importlib.util.spec_from_file_location("native_menu_bridge", BRIDGE_PATH)
assert spec and spec.loader
bridge_mod = importlib.util.module_from_spec(spec)
sys.modules["native_menu_bridge"] = bridge_mod
spec.loader.exec_module(bridge_mod)


def free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


class NativeMenuBridgeTests(unittest.TestCase):
    @unittest.skipUnless(os.name == "nt", "Win32 campaign slots")
    def test_disposable_campaign_slots(self):
        with tempfile.TemporaryDirectory() as temp:
            saves = Path(temp)
            existing = saves / "slot1.sav"
            existing.write_bytes(b"solo progress")
            slots = bridge_mod.CampaignSlots(saves)
            try:
                slots.protect("session")
                slots.protect("session")
                self.assertEqual(len(slots.handles), 3)
                for i in (1, 2, 3):
                    path = saves / f"slot{i}.sav"
                    with self.assertRaises(PermissionError):
                        path.read_bytes()
                    with self.assertRaises(PermissionError):
                        path.write_bytes(b"multiplayer")
            finally:
                slots.release()
            self.assertEqual(existing.read_bytes(), b"solo progress")
            self.assertEqual(list(saves.iterdir()), [existing])
            with existing.open("rb"):
                with self.assertRaises(OSError):
                    slots.protect("busy")
            self.assertFalse(slots.handles)

    def test_locked_state_file_recovers_on_heartbeat(self):
        for locked in (self.bridge.state_lua_path, self.bridge.state_json_path):
            written = []
            def write(path, data):
                if path == locked:
                    raise PermissionError("locked")
                written.append(path)
            with patch.object(bridge_mod, "atomic_write", side_effect=write):
                self.bridge.publish_state()
                self.assertEqual(len(written), 1)
                self.assertEqual(self.bridge._state_failures, {locked: 1})
            self.bridge.publish_state()
            self.assertFalse(self.bridge._state_failures)

    def test_guest_returns_to_menu_on_host_departure_or_timeout(self):
        for cause, reason in (("admit_revoked", "host_left"), ("timeout", "timeout"),
                              ("host_left", "host_left")):
            with self.subTest(cause=cause), patch.object(self.bridge, "publish_state"):
                session = Mock(host="76561198000000001", disconnect_reason=cause)
                session.tick.side_effect = TimeoutError("Host disconnected")
                self.bridge.coop = session
                self.bridge.steam_coop = True
                self.bridge.steam_match = Mock()
                self.bridge.poll_coop()
                self.assertIsNone(self.bridge.coop)
                self.bridge.steam_match.leave_current.assert_called_once()
                self.assertEqual(self.bridge.coop_disconnect_reason, reason)
                self.bridge.steam_match = None

    def test_emote_audio_plays_once_and_expires(self):
        events = []
        self.runtime_dir.mkdir(exist_ok=True)
        audio = bridge_mod.EmoteAudio(self.runtime_dir, events.append, events.append)
        audio.started -= 1
        audio.path.write_text("1")
        audio.poll(1)
        audio.path.write_text('1:35')
        audio.poll(2)
        audio.path.write_text("2")
        audio.poll(3)
        os.utime(audio.path, (1, 1))
        audio.poll(4)
        audio.path.write_text("../other.wav")
        audio.poll(5)
        self.assertEqual(events, ["billy_bounce.wav", 35, "she_buggin.wav", ""])

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.runtime_dir = self.root / "runtime"
        self.mods_dir = self.root / "Mods"
        self.mods_dir.mkdir(parents=True)
        (self.mods_dir / "KaffeinsTitleMenu" / "Scripts").mkdir(parents=True)
        (self.mods_dir / "KaffeinsTitleMenu" / "enabled.txt").write_text("", encoding="utf-8")
        (self.mods_dir / "CoolMod" / "Scripts").mkdir(parents=True)

        self.vdf_path = self.root / "localconfig.vdf"
        self.vdf_path.write_text(
            '"UserLocalConfigStore"\n{\n\t"Software"\n\t{\n\t\t"Valve"\n\t\t{\n\t\t\t"Steam"\n\t\t\t{\n\t\t\t\t"apps"\n\t\t\t\t{\n\t\t\t\t\t"521890"\n\t\t\t\t\t{\n\t\t\t\t\t\t"LaunchOptions"\t\t""\n\t\t\t\t\t}\n\t\t\t\t}\n\t\t\t}\n\t\t}\n\t}\n}\n',
            encoding="utf-8",
        )
        self.port = free_port()
        self.bridge = bridge_mod.NativeMenuBridge(
            self.runtime_dir,
            mods_dir=self.mods_dir,
            vdf_path=self.vdf_path,
            port=self.port,
        )
        self.bridge.config["server_address"] = f"127.0.0.1:{self.port}"

    def tearDown(self) -> None:
        self.bridge.stop_embedded_server()
        self.tmp.cleanup()

    @patch.object(bridge_mod, "active_steam_id", return_value="76561198000000001")
    @patch.object(bridge_mod, "http_json", side_effect=AssertionError("unexpected LAN request"))
    def test_direct_steam(self, http, identity):
        b = self.bridge
        for act, path in bridge_mod.STEAM_MAPS.items():
            b.config["host"]["act"] = act
            b.handle_command("steam_host", {})
            self.assertEqual(b.launch_command["map"], path)
            self.assertEqual(b.launch_command["options"], "listen")
            self.assertIsNone(b._embedded_server)
        for bad in ("", "127.0.0.1", "76561198000000001", "76561198000000002?listen",
                    "99999999999999999", "７６５６１１９８００００００００２"):
            b.handle_command("set_host_text", {"field": "steam_target", "value": bad})
            b.handle_command("steam_join", {})
            self.assertIsNone(b.launch_command)
        b.handle_command("set_host_text", {"field": "steam_target", "value": "76561198000000002"})
        b.handle_command("steam_join", {})
        self.assertEqual(b.launch_command["url"], "steam.76561198000000002:7777")
        self.assertNotIn("steam_target", b.config)
        b.launch_command["expires"] = 1
        self.assertIsNone(b.build_state()["launch_command"])
        b.config["features"]["multiplayer"] = False
        b.handle_command("steam_join", {})
        self.assertIsNone(b.launch_command)
        b.config["features"]["multiplayer"] = True
        identity.return_value = ""
        b.handle_command("steam_host", {})
        self.assertIsNone(b.launch_command)

    @patch.object(bridge_mod, "active_steam_id", return_value="76561198000000001")
    @patch.object(bridge_mod, "copy_text_to_clipboard", return_value=(True, ""))
    @patch.object(bridge_mod, "read_text_from_clipboard", return_value=(True, "  76561198000000002 \r\n"))
    def test_copy_and_paste_steam_id_commands(self, mock_read, mock_copy, mock_id) -> None:
        b = self.bridge
        b.handle_command("copy_steam_id", {})
        mock_copy.assert_called_once_with("76561198000000001")
        self.assertIn("Copied your Steam ID", b.status_message)

        b.handle_command("paste_steam_id", {})
        self.assertEqual(b.steam_target, "76561198000000002")
        self.assertIn("76561198000000002", b.status_message)

        mock_read.return_value = (True, "not-a-steam-id")
        b.handle_command("paste_steam_id", {})
        self.assertIn("valid 17-digit Steam ID", b.status_message)

        mock_id.return_value = ""
        mock_copy.reset_mock()
        b.handle_command("copy_steam_id", {})
        mock_copy.assert_not_called()
        self.assertIn("unavailable", b.status_message)

        mock_id.return_value = "76561198000000001"
        mock_copy.return_value = (False, "clipboard locked")
        b.handle_command("copy_steam_id", {})
        self.assertIn("Copy failed", b.status_message)

    def test_watch_process_uses_full_image_name(self) -> None:
        image = "HelloNeighbor-Win64-Shipping.exe"
        with patch.object(bridge_mod.subprocess, "check_output", return_value=f'"{image}","123","Console"') as task:
            self.assertTrue(bridge_mod.is_process_running(image))
            self.assertIn("CSV", task.call_args.args[0])
            self.assertFalse(bridge_mod.is_process_running("HelloNeighbor.exe"))

    def test_host_batch_is_ordered_and_not_replayed(self) -> None:
        commands = [
            ("set_host_text", {"field": "lobby_name", "value": "Test Room"}),
            ("cycle_host_option", {"option": "act", "delta": -1}),
            ("set_slider", {"id": "capacity", "value": 0.75}),
            ("cycle_host_option", {"option": "access_mode"}),
            ("set_slider", {"id": "neighbor_speed", "value": 1}),
            ("set_slider", {"id": "detection_range", "value": 0}),
        ]
        batch = {"pid": os.getpid(), "commands": [
            {"id": i, "action": action, "payload": payload}
            for i, (action, payload) in enumerate(commands, 1)
        ]}
        path = self.bridge.command_path
        path.write_text(json.dumps(batch), encoding="utf-8")
        self.assertTrue(self.bridge.process_command_file())
        self.assertFalse(self.bridge.process_command_file())
        state = json.loads(self.bridge.state_json_path.read_text(encoding="utf-8"))
        self.assertEqual(state["last_command_id"], 6)
        self.assertEqual(state["host"]["lobby_name"], "Test Room")
        self.assertEqual(state["host"]["act"], "Act 3")
        self.assertEqual(state["host"]["capacity"], 6)
        self.assertEqual(state["host"]["access_mode"], "password")
        self.assertEqual(state["modifiers"]["neighbor_speed_id"], "very_fast")
        self.assertEqual(state["modifiers"]["detection_range_id"], "relaxed")
        batch["commands"].append({"id": 7, "action": "host_lobby"})
        path.write_text(json.dumps(batch), encoding="utf-8")
        self.assertTrue(self.bridge.process_command_file())
        self.assertIsNotNone(self.bridge.session)
        self.bridge.handle_command("refresh_lobbies", {})
        self.assertEqual(self.bridge.lobbies[0]["name"], "Test Room")
        self.assertEqual(self.bridge.lobbies[0]["act"], "Act 3")
        self.assertEqual(self.bridge.lobbies[0]["capacity"], 6)

    def test_old_watch_commands_are_ignored(self) -> None:
        path = self.bridge.command_path
        path.write_text('{"id": 17, "action": "host_lobby"}', encoding="utf-8")
        os.utime(path, (1, 1))
        self.assertFalse(self.bridge.process_command_file(live=True))
        self.assertIsNone(self.bridge.session)

    def test_feature_and_modifier_toggles_persist(self) -> None:
        self.bridge.handle_command("toggle_feature", {"id": "emote_wheel"})
        self.assertTrue(self.bridge.config["features"]["emote_wheel"])
        self.bridge.handle_command("toggle_modifier", {"id": "second_neighbor"})
        self.assertTrue(self.bridge.config["modifiers"]["second_neighbor"])
        self.bridge.handle_command("toggle_modifier", {"id": "neighbor_speed"})
        self.assertEqual(self.bridge.config["modifiers"]["neighbor_speed"], "fast")

        # Reload into a new bridge instance to verify persistence
        reloaded = bridge_mod.NativeMenuBridge(
            self.runtime_dir, mods_dir=self.mods_dir, vdf_path=self.vdf_path, port=self.port
        )
        self.assertTrue(reloaded.config["features"]["emote_wheel"])
        self.assertTrue(reloaded.config["modifiers"]["second_neighbor"])
        self.assertEqual(reloaded.config["modifiers"]["neighbor_speed"], "fast")

        reloaded.handle_command("reset_defaults", {})
        self.assertFalse(reloaded.config["features"]["emote_wheel"])
        self.assertEqual(reloaded.config["modifiers"]["neighbor_speed"], "normal")

    def test_ue4ss_mod_toggle_and_core_protection(self) -> None:
        mods = {m["id"]: m for m in self.bridge.scan_ue4ss_mods()}
        self.assertTrue(mods["KaffeinsTitleMenu"]["enabled"])
        self.assertFalse(mods["CoolMod"]["enabled"])

        # Core mod cannot be disabled
        self.bridge.handle_command("toggle_ue4ss_mod", {"id": "KaffeinsTitleMenu"})
        self.assertTrue((self.mods_dir / "KaffeinsTitleMenu" / "enabled.txt").is_file())

        # Optional mod toggles on and off
        self.bridge.handle_command("toggle_ue4ss_mod", {"id": "CoolMod"})
        self.assertTrue((self.mods_dir / "CoolMod" / "enabled.txt").is_file())
        self.bridge.handle_command("toggle_ue4ss_mod", {"id": "CoolMod"})
        self.assertFalse((self.mods_dir / "CoolMod" / "enabled.txt").is_file())

    def test_steam_startup_patch_install_and_remove(self) -> None:
        self.assertFalse(self.bridge.inspect_startup_patch()["installed"])
        self.assertEqual(self.bridge.inspect_startup_patch()["state"], "available")
        self.bridge.handle_command("install_startup_patch", {})
        self.assertTrue(self.bridge.inspect_startup_patch()["installed"])
        self.assertEqual(self.bridge.inspect_startup_patch()["state"], "configured")
        self.assertTrue(self.vdf_path.with_suffix(".vdf.kaffeins.bak").is_file())

        self.bridge.handle_command("remove_startup_patch", {})
        self.assertFalse(self.bridge.inspect_startup_patch()["installed"])
        self.assertEqual(self.bridge.inspect_startup_patch()["state"], "available")

    def test_in_menu_multiplayer_host_browse_join_and_start(self) -> None:
        # Host creates lobby (auto-starts embedded server.py)
        self.bridge.config["player_name"] = "HostUser"
        self.bridge.handle_command("host_lobby", {})
        self.assertIsNotNone(self.bridge.session)
        assert self.bridge.session is not None
        lobby_id = self.bridge.session.lobby_id

        # Second bridge (guest) browses and joins the hosted lobby
        guest_dir = self.root / "guest_runtime"
        guest = bridge_mod.NativeMenuBridge(
            guest_dir, mods_dir=self.mods_dir, vdf_path=self.vdf_path, port=self.port
        )
        guest.config["player_name"] = "GuestUser"
        guest.config["server_address"] = f"127.0.0.1:{self.port}"
        guest.handle_command("refresh_lobbies", {})
        self.assertEqual(len(guest.lobbies), 1)
        self.assertEqual(guest.lobbies[0]["id"], lobby_id)

        guest.handle_command("join_lobby", {"lobby_id": lobby_id})
        self.assertIsNotNone(guest.session)
        guest.handle_command("toggle_ready", {})
        self.assertTrue(guest.session.ready)

        # Host starts match -> both host and guest receive launch_command
        self.bridge.handle_command("start_match", {})
        self.assertIsNotNone(self.bridge.launch_command)
        self.assertEqual(self.bridge.launch_command["map"], "Act1_Main")
        self.assertEqual(self.bridge.launch_command["options"], "listen")

        guest.poll_session()
        self.assertIsNotNone(guest.launch_command)
        self.assertEqual(guest.launch_command["role"], "guest")
        self.assertEqual(guest.launch_command["map"], "Act1_Main")

        # Publish state.lua + state.json
        self.bridge.publish_state()
        self.assertTrue((self.runtime_dir / "state.lua").is_file())
        data = json.loads((self.runtime_dir / "state.json").read_text(encoding="utf-8"))
        self.assertTrue(data["session"]["active"])
        self.assertEqual(len(data["session"]["players"]), 2)

    def test_act1_basement_selection_and_launch(self) -> None:
        self.bridge.config["player_name"] = "HostUser"
        # Act 1 -> Act 1 Basement
        self.bridge.handle_command("cycle_host_option", {"option": "act", "delta": 1})
        self.assertEqual(self.bridge.config["host"]["act"], "Act 1 Basement")
        self.bridge.handle_command("host_lobby", {})
        self.assertIsNotNone(self.bridge.session)
        assert self.bridge.session is not None
        lobby_id = self.bridge.session.lobby_id

        guest = bridge_mod.NativeMenuBridge(
            self.root / "guest_basement", mods_dir=self.mods_dir, vdf_path=self.vdf_path, port=self.port
        )
        guest.config["player_name"] = "GuestUser"
        guest.config["server_address"] = f"127.0.0.1:{self.port}"
        guest.handle_command("refresh_lobbies", {})
        self.assertEqual(guest.lobbies[0]["act"], "Act 1 Basement")
        guest.handle_command("join_lobby", {"lobby_id": lobby_id})
        guest.handle_command("toggle_ready", {})

        self.bridge.handle_command("start_match", {})
        assert self.bridge.launch_command is not None
        self.assertEqual(self.bridge.launch_command["act"], "Act 1 Basement")
        self.assertEqual(self.bridge.launch_command["map"], "Act1_Basement_Main")

        guest.poll_session()
        assert guest.launch_command is not None
        self.assertEqual(guest.launch_command["act"], "Act 1 Basement")
        self.assertEqual(guest.launch_command["map"], "Act1_Basement_Main")

    def test_gather_zone_waits_for_all_players_then_autoteleports(self) -> None:
        self.bridge.config["player_name"] = "HostUser"
        self.bridge.handle_command("host_lobby", {})
        assert self.bridge.session is not None
        lobby_id = self.bridge.session.lobby_id

        guest = bridge_mod.NativeMenuBridge(
            self.root / "guest_gather", mods_dir=self.mods_dir, vdf_path=self.vdf_path, port=self.port
        )
        guest.config["player_name"] = "GuestUser"
        guest.config["server_address"] = f"127.0.0.1:{self.port}"
        guest.handle_command("join_lobby", {"lobby_id": lobby_id})
        guest.handle_command("toggle_ready", {})
        self.bridge.handle_command("start_match", {})

        # First player reaches Fear Supermarket -> 1/2 waiting, no teleport yet
        self.bridge.handle_command("gather_enter", {
            "zone_id": "Fear_Supermarket",
            "label": "Fear Supermarket",
            "map_name": "Fear_Supermarket",
            "boundary_id": "F-MARKET",
        })
        self.assertIsNone(self.bridge.teleport_command)
        assert self.bridge.gather_state is not None
        self.assertEqual(self.bridge.gather_state["active"]["present_count"], 1)
        self.assertEqual(self.bridge.gather_state["active"]["total_required"], 2)

        # Second player sees 1/2 waiting on poll
        guest.poll_session()
        assert guest.gather_state is not None
        self.assertEqual(guest.gather_state["active"]["present_count"], 1)
        self.assertEqual(guest.gather_state["active"]["total_required"], 2)
        self.assertIsNone(guest.teleport_command)

        # Player leaves -> gather cleared
        self.bridge.handle_command("gather_leave", {"zone_id": "Fear_Supermarket"})
        self.assertIsNone(self.bridge.gather_state["active"])

        # Both players arrive -> auto-teleport triggered for both
        self.bridge.handle_command("gather_enter", {
            "zone_id": "Fear_Supermarket",
            "label": "Fear Supermarket",
            "map_name": "Fear_Supermarket",
            "boundary_id": "F-MARKET",
        })
        guest.handle_command("gather_enter", {
            "zone_id": "Fear_Supermarket",
            "label": "Fear Supermarket",
            "map_name": "Fear_Supermarket",
            "boundary_id": "F-MARKET",
        })
        assert guest.teleport_command is not None
        self.assertEqual(guest.teleport_command["map"], "Fear_Supermarket")
        self.assertEqual(guest.teleport_command["label"], "Fear Supermarket")

        self.bridge.poll_session()
        assert self.bridge.teleport_command is not None
        self.assertEqual(self.bridge.teleport_command["map"], "Fear_Supermarket")

    def test_shotgun_sound_hit_and_remote_sfx_bridge_wiring(self) -> None:
        session = Mock(host="", disconnect_reason="", goodbye_reason="", sent_map=True)
        session.shotgun_kill.return_value = (True, "Eliminated peer-1 with Pump Shotgun.")
        session.pop_sfx.return_value = ["pump_shotgun"]
        session.world = Mock(barrier=None)
        self.bridge.coop = session

        with patch.object(self.bridge, "_play_weapon_sfx", return_value=True) as play_sfx:
            self.bridge.handle_command("play_shotgun_sound", {"shells_left": 4})
            play_sfx.assert_called_once_with("pump_shotgun")
            session.broadcast_sfx.assert_called_once_with("pump_shotgun")

            self.bridge.handle_command("shotgun_hit", {
                "target_kind": "player",
                "target_id": "76561198000000002",
                "damage": 185,
                "fx": 1.0,
                "fy": 0.0,
            })
            session.shotgun_kill.assert_called_once_with("76561198000000002")

            play_sfx.reset_mock()
            self.bridge.poll_coop()
            play_sfx.assert_called_once_with("pump_shotgun")


if __name__ == "__main__":
    unittest.main()
