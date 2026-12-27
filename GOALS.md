# Kaffeins Patches goals

Build **Kaffeins Patches**, a fully open-source mod menu for the original Windows Steam release of **Hello Neighbor**. The menu is the shared entry point for independently selectable mods, gameplay modifiers, convenience tweaks, and bug-fix patches. Players (2, 3, and 4+ — without hardcoded 2-player limits) should be able to host or join a session, choose an act, and finish the campaign together through its cutscenes, puzzles, and minigames. Kaffeins Patches must provide its own fully open-source multiplayer implementation, independent of HN1MP. Own the lobby browser, session transport integration, player and campaign synchronization, and reconnect logic. Use existing multiplayer mods as references for behavior and bug reports and use the player's installed game content through the base game.

## Target platforms

- [ ] Ship first for the original Windows Steam game (App 521890), starting with build 4340169. Use Steam identity, invitations, and lobby membership for Friends Only. Define how to handle two unrelated players who are both friends of the host and verify that invitation and membership checks enforce the host's rules.
- [ ] Make Open and Password Only discoverable in the Steam lobby browser, with region filters where practical. Keep passwords out of publicly visible lobby data. Test each mode with independent Steam accounts.
- [ ] Revisit support for the Epic Games edition after the Steam release works. The Epic-hosted Mod Kit can be used to author and cook assets for Steam.

## Milestones

- [x] Set up a repeatable local development workflow with a documented build or launch command, automated tests, and an isolated way to test changes.
- [x] Build and test a standalone host/join prototype. Demonstrate open/password lobby flows and a late join receiving the current simulated checkpoint.
- [x] Audit the campaign and record a verification matrix for transitions, scares, minigames, and the reported regressions. See [CAMPAIGN-QA.md](CAMPAIGN-QA.md).
- [x] Verify a standalone reconnect through a temporary connection drop. Implement and test a standalone Force Death state model.
- [x] Add desktop stability diagnostics, a privacy-scrubbed diagnostic bundle exporter (`diagnostics_export.py`), and a guided, reversible Steam startup patch setup (`patch_install.py`). Verify the scoped process environment, quoted argument forwarding (including real `cmd.exe` tests), and custom launch-option protection.
- [x] Implement and verify an N-player (2, 3, 4+; configurable 2–16) standalone host-authoritative sync engine (`campaign_data.py`, `sync_engine.py`, `lobby_access.py`, `recovery.py`, `server.py`) and headless/Tkinter client (`app.py`) covering all 15 campaign boundaries, authoritative item/Red-Key visibility with `state_hash` auto-resync, cutscene barriers, Act 2 routes, Fear Supermarket cart, per-player water scoping, Force Death, Neighbor modifiers, and Finale-1/2. See [MULTIPLAYER-SYNC.md](MULTIPLAYER-SYNC.md).
- [x] Upgrade the strictly read-only UE4SS lab probe (`probes/retail-loader/KaffeinsRetailProbe/Scripts/`) with JSONL tracing, 46-class bounded snapshots, 25-path candidate hook discovery (`ALLOW_LIVE_HOOKS = false`), and a v2.0.0 `sync_adapter.lua` stub. Verified against mock Lua 5.3 VM (`fengari`) and `diagnostics_export.py`.
- [ ] Demonstrate synchronized in-game progress and an underwater camera effect that applies only to the affected player.
- [x] Record which checks ran in the prototype harness, mock Lua VM, read-only Steam inspection, and live Steam game. Use original interface assets in the standalone prototype. The first in-game milestone requires a host and a joining player to connect in the retail build and repeat the water test. See [MULTIPLAYER-HANDOFF.md](MULTIPLAYER-HANDOFF.md).

## Modular mod menu and installation

