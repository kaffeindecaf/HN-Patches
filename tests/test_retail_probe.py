"""Automated verification suite for Kaffeins Patches read-only retail Lua probe."""

from __future__ import annotations

import json
from pathlib import Path
import re
import shutil
import subprocess
import unittest


REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPTS_DIR = REPO_ROOT / "probes" / "retail-loader" / "KaffeinsRetailProbe" / "Scripts"
MOCK_TEST_LUA = REPO_ROOT / "probes" / "retail-loader" / "tests" / "mock_probe_test.lua"

REQUIRED_MODULES = (
    "main.lua",
    "probe_trace.lua",
    "probe_snapshot.lua",
    "probe_hooks.lua",
    "sync_adapter.lua",
)

EXPECTED_BOUNDARIES = (
    "A1-INTRO",
    "A1-DOOR",
    "A1-BASE",
    "A1-EXIT",
    "A2-INTRO",
    "A2-ROUTES",
    "A2-EXIT",
    "A3-INTRO",
    "A3-HOUSE",
    "F-MARKET",
    "F-SCHOOL",
    "F-DARK",
    "A3-BASE",
    "FINALE-1",
    "FINALE-2",
)


def _discover_lua_runner() -> list[str] | None:
    """Find an available local Lua interpreter (native lua/luajit or cached node+fengari)."""
    for candidate in ("lua", "lua5.4", "lua5.3", "luajit"):
        exe = shutil.which(candidate)
        if exe:
            return [exe]

    node = shutil.which("node")
    if node:
        for cli_js in sorted(
            (REPO_ROOT / "work" / "retail-npm-cache").glob(
                "_npx/*/node_modules/fengari-node-cli/src/lua-cli.js"
            )
        ):
            if cli_js.is_file():
                return [node, str(cli_js)]

    fengari = shutil.which("fengari")
    if fengari:
        return [fengari]
    return None


