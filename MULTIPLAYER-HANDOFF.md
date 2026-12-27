# Kaffeins Patches — Multiplayer Swarm Handoff

This document records **everything changed** in this development pass, the **exact verified vs. unverified boundary**, every bug caught and resolved during adversarial QA, read-only Steam build `4340169` findings, and the **ordered step-by-step checklist** of the remaining work required to make multiplayer work inside the real retail Steam release of **Hello Neighbor** (App `521890`, build `4340169`, UE `4.20.2`).

## 1. Executive Summary

- Delivered a complete, tested **N-player (2, 3, 4+ players; default capacity 4, configurable 2–16)** host-authoritative synchronization engine (`protocol_version = "2.0.0"`, `mod_version = "0.2.0"`), canonical 15-boundary campaign catalog, access-control layer, generalized Force Death state machine, refactored headless+Tkinter desktop client, hardened stability/launch-option/diagnostic-bundle tooling, and an upgraded strictly read-only UE4SS Lua lab probe with a v2.0.0 sync-contract stub.
- Completed a **read-only** inspection of the installed Windows Steam Hello Neighbor directory (`z_HelloNeighborMultiplayer_p.pak`, `dxgi.dll`, vanilla assets, and 3 saved UE `4.20.2` crash reports) without modifying or copying any game or third-party files.
- Independent adversarial verification caught and verified fixes across all four implementation areas. Final suite: **`python -m unittest discover -s tests -v` -> Ran 109 tests in 27.673s, OK (0 failures, 0 errors, 0 skipped)** (including live Lua 5.3 VM mock tests via `node` + cached `fengari`).
- **Critical honesty boundary:** Zero prototype Python or Lua probe code has executed inside `HelloNeighbor-Win64-Shipping.exe`. Steam Online Subsystem identity, encrypted password transport, genuine immediate-friend verification, callable UE4 hook signatures, and 2P/3P retail playtests remain explicit future retail gates.

## 2. Complete Inventory of Changes