- [ ] Add a **Kaffeins Patches** tab to the game's main menu. Group modules under **Mods**, **Modifiers**, **Tweaks**, and **Patches**. Include **Multiplayer**, **Emote Wheel**, **Neighbor Modifiers**, **Force Death**, and **Stability Fixes**.
- [ ] Keep each feature in a separate module with a stable ID, its own settings and defaults, a compatibility check, and explicit enable/disable behavior. Register modules with the menu so adding a new module does not require rewriting existing features.
- [ ] Give each module an independent toggle, remember selections across restarts, and let players reset a module to its defaults. Show available, enabled, pending restart, and incompatible states. A stability preset can select recommended fixes while still exposing each individual patch.
- [ ] Declare dependencies and conflicts. Explain when a module requires another module, a new session, or a supported build. Preserve other modules and their settings when disabling, updating, or removing one module.
- [ ] Distinguish local settings from host-controlled gameplay settings. Show the host's modifiers to joining players before they enter, apply the same values to late joiners, and prevent clients from changing shared AI settings independently.
- [ ] Verify a clean launch with all modules disabled, each module enabled independently, and supported combinations of modules. Test invalid settings, upgrades, toggling during a session, and restoring default campaign behavior.
- [ ] Theme the in-game interface around **Hello Neighbor**. Reference existing UI assets from the player's installed game or the official Mod Kit and use the game's typography, palette, textures, and panel styling where available. Keep game assets out of the source repository and release package. Reuse the stock title-button typography, spacing, and black translucent trapezoid highlight from the installed game. The entry and its submenu must appear inside the native title menu. Verify idle, hover, selected, and pressed states and normal keyboard, mouse, and controller navigation. Verify the multiplayer browser and settings screens fit the surrounding menus in the Steam build.
- [ ] Show when a toggle takes effect. If a change requires a restart or would interrupt an active session, explain that before applying it.
- [ ] Package a straightforward installer that detects the Steam game, checks the supported build, and explains how to undo each change. Test a clean install, an upgrade, and removal. Preserve user saves and settings through each operation.
- [ ] Publish the project source, build instructions, and license. A fresh checkout should build using documented dependencies. Require an installed game to use its original content.

## Neighbor gameplay modifiers

- [ ] Add a **Neighbor Speed** module with slower, default, and faster settings. Start at the original speed and use safe bounds. Verify walking, chasing, pathfinding, catches, and animation at each setting, including ladders and scripted transitions.
- [ ] Add an optional **Second Neighbor** module for supported free-roam sections. Track each Neighbor separately and synchronize spawning, position, AI state, target changes, and catches from the host. A player caught near both Neighbors must still get one catch and one personal respawn.
- [ ] Keep a single designated story Neighbor for scripted cutscenes, puzzles, and minigame transitions. Suspend or clean up the extra Neighbor when these sequences require it, then restore the modifier in the next supported section. Show any restrictions in the menu before a session starts.
- [ ] Explore optional **Detection Range**, **Reaction Time**, and **Chase Persistence** modules after speed and Neighbor count work. Verify changed settings do not block escape, alter progression triggers, or leave stale AI state after disconnects or act transitions.
- [ ] Test each modifier in solo and co-op, with host and guest joining in either order. Verify late join, Force Death, save/load, and cutscene correctness with modifiers off and with each supported combination. Record performance with one versus two Neighbors.

## Hosting and finding games

- [x] Add the in-game Steam lobby browser, act selection, invitations, and the three access mode controls. Verify Steam lobby creation and launch request generation on one account, and test protected admission locally. Sending and accepting invitations, guest rejection, relay connection, and gameplay still require a cross-account retail trial.