def _run_lua(runner: list[str], args: list[str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [*runner, *args],
        cwd=str(REPO_ROOT),
        capture_output=True,
        text=True,
        timeout=20,
        check=False,
    )


def _reject_non_finite(token: str) -> None:
    raise ValueError(f"Non-standard JSON constant rejected: {token}")


class RetailProbeStaticContractTests(unittest.TestCase):
    """Pure-Python static, safety, and protocol-alignment tests (always run)."""

    def test_probe_files_exist_and_decode_utf8(self) -> None:
        for name in REQUIRED_MODULES:
            path = SCRIPTS_DIR / name
            self.assertTrue(path.is_file(), f"Missing Lua probe module: {path}")
            text = path.read_text("utf-8")
            self.assertGreater(len(text.strip()), 0)
        self.assertTrue(MOCK_TEST_LUA.is_file(), f"Missing Lua mock smoke test: {MOCK_TEST_LUA}")
        self.assertGreater(len(MOCK_TEST_LUA.read_text("utf-8").strip()), 0)

    def test_strict_readonly_safety_invariants(self) -> None:
        hooks_src = (SCRIPTS_DIR / "probe_hooks.lua").read_text("utf-8")
        main_src = (SCRIPTS_DIR / "main.lua").read_text("utf-8")
        adapter_src = (SCRIPTS_DIR / "sync_adapter.lua").read_text("utf-8")

        self.assertIn("M.ALLOW_LIVE_HOOKS = false", hooks_src)
        self.assertIn("local READ_ONLY = true", main_src)
        self.assertIn('M.ADAPTER_MODE = "read_only_stub"', adapter_src)

        # Ensure zero production Lua scripts call live UE4SS hook registration or mutating UE4 APIs
        forbidden_calls = (
            "RegisterHook(",
            "RegisterCustomEvent(",
            "ExecuteWithDelay(",
            "SetActorHiddenInGame(",
            "K2_DestroyActor(",
            "OpenLevel(",
            "ServerTravel(",
            "ExecuteConsoleCommand(",
        )
        for name in REQUIRED_MODULES:
            src = (SCRIPTS_DIR / name).read_text("utf-8")
            for forbidden in forbidden_calls:
                self.assertNotIn(
                    forbidden,
                    src,
                    f"Forbidden mutating/live-hook call {forbidden!r} found in {name}",
                )
            # No local absolute user paths or SteamID64s in source
            self.assertIsNone(re.search(r"[A-Za-z]:\\Users\\", src), f"User path found in {name}")
            self.assertIsNone(re.search(r"\b7656119\d{10}\b", src), f"SteamID64 found in {name}")

    def test_all_15_campaign_boundaries_and_v2_protocol_present(self) -> None:
        adapter_src = (SCRIPTS_DIR / "sync_adapter.lua").read_text("utf-8")
        self.assertIn('M.PROTOCOL_VERSION = "2.0.0"', adapter_src)
        self.assertIn("M.STEAM_APP_ID = 521890", adapter_src)
        self.assertIn('M.STEAM_BUILD_ID = "4340169"', adapter_src)
        self.assertIn("item_a1_red_key", adapter_src)
        for boundary in EXPECTED_BOUNDARIES:
            self.assertIn(f'"{boundary}"', adapter_src, f"Missing boundary {boundary} in sync_adapter.lua")

        # Cross-check directly against campaign_data.py when present
        try:
            import campaign_data
        except ImportError:
            return
        self.assertIn(f'M.PROTOCOL_VERSION = "{campaign_data.PROTOCOL_VERSION}"', adapter_src)
        for spec in campaign_data.BOUNDARY_LIST:
            self.assertIn(f'"{spec.boundary_id}"', adapter_src)
        item_ids = {item.item_id for item in campaign_data.ITEM_LIST}
        self.assertIn("item_a1_red_key", item_ids)

    def test_portable_lua_syntax_without_lua53_bitwise_operators(self) -> None:
        # Strip comments and double/single quoted string literals, then verify no Lua 5.3-only
        # bitwise operators (//, <<, >>, &, |) appear in executable Lua code.
        for name in REQUIRED_MODULES:
            lines = (SCRIPTS_DIR / name).read_text("utf-8").splitlines()
            for lineno, raw in enumerate(lines, 1):
                code = re.sub(r"--.*$", "", raw)
                code = re.sub(r'"(?:\\.|[^"\\])*"', '""', code)
                code = re.sub(r"'(?:\\.|[^'\\])*'", "''", code)
                for bad_op in ("//", "<<", ">>", "&", "|"):
                    self.assertNotIn(
                        bad_op,
                        code,
                        f"Non-portable Lua 5.3 operator {bad_op!r} at {name}:{lineno}: {raw}",
                    )

    def test_retail_classes_and_hook_contract_cross_reference(self) -> None:
        snap_src = (SCRIPTS_DIR / "probe_snapshot.lua").read_text("utf-8")
        hooks_src = (SCRIPTS_DIR / "probe_hooks.lua").read_text("utf-8")
        adapter_src = (SCRIPTS_DIR / "sync_adapter.lua").read_text("utf-8")

        required_classes = (
            "BP_GameInstance_C",
            "BP_WidgetStartMenu_C",
            "BPW_StartGame_C",
            "BP_HumanController_C",
            "BP_Human_C",
            "BP_Sosed_C",
            "BP_GameState_C",
            "BP_Key_Universal_C",
            "BP_Lock_Red_C",
            "BP_FlatSyncComponent_C",
            "BP_Water_C",
            "BP_WaterCube_C",
            "BP_CartSpline_C",
            "BP_HumanCashBox_C",
            "BP_Goods_1_C",
            "LevelSequenceActor",
            "BP_Act1_C",
            "BP_Act1_Basement_C",
            "BP_Act2_C",
            "BP_TeleportScene_C",
            "BP_ActionConfirmatorComponent_C",
        )
        for cls in required_classes:
            self.assertIn(f'"{cls}"', snap_src, f"Missing class {cls} in probe_snapshot.lua")

        # Every candidate hook must explicitly remain verified_runtime = false
        candidate_ids = re.findall(r'id\s*=\s*"([^"]+)"', hooks_src)
        verified_flags = re.findall(r"verified_runtime\s*=\s*(true|false)", hooks_src)
        self.assertGreaterEqual(len(candidate_ids), 20)
        self.assertTrue(all(flag == "false" for flag in verified_flags))

        # Every candidate sync_contract_op must exist in sync_adapter.M.ENDPOINTS
        endpoint_ops = set(re.findall(r'\["([^"]+)"\]\s*=\s*\{', adapter_src))
        hook_ops = set(re.findall(r'sync_contract_op\s*=\s*"([^"]+)"', hooks_src))
        self.assertTrue(
            hook_ops.issubset(endpoint_ops),
            f"Hook sync_contract_op(s) missing from sync_adapter.ENDPOINTS: {hook_ops - endpoint_ops}",
        )

        # Every candidate_hook_id referenced in sync_adapter must exist in probe_hooks.CANDIDATES
        cand_id_set = set(candidate_ids)
        for block in re.findall(r"candidate_hook_ids\s*=\s*\{([^}]*)\}", adapter_src, re.DOTALL):
            for ref in re.findall(r'"([^"]+)"', block):
                self.assertIn(ref, cand_id_set, f"Unknown candidate hook id {ref!r} in sync_adapter.lua")


class RetailProbeLuaRuntimeTests(unittest.TestCase):
    """Live Lua VM execution tests (skipped gracefully only when no Lua runner exists)."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.lua_runner = _discover_lua_runner()

    def _require_lua(self) -> list[str]:
        if not self.lua_runner:
            self.skipTest("No local Lua interpreter or cached fengari runtime available")
        return self.lua_runner

    def test_mock_lua_probe_suite_passes_and_emits_strict_jsonl(self) -> None:
        runner = self._require_lua()
        proc = _run_lua(runner, [str(MOCK_TEST_LUA)])
        combined = proc.stdout + "\n" + proc.stderr
        self.assertEqual(proc.returncode, 0, f"Lua runner failed:\n{combined}")
        self.assertNotIn("stack traceback:", combined, f"Uncaught Lua error:\n{combined}")
        self.assertIn("MOCK_PROBE_TEST_PASSED", proc.stdout, f"Missing pass marker:\n{combined}")

        jsonl_records: list[dict] = []
        for line in proc.stdout.splitlines():
            if line.startswith("JSONL_OUT:"):
                payload = line[len("JSONL_OUT:") :]
                parsed = json.loads(payload, parse_constant=_reject_non_finite)
                self.assertIsInstance(parsed, dict)
                jsonl_records.append(parsed)

        self.assertGreaterEqual(len(jsonl_records), 10)

        # Verify monotonic seq, unique event_ids, required trace correlation fields, and privacy
        last_seq = 0
        seen_ids: set[str] = set()
        for rec in jsonl_records:
            for req in ("event_id", "seq", "session_id", "act", "boundary_id", "transition_id", "event_type"):
                self.assertIn(req, rec, f"Missing required trace field {req} in {rec}")
            self.assertEqual(rec["source"], "retail_probe")
            self.assertEqual(rec["source_layer"], "ue4ss_readonly")
            self.assertGreater(rec["seq"], last_seq)
            last_seq = rec["seq"]
            self.assertNotIn(rec["event_id"], seen_ids)
            seen_ids.add(rec["event_id"])
            serialized = json.dumps(rec, allow_nan=False)
            self.assertNotIn("MUST_NOT_APPEAR", serialized)
            self.assertNotIn("Program Files", serialized)
            self.assertNotIn("76561198012345678", serialized)

        # Verify Red Key audit specifically flagged Code="Red" as hidden despite visible Yellow key
        rk_events = [r for r in jsonl_records if r["event_type"] == "red_key_audit"]
        self.assertEqual(len(rk_events), 1)
        self.assertEqual(rk_events[0]["item_id"], "item_a1_red_key")
        self.assertEqual(rk_events[0]["visibility"], "hidden")
        self.assertIs(rk_events[0]["visible"], False)
        self.assertRegex(rk_events[0]["state_hash"], r"^[0-9a-f]{18}$")
        self.assertNotEqual(rk_events[0]["state_hash"], "000000000000000000")

        # Verify emitted item_visibility_mismatch event preserved canonical revision in state_rev
        vis_events = [r for r in jsonl_records if r["event_type"] == "item_visibility_mismatch"]
        self.assertEqual(len(vis_events), 1)
        self.assertEqual(vis_events[0]["item_id"], "item_a1_red_key")
        self.assertEqual(vis_events[0]["state_rev"], 5)

        # Verify diff event hash is valid 18-char hex and changed from initial snapshot
        snap_evt = next(r for r in jsonl_records if r["event_type"] == "probe_snapshot")
        diff_evt = next(r for r in jsonl_records if r["event_type"] == "probe_diff")
        self.assertRegex(snap_evt["state_hash"], r"^[0-9a-f]{18}$")
        self.assertRegex(diff_evt["state_hash"], r"^[0-9a-f]{18}$")
        self.assertNotEqual(snap_evt["state_hash"], diff_evt["state_hash"])

    def test_emitted_jsonl_integrates_with_diagnostics_export(self) -> None:
        runner = self._require_lua()
        try:
            import diagnostics_export
        except ImportError:
            self.skipTest("diagnostics_export module not present")

        proc = _run_lua(runner, [str(MOCK_TEST_LUA)])
        self.assertIn("MOCK_PROBE_TEST_PASSED", proc.stdout)

        events = [
            json.loads(line[len("JSONL_OUT:") :], parse_constant=_reject_non_finite)
            for line in proc.stdout.splitlines()
            if line.startswith("JSONL_OUT:")
        ]
        bundle = diagnostics_export.build_diagnostic_bundle(
            stability_report={
                "steam": {
                    "app_id": 521890,
                    "build_id": "4340169",
                    "executable_present": True,
                    "hn1mp_pak_present": False,
                    "local_dxgi_present": False,
                },
                "startup_compatibility": {
                    "variable": "OPENSSL_ia32cap",
                    "verified_workaround_value": ":~0x20000000",
                    "inherited_status": "unset",
                },
                "crash_reports": {"total": 0, "categories": {}, "engine_versions": []},
            },
            client_trace_events=events,
        )
        findings = bundle["trace_summary"]["findings"]
        self.assertIn("item_visibility_mismatch", findings)
        self.assertIn("water_effect_leak", findings)
        self.assertIn("supermarket_cart_mismatch", findings)
        rendered = json.dumps(bundle, allow_nan=False)
        self.assertNotIn("MUST_NOT_APPEAR", rendered)
        self.assertNotIn("Program Files", rendered)

    def test_ring_buffer_and_instance_cap_and_throwing_uobjects(self) -> None:
        runner = self._require_lua()
        inline_lua = (
            "local trace = dofile('./probes/retail-loader/KaffeinsRetailProbe/Scripts/probe_trace.lua'); "
            "local snap = dofile('./probes/retail-loader/KaffeinsRetailProbe/Scripts/probe_snapshot.lua'); "
            "local emitted = 0; "
            "local tr = trace.new({ max_buffer = 3, emit_fn = function() emitted = emitted + 1 end }); "
            "for i = 1, 5 do tr:emit('tick', { count = i }) end; "
            "local evts = tr:get_events(); "
            "assert(emitted == 5 and #evts == 3 and evts[1].seq == 3 and evts[3].seq == 5, 'ring buffer mismatch'); "
            "tr:clear(); local r6 = tr:emit('after_clear', {}); "
            "assert(r6.seq == 6, 'seq must stay monotonic after clear'); "
            "local many = {}; "
            "for i = 1, 25 do "
            "  if i == 1 then "
            "    many[i] = { IsValid = function() return false end } "
            "  elseif i == 2 then "
            "    many[i] = setmetatable({ IsValid = function() return true end }, { __index = function() error('boom') end }) "
            "  else "
            "    many[i] = { IsValid = function() return true end, bHidden = false, Code = 'Red' } "
            "  end "
            "end; "
            "local res = snap.capture({ FindAllOf = function(c) if c == 'BP_Key_Universal_C' then return many end return nil end }, "
            "  { classes = {'BP_Key_Universal_C'}, max_instances_per_class = 4, hash_fn = trace.hash_table }); "
            "assert(res.counts.BP_Key_Universal_C == 25, 'total count must reflect all 25'); "
            "assert(#res.instances.BP_Key_Universal_C == 4, 'inspected instances must cap at 4'); "
            "assert(res.instances.BP_Key_Universal_C[1].valid == false, 'invalid UObject must be marked invalid'); "
            "assert(res.instances.BP_Key_Universal_C[2].valid == true, 'throwing prop getter must not crash'); "
            "io.write('BOUNDS_AND_RESILIENCE_OK\\n')"
        )
        proc = _run_lua(runner, ["-e", inline_lua])
        combined = proc.stdout + "\n" + proc.stderr
        self.assertEqual(proc.returncode, 0, combined)
        self.assertNotIn("stack traceback:", combined)
        self.assertIn("BOUNDS_AND_RESILIENCE_OK", proc.stdout, combined)

    def test_sync_adapter_matches_live_sync_engine_item_record_schema(self) -> None:
        runner = self._require_lua()
        try:
            import sync_engine
        except ImportError:
            self.skipTest("sync_engine module not present")

        engine = sync_engine.SyncEngine(session_id="sess-lab-1", lobby_id="lab-1", act=1)
        engine.add_player("p1", "Host", is_host=True, member_gen=1)
        engine.add_player("p2", "Guest", is_host=False, member_gen=1)
        engine.set_ready("p2", True)
        engine.start_session("p1")
        engine.item_op("p1", "pickup", "item_a1_red_key")
        red_key = engine.snapshot()["items"]["item_a1_red_key"]

        self.assertEqual(red_key["state"], "carried")
        self.assertIs(red_key["visible"], True)
        self.assertIs(red_key["visible_in_world"], False)
        self.assertIsInstance(red_key["revision"], int)

        inline_lua = (
            "local adapter = dofile('./probes/retail-loader/KaffeinsRetailProbe/Scripts/sync_adapter.lua'); "
            f"local canon = {{ item_a1_red_key = {{ state = {json.dumps(red_key['state'])}, "
            f"visible = {'true' if red_key['visible'] else 'false'}, "
            f"visible_in_world = {'true' if red_key['visible_in_world'] else 'false'}, "
            f"revision = {int(red_key['revision'])} }} }}; "
            "local obs_hidden_inv = { { class = 'BP_Key_Universal_C', code = 'Red', hidden = true, flat_mode = 'FM_Inventory', attached = false } }; "
            "local m_ok = adapter.detect_item_visibility_mismatch(obs_hidden_inv, canon); "
            "assert(#m_ok == 0, 'carried item in inventory must not false-positive'); "
            "local obs_ghost = { { class = 'BP_Key_Universal_C', code = 'Red', hidden = false, flat_mode = 'FM_World', attached = false } }; "
            "local m_bad = adapter.detect_item_visibility_mismatch(obs_ghost, canon); "
            f"assert(#m_bad == 1 and m_bad[1].state_rev == {int(red_key['revision'])}, 'ghost world key must flag with live revision'); "
            "io.write('LIVE_SYNC_ENGINE_SCHEMA_OK\\n')"
        )
        proc = _run_lua(runner, ["-e", inline_lua])
        combined = proc.stdout + "\n" + proc.stderr
        self.assertEqual(proc.returncode, 0, combined)
        self.assertNotIn("stack traceback:", combined)
        self.assertIn("LIVE_SYNC_ENGINE_SCHEMA_OK", proc.stdout, combined)

    def test_minimal_ue4ss_api_only_f10_and_no_static_find_object(self) -> None:
        runner = self._require_lua()
        inline_lua = (
            "local logs = {}; local scheduled = nil; local bound = 0; local cb = nil; "
            "print = function(m) logs[#logs+1] = tostring(m) end; "
            "Key = { F10 = 0x79 }; ModifierKey = { CONTROL = 0x11, ALT = 0x12 }; "
            "function RegisterKeyBind(k, m, fn) bound = bound + 1; cb = fn end; "
            "function ExecuteInGameThread(fn) scheduled = fn end; "
            "function FindAllOf(c) if c == 'BP_WidgetStartMenu_C' then return {{}} end return nil end; "
            "StaticFindObject = nil; "
            "local res = dofile('./probes/retail-loader/KaffeinsRetailProbe/Scripts/main.lua'); "
            "assert(res and res.loaded == true and bound == 1, 'expected single F10 bind'); "
            "cb(); assert(type(scheduled) == 'function', 'expected game-thread dispatch'); "
            "scheduled(); "
            "local joined = table.concat(logs, ''); "
            "assert(joined:find('BP_WidgetStartMenu_C: 1 non-default instance', 1, true)); "
            "assert(joined:find('Optional catch candidate lookup API is unavailable.', 1, true)); "
            "assert(joined:find('Game-thread probe finished.', 1, true)); "
            "io.write('MINIMAL_API_OK\\n')"
        )
        proc = _run_lua(runner, ["-e", inline_lua])
        combined = proc.stdout + "\n" + proc.stderr
        self.assertEqual(proc.returncode, 0, combined)
        self.assertNotIn("stack traceback:", combined)
        self.assertIn("MINIMAL_API_OK", proc.stdout, combined)


if __name__ == "__main__":
    unittest.main()