| File | Status | Owner | Summary of Changes |
| --- | --- | --- | --- |
| [campaign_data.py](campaign_data.py) | NEW | net-architect | Canonical catalog: 15 boundaries (`A1-INTRO`–`FINALE-2`), acts `1–3`, prerequisites, 23 items (incl. `item_a1_red_key` and 5 required + 3 decoy Fear Supermarket items), 41 world objects, 3 abilities, Finale requirements, Neighbor modifier bounds/presets. |
| [sync_engine.py](sync_engine.py) | NEW | net-architect | Host-authoritative N-player `SyncEngine`: canonical items with derived `visible`/`visible_in_world`/`render_mode`/`checksum`, atomic conflict handling, fallback item release, `state_rev`/`epoch`/SHA-256 `state_hash`/delta ring buffer (`256`), 15-boundary cutscene barrier coordinator, monotonic `A2-ROUTES` + pool drain, Fear Supermarket cart/checkout/reset, per-player water scoping, host-only Neighbor modifiers + Second Neighbor auto-suspension + dual-Neighbor catch dedup, Finale-1/2, `(scope, op, request_id)` idempotency cache, trace ring buffer (`512`). |
| [lobby_access.py](lobby_access.py) | NEW | net-architect | Open, Password Only (PBKDF2-SHA256 constant-time + atomic `5` attempts / `30.0s` rate limiter), Friends Only (host allowlist/blocklist, `MAX_ALLOWLIST_SIZE = 64`), protocol/build compatibility checks, browser query filtering. |
| [recovery.py](recovery.py) | UPDATED | net-architect | Generalized `PersonalRecovery` for N players with `member_gen`, `observe_dual_neighbor_catch`, `force_death_synthetic` resilience when Neighbor AI is absent, `global_reset_only` `UNAVAILABLE` reporting, `fail_catch` retry recovery, updated `unlock_transition()` outcomes. |
| [server.py](server.py) | UPDATED | net-architect | Backward-compatible v2.0.0 HTTP server: capacity `2..16` (default `4`), query-string parsing, full lease-expiry cleanup, strict JSON rejection (`parse_constant`, `_safe_finite_float`, `allow_nan=False`), live Friends Only eviction + `revoked_tokens`, all v2 endpoints, opt-in `FaultInjector` (OFF by default). |
| [app.py](app.py) | UPDATED | client-ui | Refactored into headless `ClientController` + thin 7-tab Tkinter `LobbyClient`: multi-slot inflight tracking, independent SHA-256 `state_hash` verifier, local item drift detector, `expected_rev`/`revision`/`visible_in_world`/`checksum` parity, Force Death idempotency, non-blocking `_InlinePromptDialog`, `FINALE_DEVICE_IDS` combobox, `default_catalog()` parity, live scrubbed `trace_provider` into `stability_ui`. |
| [stability.py](stability.py) | UPDATED | stability-diag | 11 crash categories (incl. UE4.20 `bIsOOM`/`IsAssert` `"1"`/`"true"`), `REMEDIATION_HINTS`, DTD/ENTITY & UTF-16 XML hardening, legacy `libraryfolders.vdf`, anonymous `crash_context_signals` (`BP_GameState_C` vs `GameState`, `render_timeout_exceeds_uptime`), opt-in read-only `--check-network` probe (loopback, Steam process, firewall profile, per-app aggregate rule counts), strict `sanitize_report()`. |
| [patch_install.py](patch_install.py) | UPDATED | stability-diag | Preserves strict `status`/`prepare`/`remove`; adds `inspect_options`, `prepare_safe`, `remove_safe`, `upgrade`, `summarize_options_status`; quote-aware `cmd.exe` vs `CommandLineToArgvW` validation (blocks `\r\n\0`, `%`, unbalanced/mid-token quotes, odd backslashes before `"`, unquoted `&|<>^()`, duplicate/malformed/legacy wrappers, conflicting `OPENSSL_ia32cap`); preserves user args across wrap/upgrade/undo. |
| [diagnostics_export.py](diagnostics_export.py) | NEW | stability-diag | Privacy-scrubbed bundle generator (`SCHEMA_VERSION = "1.0"`) & atomic JSON exporter: allowlist keys, secret/path/IP/SteamID/GUID/email/UE4CC scrubbing, identity aliasing, non-finite float rejection (`allow_nan=False`), caller-supplied bundle re-sanitization, JSON/JSONL ingestion, 9 divergence categories, remediation hints, CLI. |
| [stability_ui.py](stability_ui.py) | UPDATED | stability-diag | Backward-compatible `open_stability_tools(parent, *, trace_provider=None)`: threaded refresh/export with `<Destroy>` cancellation, immediate network-probe toggle honoring on export, clipboard `TclError` fallback, conflict warnings, upgrade/wrap/restore actions, headless-safe helpers. |
| [probes/retail-loader/KaffeinsRetailProbe/Scripts/main.lua](probes/retail-loader/KaffeinsRetailProbe/Scripts/main.lua) | UPDATED | retail-inspector | Strictly `READ_ONLY = true`, `ExecuteInGameThread` UE4SS lab probe; `Ctrl+Alt+F10` (full snapshot + JSONL + hooks), `Ctrl+Alt+F11` (diff), `Ctrl+Alt+F12` (hooks/plan). |
| [probes/retail-loader/KaffeinsRetailProbe/Scripts/probe_trace.lua](probes/retail-loader/KaffeinsRetailProbe/Scripts/probe_trace.lua) | NEW | retail-inspector | Pure-Lua deterministic JSONL encoder (NaN/Inf -> `null`, cycle/depth guards, sorted keys), portable 72-bit 3-lane digest, ring buffer (`256`), privacy scrubbing aligned with `diagnostics_export.py` (case-insensitive `OPENSSL_IA32CAP`). |
| [probes/retail-loader/KaffeinsRetailProbe/Scripts/probe_snapshot.lua](probes/retail-loader/KaffeinsRetailProbe/Scripts/probe_snapshot.lua) | NEW | retail-inspector | Bounded (`MAX_INSTANCES_PER_CLASS = 16`) read-only snapshots across 46 retail classes with Red Key, water, cart, cutscene summaries and `diff()`. |
| [probes/retail-loader/KaffeinsRetailProbe/Scripts/probe_hooks.lua](probes/retail-loader/KaffeinsRetailProbe/Scripts/probe_hooks.lua) | NEW | retail-inspector | Read-only `StaticFindObject` discovery across 25 candidate UE4 paths with `ALLOW_LIVE_HOOKS = false` and `verified_runtime = false` on all candidates. |
| [probes/retail-loader/KaffeinsRetailProbe/Scripts/sync_adapter.lua](probes/retail-loader/KaffeinsRetailProbe/Scripts/sync_adapter.lua) | NEW | retail-inspector | `read_only_stub` v2.0.0 contract spec: 15 boundaries, item bindings, endpoint specs, `state_rev`/`state_hash` evaluator, Red Key (`visible_in_world` + `revision`) / water / cart mismatch detectors, idempotent Force Death sequencer, `ready_for_live_bind = false`. |
| [probes/retail-loader/tests/mock_probe_test.lua](probes/retail-loader/tests/mock_probe_test.lua) | NEW | retail-inspector | Mock UE4SS Lua 5.3 test with mutation/forbidden-call traps (`0` mutations, `0` forbidden calls), 3-player scenarios, privacy/NaN/cycle checks. |
| `tests/test_*.py` | NEW / UPDATED | all + verifier | 10 test modules totaling **109 passing tests** (see Section 4). New files: `test_retail_probe.py` (10), `test_multiplayer_sync.py` (11), `test_cutscenes_nplayer.py` (6), `test_fault_injection.py` (5), `test_campaign_e2e.py` (1). Expanded: `test_client.py` (25), `test_server.py` (12), `test_recovery.py` (11), `test_stability.py` (19), `test_patch_install.py` (9). |
| Docs (`GOALS.md`, `CAMPAIGN-QA.md`, `README.md`, `RECOVERY.md`, `RETAIL-INTEGRATION.md`, `STABILITY.md`, `STEAM-MATCHMAKING.md`, `MULTIPLAYER-SYNC.md`, `MULTIPLAYER-HANDOFF.md`) | UPDATED / NEW | docs-planner | Cleaned UTF-8 BOMs & mojibake (`CAMPAIGN-QA.md`, `RETAIL-INTEGRATION.md`, `STEAM-MATCHMAKING.md`), synced every doc with real code/findings/counts, authored architecture & handoff docs, expanded future goals. |