- [ ] Verify on two clean Steam installations with Kaffeins Patches and its documented dependencies. HN1MP must be absent on both machines, including its PAK, DLL, launcher, and backend. Host and join a lobby, select an act, play through a checkpoint, and reconnect using Kaffeins Patches alone.
- [ ] Let the host select the starting act when creating a session. Show the selected act and session status to joining players before they connect.
- [ ] Offer **Steam Friends Only**, **Password Only**, and **Open** when creating a server. Verify that only the host's Steam friends can enter a friends-only session, a password-protected session requires the correct password, and an open session can be joined without either condition.
- [ ] Make sessions easy to find and join from the multiplayer menu. Support Steam friend invites and searchable or filterable discovery for games visible to the player. Show the host, act, player count, access mode, and build compatibility in the browser.
- [ ] Report connection errors in the menu and support retry or cancellation. Test a wrong password, a full session, incompatible builds, a host disconnect, and a connection blocked by a firewall. Keep the menu usable through each failure.

## Campaign synchronization

- [ ] Keep shared puzzle and checkpoint state on the host. Synchronize doors, movable and carried items, inventory changes that affect progression, Neighbor behavior, objectives, cutscenes, and transitions where both/all players depend on the result.
- [ ] Complete every act with two players (and repeat with 3+ players) and check every mandatory cutscene, basement transition, and minigame. Test each trigger with the host first, a guest first, staggered arrivals, and all players arriving together. All players should reach the next playable state without crashes or progression softlocks.
- [ ] Play the first basement cutscene from start to finish on all machines. Verify the scene begins and ends once and returns all players to gameplay at the correct checkpoint.
- [ ] Join a session already in **Act 2**, including before and after a progression trigger. Verify the joining player receives current objectives, items, doors, and checkpoint state and that all players can advance. Test a reconnect and a join during a cutscene or minigame. If gameplay cannot accept a join mid-sequence, queue entry at a safe checkpoint and show the player what is happening.
- [ ] In **Fear Supermarket**, have each player place items into the cart. Verify that all players see the same visible items and that checkout uses the same item state. Repeat after reconnecting.
- [ ] Enter and exit water as host, then as guest. Only the player in water should get the corresponding wobble. Verify the effect clears correctly on exit, respawn, and level transition. Test players entering at different times.

## Player recovery

Retail progress (2026-12-27). An isolated build 4340169 Act 1 run with Steam disabled read back both new Settings labels. Scripted Tab and Enter navigation opened Force Death, triggered a successful personal teleport and catch notification, and restored the Settings screen. The F6 action also succeeded in a separate run. Physical input, full stock catch presentation and two-account Steam recovery remain unverified. Automated tests cover competing pickups, disconnect cleanup, barrier departures, overlapping catches, failed teleport retries and short remote respawn snaps.

- [x] Add source-backed **Force Death** and **Multiplayer Settings** pages to the native pause Settings panel. Cover solo/host personal recovery, guest gating, and host kick confirmation against current Unreal connections in the Lua mock. Verify the controls and a real guest kick in Steam.

- [ ] Add a **Force Death** action to the in-game pause menu with a short description: "Simulate being caught by the Neighbor." The action must be usable if movement is stuck or the Neighbor is nearby and fails to catch the player.
- [ ] Have the host process a request for the requesting player only, through the same authoritative catch and respawn path that runs when the Neighbor catches them. Use the normal catch presentation and respawn outcome for that context. Do not reload the team's checkpoint, restart the act, roll back shared puzzles, or respawn other players. If a sequence normally requires a global reset, queue personal recovery until a safe moment or explain why it cannot run there.
- [ ] Clear stale movement, interaction, camera, cutscene, and carried-item ownership state associated with the caught player according to the game's catch rules. Ensure a missing or stuck Neighbor AI actor cannot block the recovery action.
- [ ] Test host and guest recovery, duplicate and simultaneous requests, requests while already caught, recovery underwater or holding an objective item, and recovery during a transition. Require exactly one catch and spawn per accepted request, input back after the catch, and preserved shared state for the other players.

## Smooth multiplayer and bug-fix candidates

- [ ] Playtest teammate knockdowns and selected-item drops from hard throws in both host and guest directions. The host validates the moving prop and sends one short recovery effect per impact. Automated tests cover slow drops, cinematic immunity, temporary throw ownership, and synchronized drops.

