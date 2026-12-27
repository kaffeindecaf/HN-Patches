# Steam retail integration

The target is the original **Hello Neighbor** on Windows Steam, App `521890`, build `4340169` (`ProjectVersion 1.0.0.8`; saved crash reports identify UE `4.20.2`). The Hello Neighbor Mod Kit is an authoring tool distributed through Epic. Players will test and run the Windows Steam game.

## Installed game evidence

Inspected under `C:\Program Files (x86)\Steam\steamapps\common\Hello Neighbor` with zero files modified and zero third-party code or assets copied into this repository.

| Installed path | Observation |
| --- | --- |
| `HelloNeighbor\HelloNeighbor.uproject` | Lists `OnlineSubsystemSteam` and `HelloNeighborMod` as enabled. Vanilla game ships loose cooked assets under `HelloNeighbor\Content\` (no `BP_GameState`, `BP_PlayerState`, or `BP_HumanController` in vanilla). |
| `HelloNeighbor\Config\Windows\WindowsEngine.ini` | Selects Steam as the Windows online subsystem. Base INI names both IP and Steam net drivers in separate sections; effective listen driver still needs runtime verification. |
| `Engine\Binaries\ThirdParty\Steamworks\Steamv139\Win64\steam_api64.dll` | Steamworks runtime is present. Does not establish that a cooked mod has working Steam session or friend access. |
| `HelloNeighbor\Content\UMG\Start\BPW_StartGame.uasset` | Readable names include `BT_Modding`, `GetAllModMaps`, `GetAllModNeighbors`, and `OpenLevel`. Shipping exe also contains `GetAllMods` and `GetAllModNeighbors`. |
| `HelloNeighbor\Mods\HelloMultiplayer\Content\Paks\WindowsNoEditor\HelloMultiplayer.pak` | Unrelated Workshop content-plugin example (v5 index, 127 entries, mounts at `../../../HelloNeighbor/`, matches cached workshop `2775519817` SHA-256). |
| `HelloNeighbor\Content\Paks\z_HelloNeighborMultiplayer_p.pak` | Separate HN1MP package (UE4 PAK v5, mount `../../../HelloNeighbor/`, 78 entries). Overrides `Config\Windows\WindowsEngine.ini` (`SteamNetDriver`, `SteamNetConnection`, `MaxClientRate=1000000`, `ServerTravelPause=1.0`, `net.MaxRepArraySize=65535`) and adds/overrides 77 assets: `BP_GameMode`, `BP_GameState`, `BP_PlayerState`, `BP_GameInstance`, `BPFL_HNMP`, `BP_ActionConfirmatorComponent`, 7 sync components (`BP_BaseSyncComponent`, `BP_FlatSyncComponent`, `BP_DoorSyncComponent`, `BP_LockSyncComponent`, `BP_MetallicSyncComponent`, `BP_TumblerSyncComponent`, `BP_SosedReplicatorComponent`), `BP_SaveGameMP`, `BP_Human`, `BP_HumanController`, and Act/Supermarket/Finale/UMG overrides. |
| `HelloNeighbor\Binaries\Win64\dxgi.dll` | Local 176,640 B DXGI proxy ("Hello Neighbor Multiplayer Mod") using MinHook (detour strings for 30+ C++ methods including `AHuman::Die`, `AHuman::PlayCutScene`, `AHuman::Refresh`, `UFlatComponent::SetMode`, `ADoor::SetDoorState`, `ATumbler::NeighborChangeTumblerState`, `ASosed::Tick/OnSeePawn/OnCollide`, `ADummySuperMarket::Tick`, `AHelloNeighborRebornGameMode::Refresh`, `UNetDriver::ProcessRemoteFunction`, `FOnlineSessionSteam::CreateSession`) plus `WINHTTP.dll` calls. |

### Candidate explanations from installed assets

- **Player cap.** Name tables include MaxPlayers, ConnectedPlayers, and PlayerArray. The Basement and Fear School assets reference player-array length. Two-, three-, and four-player runs are needed to distinguish lobby capacity from campaign behavior.
- **Act 1 Red Key.** The streamed house content references BP_Key_Universal_C. The installed flat sync component references movement, physics, and flat mode. Check live visibility and inventory state before pickup, after pickup, after drop, and after reconnect on each client. Asset names alone cannot determine inherited replication settings or RPC behavior.
- **Water wobble.** The HN1MP index contains no replacement for BP_Water or BP_WaterCube. The vanilla cube references FindHuman and SetUnderWater. Confirm the overlap target and local camera owner in a one-player-in-water test before choosing the patch point.
- **Cutscenes and Act 2 late join.** HN1MP has cutscene-related names and overrides several Act 1 and Act 2 transition assets. Capture overlapping triggers and the late client's post-join checkpoint on both views.
- **Fear Supermarket.** The installed assets reference cart movement and checkout overlap. Compare purchases tracked at checkout with the visible cart contents on host and guest.

These names and package differences narrow the runtime checks. They do not establish Blueprint control flow or a reproduced cause.

The public Mod Kit announcement mentions UE `4.20.3`, whereas this Steam install's saved crash reports identify UE `4.20.2`. Verify a small cooked package in the shipping game before locking a supported version range. [Modding and packaging announcement](https://store.steampowered.com/news/posts/?appids=521890&enddate=1529595372&feed=steam_community_announcements) · [Patch 1.3 announcement](https://store.steampowered.com/news/posts/?appids=521890&enddate=1570705255&feed=steam_community_announcements)

## Retail launch readiness

Steam build 4340169 and the official Hello Neighbor Mod Kit are installed. UE4SS has loaded the Kaffeins title menu in the Steam executable. The Mod Kit's editor, cooker, and UnrealPak have successfully produced a content plugin with an empty map. See [Mod Kit findings](MODKIT-FINDINGS.md).

The official authoring route is the title-specific Mod Kit in Epic Games Launcher. The editor supports creating and packaging original Blueprint, UI, and level content. The local headless cook used the kit's release asset registry and packaged the map as a Windows DLC plugin. See [tinyBuild's mod packaging announcement](https://store.steampowered.com/news/posts/?appids=521890&enddate=1529595372&feed=steam_community_announcements).

The empty map is ready for a retail smoke test. Run it on Steam with other mods disabled, then repeat with the original Widget Blueprint described below. Keep the Steam map-load result distinct from title-menu attachment and two-player replication.

## First Mod Kit probe

1. Use the [official Hello Neighbor Mod Kit](https://store.epicgames.com/p/hello-neighbor--modkit) through Epic Games. Run `tools\check-dev-environment.ps1 -ModKitPath ...` to verify tools on another PC.
2. Create a content mod named `KaffeinsRetailProbe`. In its empty map, add an original text widget displaying `Kaffeins Retail Probe` and a build marker from `BeginPlay`. Package for Windows.
3. Stage the generated content plugin (`KaffeinsRetailProbe.uplugin` + WindowsNoEditor PAK) in a clean Steam test install separate from HN1MP. Launch via Steam, select the map in **Modding**, confirm the build marker appears, exit, and relaunch.
4. In the probe map, give the host a replicated integer with an increment action and each client a local-only UI flash. Verify join, leave, and rejoin across two Steam accounts.
5. Check whether the Mod Kit exposes a documented startup or menu extension hook to attach a **Kaffeins Patches** tab on the original title screen without patching game binaries.

## Read-only UE4SS lab probe (`probes/retail-loader/`)

Original, strictly read-only Lua modules are provided under `probes/retail-loader/KaffeinsRetailProbe/Scripts/` for a lab installation with a working UE4SS runtime. The live title loader and the read-only campaign probe are separate Lua modules. This campaign probe still needs a Steam runtime trial. [HelloCraft development notes](https://github.com/AvanindraPatil/HelloCraft/blob/main/docs/DEVELOPING.md)

| Script | Purpose & Safety Guarantees |
| --- | --- |
| `main.lua` | `READ_ONLY = true`, `ExecuteInGameThread` dispatch, graceful missing-API checks. Keybinds: `Ctrl+Alt+F9` (three title-menu candidates), `Ctrl+Alt+F10` (full snapshot + JSONL + candidate hooks), `Ctrl+Alt+F11` (snapshot diff), `Ctrl+Alt+F12` (hooks & binding plan). |
| `probe_trace.lua` | Deterministic JSONL encoder (`NaN`/`Inf` -> `null`, cycle/depth guards, sorted keys), portable 72-bit 3-lane digest (no Lua 5.3-only bitwise ops), ring buffer (`256`), privacy scrubbing aligned with `diagnostics_export.py` (incl. case-insensitive `OPENSSL_IA32CAP`). |
| `probe_snapshot.lua` | Bounded (`MAX_INSTANCES_PER_CLASS = 16`) read-only snapshots across 46 retail classes (UI/session, `BP_Human_C`, `BP_Sosed_C`, `BP_Key_Universal_C`, `BP_Lock_Red_C`, sync components, doors, water volumes, supermarket cart/checkout/`BP_Goods_1..5_C`, `LevelSequenceActor`, Act/Finale controllers) with `RootComponent` visibility fallback and `diff()`. |
| `probe_hooks.lua` | Read-only `StaticFindObject` metadata discovery across 25 candidate UE4 paths (catch/Force Death, water, Red Key/FlatComponent/inventory, cutscenes/transitions, supermarket). Hard `ALLOW_LIVE_HOOKS = false` guard; all candidates marked `verified_runtime = false`. |
| `sync_adapter.lua` | `read_only_stub` v2.0.0 contract spec matching `campaign_data.py` and `sync_engine.py`: all 15 boundaries, item bindings, 13 endpoint specs, `state_rev`/`state_hash` delta evaluator, Red Key (`visible_in_world` + `revision`) / water / cart mismatch detectors, idempotent Force Death sequencer, `ready_for_live_bind = false`. |

Automated verification (`tests/test_retail_probe.py` + `probes/retail-loader/tests/mock_probe_test.lua`): **10 / 10 tests passing** on local `node` + cached `fengari` Lua 5.3 VM (`0` mutations, `0` forbidden calls, live `SyncEngine` `ItemRecord` schema parity, and end-to-end JSONL ingestion into `diagnostics_export.build_diagnostic_bundle`). **Live shipping-runtime execution remains UNVERIFIED.** [UE4SS key binding](https://docs.ue4ss.com/lua-api/global-functions/registerkeybind.html) · [Game-thread dispatch](https://docs.ue4ss.com/lua-api/global-functions/executeingamethread.html) · [Instance lookup](https://docs.ue4ss.com/lua-api/global-functions/findallof.html) · [Reflected object lookup](https://docs.ue4ss.com/lua-api/global-functions/staticfindobject.html)

### First Lua capture on a lab runtime

1. Use a clean, authorized Steam installation where UE4SS is already working. Copy the project-owned KaffeinsRetailProbe folder into the loader's Mods directory and enable KaffeinsRetailProbe in that lab loader's mods.txt using the UE4SS mod registration format. An external Mods directory can isolate the script files, and it still relies on an installed loader. [UE4SS Lua mod guide](https://docs.ue4ss.com/v4.0.0/guides/creating-a-lua-mod.html) and [UE4SS installation guide](https://docs.ue4ss.com/v4.0.0/installation-guide.html)
2. Launch from Steam. Confirm the existing title screen appears and the UE4SS log includes the probe's Script loaded marker. Press Ctrl+Alt+F9 while the title screen is focused. Look for both menu probe markers and at least one instance of BP_WidgetStartMenu_C or BPW_StartGame_C. The first key press reads just the three menu candidates, without the broad campaign snapshot or function lookup.
3. After the menu check passes, use Ctrl+Alt+F10 once in the relevant act for a snapshot. Ctrl+Alt+F11 compares the current and previous snapshots. Ctrl+Alt+F12 limits the work to candidate function resolution. The water audit records pawn flags. A water-effect leak requires a separate observation of the local camera and the entering player. The cart count comes from the checkout purchase tally when present. Visible goods are logged separately because they can include shelf items.
4. Save the loader log locally. For traces within the diagnostics input limit, run: python diagnostics_export.py --client-trace UE4SS.log --text. Use separate host and guest captures and record the action and map phase. The stripped-down menu check has human-readable markers only. F10 through F12 emit structured probe events.

## Steam discovery test

The first online test should establish that real Steam client identity and lobby calls work under build `4340169`. Use two friend accounts and one non-friend check. Tag discovery with project ID and protocol version, keep credentials out of lobby metadata, enforce immediate-friend admission on the host (since Steam's friends-only lobby type also permits invitees), and treat lobby discovery, network connection, and gameplay replication as three separate pass conditions. [Steam matchmaking overview](https://partner.steamgames.com/doc/features/multiplayer/matchmaking) · [Steam matchmaking API](https://partner.steamgames.com/doc/api/ISteamMatchmaking)