## 3. Verified vs. Unverified Boundary Table

Never blur test layers. Every capability belongs to exactly one highest verified tier below:

| Area | [A] Standalone Python / `cmd.exe` Harness | [B] Mock Lua 5.3 VM (`fengari`) | [C] Read-Only Steam Build `4340169` Inspection | [D] Live In-Game Steam Build `4340169` |
| --- | --- | --- | --- | --- |
| N-player (2, 3, 4+) sync, items, Red Key visibility model, `state_hash` auto-resync | **VERIFIED** (unit + fault-injection + 3P/4P E2E) | **VERIFIED** (`sync_adapter.lua` stub vs live `ItemRecord`) | Inspected root-cause asset/RPC structure (`#9`) | **UNVERIFIED** |
| All 15 campaign cutscene/transition barriers, late-join queue, timeout fallback | **VERIFIED** (6 adversarial barrier tests + E2E) | Contract stub only | Inspected HN1MP `BP_GameState`/`BP_ActionConfirmatorComponent` | **UNVERIFIED** |
| Act 2 alternate routes, pool drain, Fear Supermarket cart, Finale-1/2 | **VERIFIED** (unit + E2E) | Cart mismatch detector verified | Inspected `BP_Act2`, `BP_CartSpline`, `BP_HumanCashBox` | **UNVERIFIED** |
| Strictly per-player water wobble | **VERIFIED** (3P overlap + drain + clear) | Leak detector verified | Inspected unoverridden `BP_WaterCube` (`FindHuman`) | **UNVERIFIED** |
| Force Death & dual-Neighbor catch dedup | **VERIFIED** (11 recovery + sync + E2E tests) | Request sequencer verified | Candidate symbols only (`verified_runtime = false`) | **UNVERIFIED** |
| Neighbor modifiers & Second Neighbor auto-suspension | **VERIFIED** (host-only, bounds, suspend/restore) | N/A | N/A | **UNVERIFIED** |
| Open / Password / Friends Only access & secrecy | **VERIFIED** (mock `steam_id`, PBKDF2, rate limit, live revocation) | N/A | `steam_api64.dll` & `WindowsEngine.ini` present | **UNVERIFIED** (no Steam auth tickets or `GetFriendRelationship` yet) |
| Stability diagnostics, crash classification, privacy scrubbing, `diagnostics_export` | **VERIFIED** (19 stability tests + live read-only scan) | JSONL ingestion into bundle **VERIFIED** | 3 Saved crash logs read (`2` render-timeout on `GameState`, `1` unclassified on `BP_GameState_C`); firewall read-only check (`2` inbound allow / `0` block) | **UNVERIFIED** (game launch & crash reproduction untested) |
| Steam launch-option wrapper (`patch_install.py`) | **VERIFIED** (9 tests incl. real `cmd.exe` quoting) | N/A | Build `4340169` & inherited `OPENSSL_ia32cap=:~0x20000000` seen | **UNVERIFIED** (Steam-to-game process inheritance untested) |
| Read-only UE4SS lab probe (`probes/retail-loader/`) | Static/safety checks **VERIFIED** | **VERIFIED** (`0` mutations, `0` forbidden calls) | Target class/path names scanned read-only | **UNVERIFIED** (no UE4SS installed; never run in game) |
| In-game Kaffeins Patches tab, Hello Neighbor UI theme, Emote Wheel, installer | Not built (desktop Tk prototype only) | N/A | `BPW_StartGame` / `Modding` entry point observed | **UNVERIFIED** |