- [ ] Keep local movement responsive and interpolate remote players and eligible moving objects. Test stairs, ladders, crouching, water crossings, jumps, knockback, and respawn snaps. Verify cameras and input modes belong to the correct player.
- [ ] Test multiple players grabbing the same item, arriving at a trigger together, or disconnecting while holding a key. Resolve each change once on the host and safely release abandoned interaction locks and objective items.
- [ ] Test controls after menus, skip requests, catch animations, cinematics, and level streaming. Restore input, camera, and audio state after each transition. Recover cleanly if a client arrives late or its loading screen lasts longer.
- [ ] For important transitions, track a host-owned sequence identifier and client readiness. Test a delayed client, a duplicate notification, and a reconnect arriving between cutscene start and completion. Make retries safe and put a clear time limit on waiting.
- [ ] Test Neighbor target switching, line of sight, doors, hiding places, and catches with players apart as well as together. Ensure one player can recover from getting stuck without pulling others out of play.
- [ ] Test movement and interactions with approximately 100 ms round-trip latency, jitter, and intermittent loss as well as on LAN. Record hitching, visible corrections, session interruptions, and any divergence. Set release thresholds using measured baseline playtests.
- [x] Provide host and client diagnostics with session, act, transition, and event IDs in the standalone prototype and read-only Lua trace schema (`SyncEngine.get_diagnostics`, `diagnostics_export.py`, `probe_trace.lua`). Retail runtime trace capture remains open below.

## Stability fixes

- [ ] Investigate commonly reported crashes by reproducing them on the supported build and checking crash logs. Track the conditions each fix addresses. Distinguish startup compatibility, render-thread stalls (including verifying the Modern Standby/sleep clock-jump hypothesis on base `GameState` reports), modded native crashes (`BP_GameState_C`), and connection failures in the diagnosis.
- [ ] Build an easy-to-use Steam patch setup that detects the game and build, shows the symptom and evidence for each available fix, checks for conflicts with existing settings, and gives a clear undo path. Verify apply, restart, and removal for each fix separately. Keep unverified fixes in the backlog until a repeatable case supports them.
- [ ] Put confirmed, compatible fixes behind the **Stability Fixes** toggle. Verify that the publisher's documented `OPENSSL_ia32cap` startup workaround can reach a Steam-launched game process when enabled. This PC already has the documented value at machine scope, and the development shell inherits it. Test toggle behavior without changing global environment settings. [tinyBuild startup support](https://tinybuild.theymes.com/hc/en/hello-neighbor/articles/pc-the-game-crashes-at-start-17)
- [ ] Reproduce the reported crash pattern with and without the firewall allowing Hello Neighbor network access. Handle blocked connections gracefully and provide specific diagnostics. Any firewall exception must be an explicit, per-app user choice. The publisher's offline startup workaround and the modded-session connection issue need separate test runs. [tinyBuild startup support](https://tinybuild.theymes.com/hc/en/hello-neighbor/articles/pc-the-game-crashes-at-start-17)
- [ ] Repeat hosting, joining, act transitions, exits, and reconnects with the fixes enabled, then run a longer playtest before marking a build stable.

## Emote wheel

Retail playtest progress (2026-12-27). B opens the two-slot picker. Movement cancels playback. Act 1 readback confirmed both cooked clips advancing on a simulated teammate. The initiating player stays in first person and hears the local track. Proximity gain and timeout have automated coverage. Two-account Steam playback, gamepad and hold-to-release selection remain unverified.

- [ ] Implement a radial emote picker with a hold-to-open interaction, directional selection, visible segment focus, release-to-confirm, and cancel. Support mouse and keyboard and gamepad.
- [ ] Give the wheel an original arrangement that fits Hello Neighbor's menus. Use existing Hello Neighbor UI assets by reference where available and use original or authorized emotes. Match the requested interaction and feel through input behavior.
- [ ] Play the selected emote for the initiating player and show it to connected players. Check that opening and closing the wheel restores input correctly and that cutscenes, loading, and other incompatible states cannot leave a player stuck.

