import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

import diagnostics_export
import patch_install
import stability
import stability_ui


class CompatibilityEnvironmentTests(unittest.TestCase):
    def test_only_opt_in_adds_the_exact_vendor_value(self):
        base = {"KEEP": "yes"}
        disabled = stability.compatibility_environment(base)
        enabled = stability.compatibility_environment(base, enabled=True)
        self.assertIsNot(disabled, base)
        self.assertEqual(disabled, base)
        self.assertEqual(enabled, {"KEEP": "yes", "OPENSSL_ia32cap": ":~0x20000000"})
        self.assertEqual(base, {"KEEP": "yes"})

    def test_preserves_an_existing_windows_case_insensitive_override(self):
        base = {"openssl_IA32CAP": "custom", "KEEP": "yes"}
        self.assertEqual(stability.compatibility_environment(base, enabled=True), base)
        empty = {"OPENSSL_ia32cap": ""}
        self.assertEqual(stability.compatibility_environment(empty, enabled=True), empty)

    def test_launched_child_receives_opt_in_without_mutating_current_process(self):
        environment_before = dict(os.environ)
        base = {key: value for key, value in os.environ.items() if key.casefold() != "openssl_ia32cap"}
        result = subprocess.run(
            [sys.executable, "-c", "import os; print(os.environ['OPENSSL_ia32cap'])"],
            capture_output=True,
            text=True,
            check=True,
            env=stability.compatibility_environment(base, enabled=True),
        )
        self.assertEqual(result.stdout.strip(), ":~0x20000000")
        self.assertEqual(dict(os.environ), environment_before)


class DiagnosticsTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.apps = self.root / "steamapps"
        self.game = self.apps / "common" / stability.GAME_DIRECTORY
        self.saved = self.root / "HelloNeighbor" / "Saved"

    def write(self, path, text):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")

    def write_crash(self, crash_id, body):
        self.write(
            self.saved / "Crashes" / crash_id / "CrashContext.runtime-xml",
            f"<FGenericCrashContext><RuntimeProperties>{body}</RuntimeProperties></FGenericCrashContext>",
        )

    def test_build_and_crashes_are_reported_without_private_fields(self):
        self.write(self.apps / "appmanifest_521890.acf", '"AppState" { "buildid" "4340169" }')
        self.write(self.game / stability.GAME_EXECUTABLE, "fixture")
        self.write(self.game / stability.MOD_PAK, "fixture")
        self.write(self.game / stability.LOCAL_DXGI, "fixture")
        self.write_crash(
            "private-crash-id",
            "<EngineVersion>4.20.2-0+++UE4+Release-4.20</EngineVersion>"
            "<ErrorMessage>GameThread timed out waiting for RenderThread at SECRET PATH</ErrorMessage>"
            "<LoginId>SECRET LOGIN</LoginId>"
            "<IsAssert>true</IsAssert>",
        )
        self.write(self.saved / "Crashes" / "bad" / "CrashContext.runtime-xml", "<malformed")
        self.write(
            self.saved / "Crashes" / "entity" / "CrashContext.runtime-xml",
            "<!DOCTYPE a [<!ENTITY leak 'secret'>]><a>&leak;</a>",
        )

        report = stability.collect(
            self.game,
            saved=self.saved,
            environment={"OPENSSL_IA32CAP": "SECRET CUSTOM VALUE"},
        )

        self.assertEqual(report["steam"]["build_id"], "4340169")
        self.assertTrue(report["steam"]["executable_present"])
        self.assertTrue(report["steam"]["hn1mp_pak_present"])
        self.assertTrue(report["steam"]["local_dxgi_present"])
        self.assertEqual(report["startup_compatibility"]["inherited_status"], "different")
        self.assertEqual(
            report["crash_reports"],
            {"total": 3, "categories": {"render_thread_timeout": 1, "unreadable": 2},
             "engine_versions": ["4.20.2"]},
        )
        self.assertFalse(report["network_readiness"]["queried"])
        self.assertEqual(report["network_readiness"]["firewall_state"], "not_queried")
        output = json.dumps(report) + stability.format_report(report)
        for private in ("SECRET", "private-crash-id", str(self.root)):
            self.assertNotIn(private, output)
        self.assertIn("Firewall state was not queried.", stability.format_report(report))
        self.assertIn("underlying cause of the render-thread timeout is unknown", stability.format_report(report).casefold())

    def test_classifies_all_crash_categories_without_leaking_or_false_positives(self):
        cases = {
            "c-openssl": (
                "<ErrorMessage>Unhandled Exception: EXCEPTION_ACCESS_VIOLATION SECRET_OSSL</ErrorMessage>"
                "<PCallStack>libcrypto_1_1_x64 sha256_block_data_order</PCallStack>"
                "<CrashType>Crash</CrashType>",
                "startup_openssl_cpu_cap",
            ),
            "c-render": (
                "<ErrorMessage>GameThread timed out waiting for RenderThread SECRET_RT</ErrorMessage>"
                "<IsAssert>true</IsAssert>",
                "render_thread_timeout",
            ),
            "c-d3d": (
                "<ErrorMessage>Unreal Engine is exiting due to D3D device being lost (DXGI_ERROR_DEVICE_REMOVED) SECRET_GPU</ErrorMessage>",
                "graphics_device_error",
            ),
            "c-net": (
                "<ErrorMessage>SteamNetDriver failed to initialize: WSAECONNREFUSED SECRET_NET</ErrorMessage>",
                "network_connection_error",
            ),
            "c-mod": (
                "<ErrorMessage>Serial size mismatch loading z_HelloNeighborMultiplayer_p.pak SECRET_MOD</ErrorMessage>",
                "mod_asset_mismatch",
            ),
            "c-oom": (
                "<ErrorMessage>Ran out of memory allocating 536870912 bytes SECRET_OOM</ErrorMessage>",
                "out_of_memory",
            ),
            "c-oom-flag": (
                "<ErrorMessage>Fatal error SECRET_OOM2</ErrorMessage><bIsOOM>1</bIsOOM>",
                "out_of_memory",
            ),
            "c-av": (
                "<ErrorMessage>Unhandled Exception: EXCEPTION_ACCESS_VIOLATION reading address 0x00000010 SECRET_AV</ErrorMessage>",
                "access_violation",
            ),
            "c-null": (
                "<ErrorMessage>Accessed None trying to read property KeyActor SECRET_NULL</ErrorMessage>",
                "null_pointer",
            ),
            "c-assert": (
                "<ErrorMessage>Assertion failed: Actor != nullptr SECRET_ASSERT</ErrorMessage>"
                "<IsAssert>true</IsAssert>",
                "assertion",
            ),
            # False-positive guards: "room" must not match OOM, "shadow" must not match SHA,
            # skeletal mesh "Socket" must not match network error.
            "c-no-fp": (
                "<ErrorMessage>Unexpected state in Fear Room shadow AttachToSocket SECRET_UNCL</ErrorMessage>"
                "<IsAssert>false</IsAssert>",
                "unclassified",
            ),
        }
        for crash_id, (body, _) in cases.items():
            self.write_crash(crash_id, f"<EngineVersion> 4.20.2-release </EngineVersion>{body}")

        report = stability.collect(self.game, saved=self.saved, environment={})
        expected_counts = {}
        for _, expected_kind in cases.values():
            expected_counts[expected_kind] = expected_counts.get(expected_kind, 0) + 1
        self.assertEqual(report["crash_reports"]["total"], len(cases))
        self.assertEqual(report["crash_reports"]["categories"], expected_counts)
        self.assertEqual(report["crash_reports"]["engine_versions"], ["4.20.2"])

        rendered = json.dumps(report) + stability.format_report(report)
        self.assertNotIn("SECRET_", rendered)
        for crash_id in cases:
            self.assertNotIn(crash_id, rendered)
        self.assertNotIn(str(self.root), rendered)

    def test_utf16_doctype_and_entity_xml_are_rejected(self):
        utf16_dtd = '<?xml version="1.0" encoding="UTF-16"?><!DOCTYPE x [<!ENTITY s "SECRET">]><x>&s;</x>'
        target = self.saved / "Crashes" / "utf16" / "CrashContext.runtime-xml"
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(utf16_dtd.encode("utf-16"))
        entity_only = self.saved / "Crashes" / "ent" / "CrashContext.runtime-xml"
        entity_only.parent.mkdir(parents=True, exist_ok=True)
        entity_only.write_text("<! ENTITY s 'SECRET'><x/>", encoding="utf-8")

        report = stability.collect(self.game, saved=self.saved, environment={})
        self.assertEqual(report["crash_reports"]["categories"], {"unreadable": 2})
        self.assertNotIn("SECRET", json.dumps(report))

    def test_auto_discovers_an_alternate_steam_library(self):
        program_files = self.root / "Program Files (x86)"
        library = str(self.root).replace("\\", "\\\\")
        self.write(
            program_files / "Steam" / "steamapps" / "libraryfolders.vdf",
            f'"libraryfolders"\n{{\n"1"\n{{\n"path" "{library}"\n}}\n}}\n',
        )
        self.write(self.game / stability.GAME_EXECUTABLE, "fixture")
        self.write(self.apps / "appmanifest_521890.acf", '"BuildID" "123"')
        report = stability.collect(environment={
            "PROGRAMFILES(X86)": str(program_files),
            "LOCALAPPDATA": str(self.root),
            "OPENSSL_IA32CAP": ":~0x20000000",
        })
        self.assertEqual(report["steam"]["build_id"], "123")
        self.assertEqual(report["startup_compatibility"]["inherited_status"], "matches_workaround")
        self.assertEqual(report["crash_reports"]["total"], 0)

    def test_auto_discovers_legacy_libraryfolders_format(self):
        program_files = self.root / "Program Files (x86)"
        library = str(self.root).replace("\\", "\\\\")
        self.write(
            program_files / "Steam" / "steamapps" / "libraryfolders.vdf",
            f'"LibraryFolders"\n{{\n"TimeNextStatsReport" "0"\n"1" "{library}"\n}}\n',
        )
        self.write(self.game / stability.GAME_EXECUTABLE, "fixture")
        self.write(self.apps / "appmanifest_521890.acf", '"buildid" "456"')
        report = stability.collect(environment={
            "PROGRAMFILES(X86)": str(program_files),
            "LOCALAPPDATA": str(self.root),
        })
        self.assertEqual(report["steam"]["build_id"], "456")

    def test_absent_game_is_a_valid_read_only_report(self):
        report = stability.collect(self.game, saved=self.saved, environment={})
        self.assertFalse(report["steam"]["executable_present"])
        self.assertIsNone(report["steam"]["build_id"])
        self.assertEqual(report["startup_compatibility"]["inherited_status"], "unset")
        self.assertFalse(self.game.exists())
        self.assertFalse(self.saved.exists())

    def test_crash_context_signals_detect_gamestate_and_clock_jump_safely(self):
        self.write_crash(
            "c-mod-gs",
            "<GameStateName>BP_GameState_C</GameStateName>"
            "<SecondsSinceStart>818</SecondsSinceStart>"
            "<ErrorMessage></ErrorMessage>",
        )
        self.write_crash(
            "c-base-rt",
            "<GameStateName>GameState</GameStateName>"
            "<SecondsSinceStart>523</SecondsSinceStart>"
            "<ErrorMessage>LowLevelFatalError GameThread timed out waiting for RenderThread after 3343.74 secs</ErrorMessage>"
            "<IsAssert>true</IsAssert>",
        )
        self.write_crash(
            "c-secret-gs",
            "<GameStateName>SECRET_GS_NAME</GameStateName>"
            "<ErrorMessage>Fatal error</ErrorMessage>",
        )
        report = stability.collect(self.game, saved=self.saved, environment={})
        self.assertEqual(
            report["crash_context_signals"],
            {
                "modded_gamestate_crashes": 1,
                "base_gamestate_crashes": 1,
                "render_timeout_exceeds_uptime": 1,
            },
        )
        rendered = json.dumps(report) + stability.format_report(report)
        self.assertNotIn("SECRET_GS_NAME", rendered)
        self.assertIn("OS sleep/standby clock jump", rendered)

    def test_network_readiness_probe_is_sanitized_and_explains_per_app_choice(self):
        def fake_probe(_game, _env):
            return {
                "queried": True,
                "loopback_ready": True,
                "steam_running": False,
                "firewall_state": "enabled",
                "app_firewall_status": "blocked",
                "rule_counts": {
                    "inbound_allow": 0,
                    "inbound_block": 1,
                    "outbound_allow": 0,
                    "outbound_block": 1,
                },
                "secret_rule_name": "SHOULD_NOT_LEAK",
                "exe_path": r"C:\Users\alice\Secret\HelloNeighbor.exe",
            }

        report = stability.collect(
            self.game, saved=self.saved, environment={}, check_network=True, network_probe=fake_probe
        )
        net = report["network_readiness"]
        self.assertTrue(net["queried"])
        self.assertTrue(net["loopback_ready"])
        self.assertFalse(net["steam_running"])
        self.assertEqual(net["firewall_state"], "enabled")
        self.assertEqual(net["app_firewall_status"], "blocked")
        rendered = json.dumps(report) + stability.format_report(report)
        self.assertNotIn("SHOULD_NOT_LEAK", rendered)
        self.assertNotIn("alice", rendered)
        self.assertIn("explicit, per-app user choice", rendered)
        self.assertIn("inbound block=1", rendered)

    def test_firewall_profile_parser_and_rule_summary(self):
        self.assertEqual(stability._parse_firewall_profile_state("State     ON\r\n"), "enabled")
        self.assertEqual(stability._parse_firewall_profile_state("State     OFF\n"), "disabled")
        self.assertEqual(stability._parse_firewall_profile_state("unexpected"), "unknown")
        self.assertEqual(stability._parse_firewall_profile_state(None), "unavailable")
        self.assertEqual(stability._summarize_rule_counts({"inbound_allow": 1}), "allowed")
        self.assertEqual(stability._summarize_rule_counts({"inbound_block": 1}), "blocked")
        self.assertEqual(stability._summarize_rule_counts({"inbound_allow": 1, "outbound_block": 1}), "mixed")
        self.assertEqual(stability._summarize_rule_counts({}), "no_explicit_rule")

    def test_sanitize_report_strips_injected_private_fields(self):
        dirty = {
            "steam": {"build_id": r"C:\secret\path", "executable_present": True},
            "startup_compatibility": {"inherited_status": "CUSTOM_SECRET"},
            "crash_reports": {
                "total": 1,
                "categories": {"render_thread_timeout": 1, "LEAKED_KEY": 9},
                "engine_versions": ["4.20.2", "SECRET_VERSION"],
            },
            "extra": "TOP_SECRET",
        }
        cleaned = stability.sanitize_report(dirty)
        serialized = json.dumps(cleaned) + stability.format_report(cleaned)
        for bad in ("secret", "SECRET", "CUSTOM_SECRET", "LEAKED_KEY", "TOP_SECRET"):
            self.assertNotIn(bad, serialized)
        self.assertIsNone(cleaned["steam"]["build_id"])
        self.assertEqual(cleaned["startup_compatibility"]["inherited_status"], "unset")
        self.assertEqual(cleaned["crash_reports"]["engine_versions"], ["4.20.2"])