## 4. Final Verification & Adversarial Bug-Check Results

### Final Test Run (Verified by `@verifier`, `#35`)

Command: `python -m unittest discover -s tests -v`
Result: **Ran 109 tests in 27.673s — OK (0 failures, 0 errors, 0 skipped)**

| Test Module | Count | Scope |
| --- | --- | --- |
| `tests/test_campaign_e2e.py` | 1 | Full linked 3P campaign (`A1-INTRO`–`FINALE-2`), 4th-player late join mid-`A2-INTRO`, `diagnostics_export` secrecy |
| `tests/test_client.py` | 25 | Headless `ClientController`, SHA-256 verifier, live 4P HTTP E2E, Tk flows, `#18`/`#25`/`#30` regressions |
| `tests/test_cutscenes_nplayer.py` | 6 | All 15 boundaries, staggered/disconnect/lease-expiry/timeout/late-join/stale-epoch/skip-after-ACK |
| `tests/test_fault_injection.py` | 5 | Access modes & secrecy, live revocation, build mismatch, 12-thread capacity race, malformed/huge-int payloads, ~100 ms RTT ±25 ms jitter + drops + replay |
| `tests/test_multiplayer_sync.py` | 11 | 2P/3P/4P Red Key races, auto-resync, cross-op `request_id`, 3P water, `A2-ROUTES`, cart, modifiers, dual-Neighbor, Force Death |
| `tests/test_patch_install.py` | 9 | Strict & safe prepare/upgrade/undo, real `cmd.exe` quote/trailing-backslash/delayed-expansion checks |
| `tests/test_recovery.py` | 11 | N-player `PersonalRecovery`, `member_gen`, synthetic tickets, dual-Neighbor dedup, `unlock_transition()` |
| `tests/test_retail_probe.py` | 10 | Static/safety invariants, live `node` + cached `fengari` Lua 5.3 VM mock execution, live `SyncEngine` schema parity, JSONL -> `diagnostics_export` |
| `tests/test_server.py` | 12 | v1+v2 routes, lease expiry, PBKDF2 rate limit, Friends Only revocation, `OverflowError` guards |
| `tests/test_stability.py` | 19 | All 11 crash categories, XML DTD/UTF-16 safety, firewall JSON guard, privacy redaction, identity aliasing, `allow_nan=False` |

### Adversarial Bugs Caught & Fixed During Swarm Review