## Expanded roadmap for next-phase agents

### 1. N-player (3+/4+) retail parity
- [ ] Audit `BP_Act1_Basement`, Fear School `Student_test`/`Teacher`, and every `GetPlayers` / `Array_Length` branch in the retail runtime to ensure zero hidden 2-player assumptions during 3P and 4P sessions.
- [ ] Scale lobby UI, spawn-point offsets (avoiding stacked spawns at vents/hatches/elevators), player-colored HUD indicators, and camera spectator/recovery flows for 3–4+ players in-game.
- [ ] Measure CPU, AI pathfinding, and replication bandwidth across 1, 2, 3, and 4 connected players (with 1 vs. 2 Neighbors).

### 2. Runtime UE4 hook binding (every mismatch class)
- [ ] **Red Key & objective items:** Confirm `BP_Key_Universal_C` streaming lifecycle in `NeighborHouseContent.umap`, bind host-authoritative state + `bHiddenInGame`/`SetVisibility`/attachment reconciliation, and verify zero ghost or invisible keys after late join or missed RPCs.
- [ ] **Cutscene barriers:** Hook `AHuman::PlayCutScene`, `BP_Act1_Basement`, `BP_Act2` transitions, and `TeleportScene`/`LoadLevel` to host-owned `transition_id`/`epoch` barriers with `wait_timeout_seconds` fallback and safe input/camera/audio restoration.
- [ ] **Act 2 late join:** Consolidate `BP_Act2`, `BP_WaterCube`, sync components, and save-state reads into a single post-join authoritative snapshot before unlocking guest input.
- [ ] **Fear Supermarket cart:** Bind canonical cart slot state separately from `BP_CartSpline` physics drift and route `BP_HumanCashBox` checkout solely through authoritative cart contents.
- [ ] **Per-player water wobble:** Guard `BP_WaterCube` `BeginOverlap`/`EndOverlap` and `BP_Human::SetUnderWater` with `OtherActor == LocalPawn` (or owner-local dispatch) and verify clearing on exit, catch, Force Death, pool drain, and act travel.
- [ ] **Force Death & catch safety:** Confirm a callable personal-catch entry point (`BP_Human::OnNeighborCatchPlayer`, `BP_Sosed::Catch`, or `AHuman::Die`) in a clean retail trace before enabling the pause-menu button; verify `UNAVAILABLE` reporting wherever only global resets exist.

### 3. Host migration & disconnect policies
- [ ] Decide and document explicit policy for host disconnect (clean room close vs. opt-in checkpoint-snapshot transfer to a promoted guest); note Steam lobby ownership transfer alone cannot migrate an Unreal world.
- [ ] Add automated checkpoint persistence (opt-in JSON snapshot saved outside vanilla Hello Neighbor save slots) so a crashed or disconnected host can resume an in-progress Act 2/3 run cleanly with the same group.
- [ ] Define grace-period UX for reconnecting guests (ghost/paused avatar, carried-item hold vs. immediate drop timer, cutscene barrier auto-skip threshold).

### 4. Bandwidth, compression & delta snapshotting
- [ ] Benchmark full `SyncSnapshot` and delta event payload sizes across long campaigns; add gzip/zlib or compact field-delta encoding when transporting over WAN/Steam P2P.
- [ ] Separate high-frequency volatile telemetry (player/Neighbor positions, interpolated transforms, ~30–60 Hz **unreliable** packets) from sparse reliable state changes (items, doors, cutscenes, cart, abilities, modifiers, `>1100` B / `1.5s` keyframes) to eliminate Steam v139 head-of-line blocking.
- [ ] Move remote player smoothing out of the `75ms` (~13 Hz) `coop.lua` tick into a lightweight **`16ms` (~60 Hz) interpolation loop** with velocity/dead-reckoning between network snapshots.
- [ ] Replace the `observation.json` / `replica.lua` per-tick disk round-trip with low-latency local IPC (named pipe or loopback UDP) to cut jitter and file-lock stalls.
- [ ] Check `P2PSessionState` (`relay=True/False`) in live `kaffeins-patches.log` captures to separate Steam relay latency from sync-rate/interpolation choppiness.
- [ ] Add configurable snapshot rate caps and backpressure protection for slow/high-latency peers.
- [ ] Only consider porting the bridge/packet layer to C++ or Rust (or a native UE `4.20` C++ plugin once `v141` is available) **after** the architecture fixes above are measured—do not rewrite early while tick rate, file IPC, and reliable-packet blocking dominate latency.