class DiagnosticsExportTests(unittest.TestCase):
    def test_bundle_combines_stability_traces_divergences_and_redacts_secrets(self):
        server_trace = [
            {
                "event_id": "evt-1",
                "seq": 10,
                "state_rev": 12,
                "session_id": "76561198000000001",
                "player_id": "76561198000000002",
                "act": 1,
                "boundary_id": "A1-DOOR",
                "item_id": "red_key",
                "expected_visibility": True,
                "actual_visibility": False,
                "outcome": "visibility_mismatch",
                "password": "SUPER_SECRET_PASSWORD",
                "resume_token": "SECRET_RESUME_TOKEN",
                "ip_address": "192.168.1.50:8765",
                "reason": r"Mismatch near C:\Users\alice\Game\file.uasset from 10.0.0.5 token=abc123",
            },
            {
                "event_id": "evt-2",
                "act": 1,
                "boundary_id": "A1-BASE",
                "transition_id": "tx-9",
                "event_type": "cutscene_barrier_timeout",
                "late_join_queued": True,
                "outcome": "timeout",
            },
            {
                "event_id": "evt-3",
                "act": 2,
                "boundary_id": "A2-ROUTES",
                "event_type": "water_state",
                "in_water": False,
                "water_wobble": True,
                "outcome": "water_leak",
            },
            {
                "event_id": "evt-4",
                "act": 3,
                "boundary_id": "F-MARKET",
                "event_type": "cart_checkout",
                "cart_count": 2,
                "expected_cart_count": 3,
                "outcome": "mismatch",
            },
            {
                "event_id": "evt-5",
                "act": 3,
                "boundary_id": "A3-BASE",
                "event_type": "force_death",
                "outcome": "deferred_missing_neighbor",
            },
        ]
        client_jsonl = "\n".join([
            json.dumps({
                "event_id": "evt-6",
                "client_rev": 10,
                "server_rev": 15,
                "expected_hash": "aaa",
                "actual_hash": "bbb",
                "outcome": "hash_mismatch",
            }),
            "{not valid json",
            json.dumps({
                "event_id": "evt-7",
                "story_neighbor_only": True,
                "neighbor_count": 2,
                "event_type": "second_neighbor_check",
            }),
            json.dumps({
                "event_id": "evt-8",
                "error_code": "connection_timeout",
                "reason": "firewall blocked host at alice@example.com",
            }),
            json.dumps({
                "event_id": "evt-9",
                "error_code": "build_mismatch",
                "reason": "UE4CC-Windows-123456 12345678-1234-1234-1234-1234567890ab",
            }),
        ])
        with tempfile.TemporaryDirectory() as tmp:
            trace_file = Path(tmp) / "client.jsonl"
            trace_file.write_text(client_jsonl, encoding="utf-8")
            bundle_path = Path(tmp) / "out" / "diag.json"

            dirty_report = {
                "steam": {"build_id": "4340169", "executable_present": True},
                "startup_compatibility": {"inherited_status": "different"},
                "crash_reports": {"total": 1, "categories": {"render_thread_timeout": 1}, "engine_versions": ["4.20.2"]},
                "custom_env": "SECRET_ENV_VALUE",
            }
            bundle = diagnostics_export.build_diagnostic_bundle(
                dirty_report,
                server_trace_events=server_trace,
                client_trace_events=trace_file,
                launch_options_status="-windowed -secret=SECRET_ARG",
                notes=r"Saw crash at C:\Users\alice\Desktop\log.txt password=NOTE_SECRET",
            )
            written = diagnostics_export.export_diagnostic_bundle(bundle_path, bundle)
            self.assertEqual(written, bundle_path)
            raw_json = bundle_path.read_text(encoding="utf-8")
            rendered = raw_json + "\n" + diagnostics_export.format_diagnostic_bundle(bundle)

        findings = bundle["trace_summary"]["findings"]
        for expected in (
            "item_visibility_mismatch",
            "state_hash_or_rev_mismatch",
            "cutscene_barrier_issue",
            "water_effect_leak",
            "supermarket_cart_mismatch",
            "force_death_failure",
            "second_neighbor_issue",
            "connection_or_firewall_issue",
            "late_join_or_reconnect_issue",
        ):
            self.assertIn(expected, findings)
        self.assertEqual(bundle["trace_summary"]["malformed_lines"], 1)
        self.assertEqual(bundle["trace_summary"]["severity"], "critical")
        self.assertTrue(bundle["remediation_hints"])

        for secret in (
            "SUPER_SECRET_PASSWORD",
            "SECRET_RESUME_TOKEN",
            "SECRET_ENV_VALUE",
            "SECRET_ARG",
            "NOTE_SECRET",
            "76561198000000001",
            "76561198000000002",
            "192.168.1.50",
            "10.0.0.5",
            "abc123",
            "alice@example.com",
            "UE4CC-Windows-123456",
            "12345678-1234-1234-1234-1234567890ab",
            r"C:\Users\alice",
        ):
            self.assertNotIn(secret, rendered)