- **`stability-diag` (caught `#13`, fixed `#14`, signed off `#15`):** Prefixed secret KV redaction (`wrong_password=`, `resume_token=`, etc.); spaced/forward-slash/UNC/multi-path redaction; strict identity aliasing allowlist; `bool`-as-`int` & non-numeric firewall JSON crash guards; non-finite float stripping (`allow_nan=False`); caller-supplied bundle re-sanitization; runtime `Assert` with `libcrypto` staying `assertion`; `math.isfinite()` clock-jump guard; mid-token quote blocking (`-a" "-b`); `export_bundle` honoring `check_network=True`.
- **`client-ui` (caught `#18`/`#25`, fixed `#19`/`#26`/`#30`, signed off `#20`/`#28`):** `tick()` waiting on in-flight `leave` up to `600ms`; `_handle_session_enter()` clearing prior lobby state; `ok_reconnect()` applying `snapshot` before `sync`; `request_force_death()` retaining pending ID on 5xx/`429` and syncing from `snapshot.recovery.latest_request`; `request_full_snapshot()` cancelling superseded poll; `_try_default_hash_verifier()` rejecting malformed snapshots; `_seq_counter` trace render key; password clearing on access switch; `lobby_not_found` clearing dead session; `FINALE_DEVICE_IDS` combobox + `default_catalog()["abilities"]` dict parity; `revision`/`visible_in_world`/`checksum` parity.
- **`retail-inspector` (caught `#27`, fixed `#29`, signed off `#31`):** `sync_adapter.lua` checking `visible_in_world` (fixing false positive on carried keys) and `revision` (with `rev` fallback); case-insensitive `OPENSSL_IA32CAP` redaction in `probe_trace.lua`.
- **`net-architect` (caught `#24`, fixed `#34`, signed off `#35`):** Friends Only `_authenticate()` live revocation + `revoked_tokens` + unspoofable `steam_id` validation on `/reconnect` (fixing list `TypeError`); `(scope, op, request_id)` cache namespacing; preserving `input_locked`/`camera_mode="catch"` for still-caught players across transitions/`retry_checkpoint`; `_safe_finite_float()` blocking `10**400` `OverflowError`; blocking queued late-joiner cart reset; `unlock_transition()` updating `last_outcome="started"`; `skip`-after-`ack` idempotency; atomic `reserve_password_attempt()` per `addr` (+ `steam_id`).

## 5. Read-Only Retail Findings Snapshot (Build `4340169`, UE `4.20.2`)

- **Local diagnostics (`python stability.py --check-network`):** Steam App `521890`, build `4340169`; retail exe, `z_HelloNeighborMultiplayer_p.pak`, and local `dxgi.dll` present; inherited `OPENSSL_ia32cap` matches `:~0x20000000`; loopback ready; Steam client running; Windows Firewall enabled with `2` inbound allow / `0` block rules for `HelloNeighbor-Win64-Shipping.exe`.
- **Saved crash logs (3 total, all `bIsOOM = 0`, redacted):**
  - `1` `unclassified` native crash (`IsAssert=false`, empty `ErrorMessage`, `SecondsSinceStart=818`, **`GameStateName=BP_GameState_C`** — HN1MP-only modded class).
  - `2` `render_thread_timeout` assertions (`LowLevelFatalError [Line: 1114] GameThread timed out waiting for RenderThread`, **`GameStateName=GameState`** — base engine, identical callstack offsets, reported wait exceeding `SecondsSinceStart`: `132791.62s` vs `22056s` and `3343.74s` vs `523s` — consistent with possible OS sleep/standby clock jump or idle GPU stall; unverified).
- **HN1MP architecture (`#9`):** `z_HelloNeighborMultiplayer_p.pak` (v5, 78 entries) + `Binaries/Win64/dxgi.dll` (MinHook proxy detouring 30+ C++ methods + `WINHTTP.dll`). Key root-cause evidence for Red Key (`BP_Key_Universal_C` in `NeighborHouseContent.umap`, no `bHiddenInGame`/`OnRep_` reconciliation), water (`BP_WaterCube` unoverridden), cutscenes (no epoch/barrier), Act 2 late join (split state), and Fear Supermarket (`BP_CartSpline` spline-only) is captured in [MULTIPLAYER-SYNC.md](MULTIPLAYER-SYNC.md) and [RETAIL-INTEGRATION.md](RETAIL-INTEGRATION.md).