### 5. Mod menu UE4 integration & asset packaging
- [x] Cook and package the empty compatibility map with the official Hello Neighbor Mod Kit (UE `4.20.3`). Verify that UnrealPak can list the map and its mount point.
- [ ] Launch the cooked compatibility map from Modding on shipping build `4340169` (UE `4.20.2`), then repeat with an original UMG widget. Check whether an official content plugin exposes a title startup hook.
- [ ] Design the plugin manifest format for Kaffeins Patches modules (stable ID, semver, dependencies, conflicts, Steam build range, restart flags, default config schema).
- [ ] Confirm whether native UE `4.20` C++ plugins require legacy MSVC `v141` (not currently detected on this PC) or whether Blueprint/UE4SS-hybrid packaging avoids requiring `v141`.

### 6. Steamworks transport & Friends Only enforcement
- [x] Add an experimental open Steam Direct path to the native menu. In single-PC retail checks the bundled bridge handled a host command, the Start map loaded with SteamNetDriver, and a separate guest travel call targeting the same account created SteamNetConnection. The LAN listen test bound UDP 7777. Temporary probes were removed. See [playtest instructions](native-menu/steam/PLAY.txt).
- [ ] Confirm an actual guest joins a hosted act from another network, including a relay-dependent connection. Check both players can see and control distinct pawns. A driver or connection object alone does not demonstrate a completed handshake.
- [ ] Verify the retail companion's Steam v139 P2P channel and Steam relay across separate networks using App `521890` on build `4340169`. Steam lobby modes use that channel for admission and campaign synchronization. Keep the UE `SteamNetDriver` path available for separate direct-connect experiments.
- [ ] Keep `server.py` strictly as a plain-HTTP local/LAN/CI test fixture; do **not** invest in UPnP or hole punching inside `server.py` (use temporary external tunnels if remote friends need to test the standalone prototype before retail hooks are ready).
- [ ] Verify active Online Subsystem (`OnlineSubsystemSteam`), `App 521890`, and built-in `SteamNetDriver` inside retail build `4340169` first; evaluate modern Steam Networking Sockets / SDR eligibility separately because the shipped runtime is `Steamv139` (UE `4.20.2`).
- [ ] Replace mock `steam_id` admission with verified Steam authentication tickets (`BeginAuthSession` / `EndAuthSession`) and host-side `ISteamFriends::GetFriendRelationship` checks on join, invite, and reconnect.
- [ ] Implement encrypted credential transport for `Password Only` lobbies and verify zero password/hash/token leakage via public metadata, rich presence, invite strings, or logs.

### 7. Replay & trace diffing tools
- [x] Build a standalone `trace_diff.py` CLI that aligns host, guest-1, guest-2, and `[KaffeinsRetailProbe][JSONL]` logs by `(session_id, state_rev, transition_id, event_id)` and highlights the exact first diverging event and subsystem hash (`items`, `world`, `cart`, `cutscene`, `players`), plus 11 cross-player mismatch detectors. (Verified by `tests/test_trace_diff.py`; live retail 2-client captures pending.)
- [ ] Add deterministic trace replay into `SyncEngine` so real retail bug captures can be reproduced and turned directly into permanent regression tests.
- [ ] Extend `diagnostics_export.py` with optional summary tables for RTT/jitter/loss spikes and frame-time stalls alongside divergence categories.