class StabilityUIHelperTests(unittest.TestCase):
    def test_describe_setup_state_headless(self):
        empty = stability_ui.describe_setup_state("")
        self.assertEqual(empty["tone"], "ready")
        self.assertTrue(empty["prepare_enabled"])
        self.assertTrue(empty["remove_enabled"])

        exact = stability_ui.describe_setup_state(patch_install.LAUNCH_OPTIONS)
        self.assertEqual(exact["tone"], "ok")
        self.assertEqual(exact["prepare_label"], "Copy install option")

        wrapped = stability_ui.describe_setup_state(patch_install.prepare_safe("-windowed -log"))
        self.assertEqual(wrapped["state"], "configured_with_args")
        self.assertEqual(wrapped["remove_label"], "Copy restored args")
        self.assertIn("-windowed -log", wrapped["warnings_text"])

        legacy = stability_ui.describe_setup_state(
            'cmd.exe /c "set OPENSSL_ia32cap=:~0x20000000 & %command% -windowed"'
        )
        self.assertTrue(legacy["upgrade_available"])
        self.assertEqual(legacy["prepare_label"], "Copy upgraded option")

        blocked = stability_ui.describe_setup_state(
            patch_install.LAUNCH_OPTIONS + " " + patch_install.LAUNCH_OPTIONS
        )
        self.assertEqual(blocked["tone"], "error")
        self.assertFalse(blocked["prepare_enabled"])
        self.assertFalse(blocked["remove_enabled"])

    def test_copy_feedback_covers_clipboard_fallback_and_restore(self):
        self.assertIn("Ctrl+C", stability_ui.format_copy_feedback("prepare", False))
        self.assertIn("copied", stability_ui.format_copy_feedback("upgrade", True).casefold())
        self.assertIn("original arguments", stability_ui.format_copy_feedback("remove", True, restored_args="-windowed"))
        self.assertIn("clear", stability_ui.format_copy_feedback("remove", False).casefold())
        self.assertNotIn("Traceback", stability_ui.format_diagnostics_error())

    def test_verifier_regression_guards(self):
        # 1. Underscore-prefixed secret keys redacted
        for raw, secret in (
            ("wrong_password=MY_SUPER_SECRET", "MY_SUPER_SECRET"),
            ("resume_token=RES_SECRET_99", "RES_SECRET_99"),
            ("access_token: TOK_SECRET_88", "TOK_SECRET_88"),
            ("client_secret=CLI_SECRET_77", "CLI_SECRET_77"),
        ):
            scrubbed, _ = diagnostics_export.scrub_text(raw)
            self.assertNotIn(secret, scrubbed)

        # 2. Spaced Windows/UNC paths and forward-slash drive paths redacted completely
        for raw, leaked in (
            (r"C:\Program Files (x86)\Secret Dir\game.exe", "Secret Dir"),
            (r"\\myserver\Private Share\secret.txt", "Private Share"),
            ("C:/Users/alice/Desktop/secret.txt", "alice"),
            ("C:/Games/alice/secret.txt", "Games"),
        ):
            scrubbed, _ = diagnostics_export.scrub_text(raw)
            self.assertNotIn(leaked, scrubbed)

        # 3. Short real names and private session IDs are aliased
        ev = diagnostics_export.scrub_event({
            "player_id": "AliceRealName",
            "session_id": "my_private_sess",
            "actor": "host",
            "target_id": "p2",
        })
        self.assertNotEqual(ev["player_id"], "AliceRealName")
        self.assertNotEqual(ev["session_id"], "my_private_sess")
        self.assertEqual(ev["actor"], "host")
        self.assertEqual(ev["target_id"], "p2")

        # 4. Bool-as-int does not trigger numeric divergences or pass network count sanitization
        div = diagnostics_export.analyze_divergences([{
            "cart_count": False,
            "expected_cart_count": True,
            "client_rev": False,
            "server_rev": True,
            "story_neighbor_only": True,
            "neighbor_count": True,
        }])
        self.assertFalse(div["has_divergences"])
        sanitized_net = stability._sanitize_network_readiness({
            "queried": True,
            "rule_counts": {"inbound_allow": True, "inbound_block": 2},
        })
        self.assertEqual(
            sanitized_net["rule_counts"],
            {"inbound_block": 2, "outbound_allow": 0, "outbound_block": 0},
        )
        self.assertNotIn("inbound_allow", sanitized_net["rule_counts"])

        # 5. Non-finite floats dropped and export_diagnostic_bundle re-sanitizes dirty dicts
        nan_ev = diagnostics_export.scrub_event({
            "elapsed_ms": float("nan"),
            "state_rev": float("inf"),
            "seq": 3,
        })
        self.assertNotIn("elapsed_ms", nan_ev)
        self.assertNotIn("state_rev", nan_ev)
        self.assertEqual(nan_ev["seq"], 3)

        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "dirty.json"
            dirty = {
                "stability": {"custom_env": "DIRTY_ENV_SECRET"},
                "launch_options": "-windowed -token=DIRTY_ARG_SECRET",
                "trace_events": [{"event_id": "e1", "password": "DIRTY_PW_SECRET", "elapsed_ms": float("nan")}],
                "extra_leak": "DIRTY_EXTRA_SECRET",
                "notes": "wrong_password=DIRTY_NOTE_SECRET",
            }
            diagnostics_export.export_diagnostic_bundle(out, dirty)
            raw_json = out.read_text(encoding="utf-8")
            parsed = json.loads(raw_json, parse_constant=lambda c: (_ for _ in ()).throw(ValueError(c)))
            self.assertNotIn("extra_leak", parsed)
            for secret in ("DIRTY_ENV_SECRET", "DIRTY_ARG_SECRET", "DIRTY_PW_SECRET", "DIRTY_EXTRA_SECRET", "DIRTY_NOTE_SECRET"):
                self.assertNotIn(secret, raw_json)

    def test_assert_with_libcrypto_module_stays_assertion_not_openssl(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            saved = root / "Saved"
            crash_xml = saved / "Crashes" / "c1" / "CrashContext.runtime-xml"
            crash_xml.parent.mkdir(parents=True, exist_ok=True)
            crash_xml.write_text(
                "<FGenericCrashContext><RuntimeProperties>"
                "<CrashType>Assert</CrashType>"
                "<IsAssert>true</IsAssert>"
                "<ErrorMessage>Assertion failed: X</ErrorMessage>"
                "<PCallStack>libcrypto_1_1_x64</PCallStack>"
                "<Modules>libcrypto_1_1_x64.dll</Modules>"
                "<SecondsSinceStart>NaN</SecondsSinceStart>"
                "</RuntimeProperties></FGenericCrashContext>",
                encoding="utf-8",
            )
            report = stability.collect(root / "Missing", saved=saved, environment={})
            self.assertEqual(report["crash_reports"]["categories"], {"assertion": 1})
            self.assertEqual(report["crash_context_signals"]["render_timeout_exceeds_uptime"], 0)

    def test_probe_windows_app_firewall_handles_non_numeric_json(self):
        from unittest.mock import patch
        with patch.object(stability, "_run_readonly_command", return_value='{"inbound_allow": "oops"}'):
            self.assertEqual(stability._probe_windows_app_firewall(Path("fake.exe")), ("unavailable", None))
        with patch.object(stability, "_run_readonly_command", return_value='{"inbound_allow": true}'):
            self.assertEqual(stability._probe_windows_app_firewall(Path("fake.exe")), ("unavailable", None))


class VerboseCrashTests(unittest.TestCase):
    def test_details_are_opt_in_and_keep_raw_context_private(self):
        with tempfile.TemporaryDirectory() as directory:
            saved = Path(directory)
            crash = saved / "Crashes" / "PrivateCrashId" / "CrashContext.runtime-xml"
            crash.parent.mkdir(parents=True)
            crash.write_text(
                "<FGenericCrashContext><RuntimeProperties>"
                "<ErrorMessage>GameThread timed out waiting for RenderThread after 15.75 secs; private-data</ErrorMessage>"
                "<SecondsSinceStart>10</SecondsSinceStart><EngineVersion>4.20.2</EngineVersion>"
                "<CrashType>Assert</CrashType><GameStateName>GameState</GameStateName><IsAssert>true</IsAssert>"
                "</RuntimeProperties></FGenericCrashContext>",
                encoding="utf-8",
            )
            self.assertNotIn("recent_crashes", stability.collect(saved=saved, environment={}))
            report = stability.collect(saved=saved, environment={}, verbose=True)
        detail = report["recent_crashes"][0]
        self.assertEqual(detail["render_wait_seconds"], 15.75)
        self.assertEqual(detail["uptime_seconds"], 10)
        self.assertTrue(detail["assertion"])
        self.assertTrue(detail["reported_at_utc"].endswith("+00:00"))
        rendered = stability.format_report(report)
        self.assertIn("render wait seconds=15.75", rendered)
        self.assertNotIn("private-data", rendered)
        self.assertNotIn("PrivateCrashId", json.dumps(report))
        self.assertNotIn("recent_crashes", stability.sanitize_report(report))