## 6. Ordered Step-by-Step Checklist to Ship Real Retail Multiplayer

Follow these steps **in order** — do not skip earlier gates.

1. **Tooling & Clean Lab Setup**
   - Install the official **Hello Neighbor Mod Kit** via Epic Games (UE `4.20.x`) and re-run `tools\check-dev-environment.ps1 -ModKitPath ...`.
   - Maintain a clean Steam build `4340169` test copy separate from HN1MP (`z_HelloNeighborMultiplayer_p.pak` / `dxgi.dll`).
   - Verify whether UE `4.20.3` Mod Kit packages load cleanly in the shipping UE `4.20.2` binary. If C++ modules are required, verify the legacy VS 2017 (`v141`) toolchain requirement (`v141` is currently absent on this PC).
   - Keep `OPENSSL_ia32cap=:~0x20000000` tested via `patch_install.py prepare-safe` and confirm actual game-process inheritance in a Steam launch.

2. **Runtime Loading & Hook Confirmation Probe (Clean Single-Player + Isolated UE4SS Lab)**
   - Package and load `KaffeinsRetailProbe` through the Mod Kit **Modding** menu; confirm cold-launch execution and verify whether the Mod Kit exposes any main-menu startup hook.
   - In an isolated lab copy with UE4SS (do **not** touch the player's normal install), load `probes/retail-loader/KaffeinsRetailProbe/Scripts/main.lua` and run `Ctrl+Alt+F10` on the title screen, Modding menu, and Act 1.
   - Confirm live runtime signatures, player-scoping, and authority rules for all 25 candidate hooks in `probe_hooks.lua` (currently `verified_runtime = false`):
     - Act 1 Red Key (`BP_Key_Universal_C` in `NeighborHouseContent.umap`, `UFlatComponent::SetMode`, `BP_Human::PickUp`/`GetActorsInSlots`, `BP_Lock_Red::Open`).
     - Water (`BP_WaterCube` `BeginOverlap`/`EndOverlap`/`SetUnderWater`, `BP_Human::SetUnderWater`).
     - Cutscenes & Act 2 (`AHuman::PlayCutScene`, `BP_Act1_Basement`, `BP_Act2::FinishBasement`, `BP_Act2BasementBoxExit`/`HospitalBoxExit`).
     - Fear Supermarket (`BP_CartSpline_C`, `BP_HumanCashBox_C`, `BP_Goods_1..5_C`).
     - Force Death / Catch (`BP_Human::OnNeighborCatchPlayer`, `BP_Sosed::Catch`, `AHuman::Die` — confirm personal respawn without global reset!).

3. **Steamworks Lobby, Identity & P2P Transport Integration**
   - Verify active Online Subsystem (`OnlineSubsystemSteam` vs null/offline), App ID `521890`, logged-in Steam identity, and active NetDriver (`SteamNetDriver` vs IP vs Steam Networking Sockets P2P relay) from the loaded probe.
   - Wire real Steam session creation, public filtered browser (`Open` and `Password Only`), Steam overlay invites (warm + cold), and encrypted/authenticated credential transport (never put passwords, hashes, or tokens in lobby metadata).
   - Replace mock `steam_id` admission with real Steam auth tickets (`BeginAuthSession`) and host-side `ISteamFriends::GetFriendRelationship` checks for `Friends Only` (rejecting non-friends, guests' friends, blocked, and pending requests on join and reconnect).
   - Measure discovery, connection, and actor replication separately on LAN and two separate internet connections.

4. **Bind Sync Engine & Recovery to Verified UE4 Hooks**
   - Promote `sync_adapter.lua` (or its Mod Kit C++/Blueprint equivalent) from `read_only_stub` to a verified authority bridge implementing every mismatch class:
     - Authoritative item registry + `bHiddenInGame`/`SetVisibility`/attachment reconciliation for Act 1 Red Key and all objective items.
     - Host-owned `transition_id`/`epoch` cutscene barriers across all 15 boundaries with timeout fallback and late-join queueing.
     - Unified Act 2 checkpoint/route snapshot sync on join and reconnect.
     - Canonical Fear Supermarket cart item list synchronized independently of spline physics drift.
     - `OtherActor == LocalPawn` guard on `BP_WaterCube` overlap/post-process/audio.
     - Verified personal-catch Force Death binding (keeping `UNAVAILABLE` wherever only global reset exists).
     - Host-controlled Neighbor modifiers, Second Neighbor auto-suspension in scripted sequences, and dual-Neighbor catch dedup.
     - Finale-1 device/hit sync and Finale-2 defense-phase commit-once.

5. **In-Game Mod Menu & Hello Neighbor UI Theme**
   - Add the **Kaffeins Patches** tab to the main menu with **Mods**, **Modifiers**, **Tweaks**, and **Patches** groups (**Multiplayer**, **Emote Wheel**, **Neighbor Modifiers**, **Force Death**, **Stability Fixes**).
   - Implement modular registration (stable ID, defaults, dependency/conflict checks, restart-required notice, persistent toggles), pre-join host-modifier preview, original **Hello Neighbor**-themed panels referencing installed game assets by reference only, and the radial **Emote Wheel**.

6. **2-Player & 3-Player Retail QA Matrix Execution**
   - Run vanilla baselines for all 15 boundaries in [CAMPAIGN-QA.md](CAMPAIGN-QA.md).
   - Replay the 4 reported regressions first (Red Key visibility, water wobble, first basement cutscene, Fear Supermarket cart) with 2P and 3P `[KaffeinsRetailProbe][JSONL]` logs fed into `diagnostics_export.py`.
   - Test host-first, guest-first, 3P staggered, simultaneous triggers, mid-cutscene disconnects, Act 2 late join before/after hatch, ~100 ms RTT + jitter + packet loss, and controlled firewall-blocked failure paths.
   - Test `Friends Only` with 3 real Steam accounts (host, friend, non-friend/guest's-friend). Verify clean save isolation (never overwrite vanilla saves).

7. **Crash Triage & Performance Soak**
   - Reproduce and isolate the `BP_GameState_C` unclassified native crash separately from base `GameState` render-thread timeouts (test Modern Standby/sleep hypothesis and clean vs. modded comparison).
   - Test firewall-on vs. firewall-blocked behavior and `OPENSSL_ia32cap` inheritance separately.
   - Benchmark frame times and network bandwidth with 1 vs. 2 Neighbors across a full linked 2P/3P campaign soak.

8. **Packaging, Installer & Open-Source Release**
   - Build a clean installer that detects Steam build `4340169`, verifies compatibility, explains every change, and supports clean install, upgrade, and complete undo while preserving user saves and settings.
   - Confirm zero proprietary game binaries, cooked base-game content, Steamworks SDK binaries, or third-party mod assets appear in the repo or release package. Publish build instructions and verify fresh-checkout builds under [LICENSE](LICENSE) (MIT).

## 7. Known Caveats & Out-of-Scope Notes

- **No git commits yet:** Repository master branch is unborn; all swarm work lives directly in `c:\Users\jazep\OneDrive\Desktop\HN-Patches`.
- **`DEV_SETUP.md` (not owned in this pass):** Still retains a UTF-8 BOM and `rtk proxy` command prefixes on two lines; harmless functionally, safe to clean up later.
- **`work/` scratch artifacts:** Temporary inspection/npm-cache directories exist under `work/` (ignored/outside shipped files). Clean up before creating any public source archive.
- **Plain HTTP prototype:** `server.py` uses plain HTTP intended strictly for loopback or trusted private LAN prototype testing with test passwords — never expose it directly to the public internet.

## Follow-up verification

- Re-ran the 109-test baseline before changing the prototype.
- The server now returns the correct recorded result for a retried completed cutscene, even if a later cutscene has since finished.
- The client ignores delayed sync replies after applying a newer revision, backs off after a snapshot timeout, and verifies the session and player identity on reconnect.
- The diagnostics exporter accepts tagged UE4SS console logs directly. For a capture of up to 4 MiB, use **python diagnostics_export.py --client-trace UE4SS.log --text**.
- This remains a standalone multiplayer prototype. Playable Steam co-op requires a successful runtime loading probe and confirmed hook bindings.