### 8. Automated soak & fuzz testing
- [x] Add long-duration randomized action/fuzz soak tests (`tests/test_soak_fuzz.py`: multi-seed, 3–7 players, random disconnect/reconnect, simultaneous grabs, drops, water enter/exit, cart ops, Force Death storms, dual-Neighbor catches, modifier toggles) asserting zero invariant violations (no duplicate/lost objective keys, no water leaks, strict JSON, converging `state_hash`). (Note: cutscene spam & HTTP/JSON fuzzing remain open below.)
- [ ] Add property-based JSON/HTTP fuzzing for `server.py` and `diagnostics_export.py` (unicode edge cases, deeply nested objects, malformed traces, clock jumps, rapid token revocation).
- [ ] Wire CI-friendly headless test commands (`python -m unittest discover -s tests -v`) plus Lua VM checks once a git remote is initialized.

### 9. Retail QA matrix expansion
- [ ] Execute every boundary in [CAMPAIGN-QA.md](CAMPAIGN-QA.md) across three tiers: 2P LAN, 2P WAN (separate internet connections), and 3P mixed-latency runs (plus solo baseline with modifiers off).
- [ ] Capture side-by-side host/guest video and synchronized JSONL traces for all four reported regressions (Act 1 Red Key visibility, global water wobble, first basement cutscene cutoff, Fear Supermarket cart) before declaring any fix closed.
- [ ] Verify clean upgrade/uninstall flows across future game or mod updates without overwriting vanilla saves or player keybindings.

## Verification status

- **Standalone Python prototype & automated tests (`python -m unittest discover -s tests -v`):** **109 / 109 tests passing in 27.673s, OK (0 failures, 0 errors, 0 skipped)**, independently verified by `@verifier`. Covers `campaign_data.py`, `sync_engine.py`, `lobby_access.py`, `recovery.py`, `server.py`, `app.py` (headless `ClientController`, live 4P HTTP E2E, desktop Tk flows), `stability.py`, `patch_install.py` (incl. real `cmd.exe` quoting checks), `diagnostics_export.py`, and full linked 3P+4P-late-join campaign E2E + ~100 ms RTT/jitter/drop fault injection.
- **Mock Lua 5.3 probe tests (`tests/test_retail_probe.py`):** **10 / 10 tests passing** against local `node` + cached `fengari` Lua 5.3 VM (`0` mutations, `0` forbidden calls, live `SyncEngine` `ItemRecord` schema match, and end-to-end JSONL ingestion into `diagnostics_export.build_diagnostic_bundle`).
- **Read-only local stability & Steam inspection:** Steam App `521890`, build `4340169`, UE `4.20.2`. Read-only `python stability.py --check-network` found loopback ready, Steam running, Windows Firewall enabled (`2` inbound allow / `0` block rules for `HelloNeighbor-Win64-Shipping.exe`), inherited `OPENSSL_ia32cap=:~0x20000000`, and `3` saved crash reports (`2` `render_thread_timeout` assertions on base `GameState` with reported wait exceeding `SecondsSinceStart`; `1` `unclassified` native crash on HN1MP `BP_GameState_C`). Read-only PAK/asset/DLL inspection documented in [RETAIL-INTEGRATION.md](RETAIL-INTEGRATION.md) and [MULTIPLAYER-SYNC.md](MULTIPLAYER-SYNC.md).
- **Steam retail build `4340169` runtime:** The Kaffeins title loader has attached to the live stock menu and opened its submenu. The official Mod Kit and cooker are installed and have produced a test package. Retail loading of that package, Steam identity, encrypted credential transport, genuine Friends Only enforcement, callable UE4 hook signatures (`verified_runtime = false` on all 25 gameplay probe candidates), campaign synchronization, gameplay effects, and live game stability remain retail gates.
