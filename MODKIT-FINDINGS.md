# Hello Neighbor Mod Kit — Test & Multiplayer Findings

Recorded from live inspection and a headless cook/package test against the installed **Hello Neighbor Mod Kit** on Windows (`2026-12-26`).

## 1. Verified Environment

| Component | Value / Status |
| --- | --- |
| Mod Kit path | `C:\Program Files\Epic Games\HelloNeighborModKit` |
| Engine version | **UE `4.20.3`** (Changelist `4369336`, `CompatibleChangelist 4212847`, `++UE4+Release-4.20`) |
| Retail Steam install | App `521890`, build `4340169` (saved crash logs report UE `4.20.2`) |
| Bundled Steamworks SDK | **`Steamv139`** (matches retail `Engine\Binaries\ThirdParty\Steamworks\Steamv139`) |
| `UE4Editor.exe` / `UE4Editor-Cmd.exe` | Present and runnable |
| `UnrealPak.exe` | Present and verified (`-List` executed in `0.007s`) |
| `RunUAT.bat` / `Build.bat` | Present and verified (`BuildCookRun` succeeded with `ExitCode=0`) |
| C++ compiler | VS 2022 (`MSVC 14.44.35207`) present; **legacy VS 2017 `v141` toolset NOT installed** |
| Windows SDK | `10.0.26100.0` |
| Base release registry | `HelloNeighbor\Releases\1.0\WindowsNoEditor\AssetRegistry.bin` (present) |

> **What this means for C++ vs content/Blueprint:** We can build, cook, and package **content/Blueprint/config `.pak` mods headlessly right now** without `v141`. Compiling native UE `4.20.3` C++ plugin modules would still require installing legacy `v141` (or using a separate runtime bridge such as UE4SS).

---

## 2. Headless `KaffeinsRetailProbe` Build & `.pak` Test

We scaffolded a minimal content plugin inside the Mod Kit:
- `C:\Program Files\Epic Games\HelloNeighborModKit\HelloNeighbor\Plugins\KaffeinsRetailProbe\`
  - `KaffeinsRetailProbe.uplugin` (`CanContainContent: true`, `Category: "Modding"`)
  - `Content\Maps\KaffeinsRetailProbe.umap` (copied from built-in `HelloNeighborMod\Templates\EmptyMap\Content\Maps\PLUGIN_NAME_EmptyMap.umap`)
  - `Resources\Icon128.png` (copied from `HelloNeighborMod\Templates\BaseTemplate\Resources\Icon128.png`)

### Exact working command (PowerShell)

```powershell
& 'C:\Program Files\Epic Games\HelloNeighborModKit\Engine\Build\BatchFiles\RunUAT.bat' `
  BuildCookRun `
  '-project=C:\Program Files\Epic Games\HelloNeighborModKit\HelloNeighbor\HelloNeighbor.uproject' `
  -noP4 -platform=Win64 -clientconfig=Shipping -cook `
  -dlcname=KaffeinsRetailProbe `
  '-basedonreleaseversion=1.0' `
  -DLCIncludeEngineContent `
  -pak -stage -archive `
  '-archivedirectory=C:\Users\jazep\OneDrive\Desktop\HN-Patches\work\modkit-probe-build' `
  -unattended -utf8output -nocompileeditor -skipbuild
```

### Gotchas discovered & resolved during the test
1. **PowerShell quoting:** Unquoted `-basedonreleaseversion=1.0` was split into `1 .0`, causing UE4 to look for `Releases/1/WindowsNoEditor/AssetRegistry.bin` and assert in `CookOnTheFlyServer.cpp:6442`. Wrapping it as `'-basedonreleaseversion=1.0'` fixed it.
2. **Engine content references:** Without `-DLCIncludeEngineContent`, the cook failed with 3 errors because the template map references:
   - `Engine/Plugins/2D/Paper2D/Content/DummySpriteTexture.uasset`
   - `Engine/Content/Tutorial/Basics/LevelEditorOverview.uasset`
   - `Engine/Content/Tutorial/Basics/LevelEditorAttract.uasset`
   Adding `-DLCIncludeEngineContent` cleared all 3 errors immediately.
3. **Event Driven Loader:** Mod Kit `DefaultEngine.ini` sets `s.EventDrivenLoaderEnabled=False` under `[/Script/Engine.StreamingSettings]`, which matches retail packaging expectations.
4. **Steam initialized even during headless cook:** `UE4Editor-Cmd.exe` logged:
   - `LogOnline: Display: STEAM: Loading Steam SDK 1.39`
   - `Setting breakpad minidump AppID = 521890`

### Result (`BUILD SUCCESSFUL`, `ExitCode=0`, ~13s total)
- Cook: `0 error(s), 278 warning(s)` (warnings are expected unresolved base-game packages from `Releases/1.0/WindowsNoEditor/AssetRegistry.bin`).
- Archive location: [work/modkit-probe-build](file:///c:/Users/jazep/OneDrive/Desktop/HN-Patches/work/modkit-probe-build)
- Output `.pak`: `WindowsNoEditor\HelloNeighbor\Plugins\KaffeinsRetailProbe\Content\Paks\WindowsNoEditor\KaffeinsRetailProbe.pak`
- Verified via `UnrealPak.exe -List`:
  - Mount point: `../../../HelloNeighbor/Plugins/KaffeinsRetailProbe/`
  - `Content/Maps/KaffeinsRetailProbe.umap` (`2,255` bytes)
  - `AssetRegistry.bin` (`512` bytes)
  - `Metadata/DevelopmentAssetRegistry.bin` (`791,369` bytes)
  - Total: **3 files (`794,136` bytes)**, encryption **DISABLED**.

> **Note:** The live retail Steam install was **not** modified during this test.

---

## 3. Multiplayer Capabilities Found in the Mod Kit

### A. Pre-configured Steam networking
In `HelloNeighborModKit\HelloNeighbor\Config\DefaultEngine.ini`:
- `OnlineSubsystemSteam` is **enabled** with **`SteamDevAppId=521890`**.
- `SteamNetDriver` + `SteamNetConnection` are **already defined** with `IpNetDriver` as fallback:
  ```ini
  [/Script/Engine.GameEngine]
  +NetDriverDefinitions=(DefName="GameNetDriver",DriverClassName="/Script/OnlineSubsystemSteam.SteamNetDriver",DriverClassNameFallback="/Script/OnlineSubsystemUtils.IpNetDriver")

  [/Script/OnlineSubsystemSteam.SteamNetDriver]
  NetConnectionClassName="/Script/OnlineSubsystemSteam.SteamNetConnection"
  ```
- **Config quirk to watch:**
  - `DefaultEngine.ini` line `212` adds `IpNetDriver` as `GameNetDriver` *before* line `353` appends `SteamNetDriver` without removing line `212`.
  - `[OnlineSubsystem]` defaults to `DefaultPlatformService=Live` in `DefaultEngine.ini`, and retail `HelloNeighbor\Config\Windows\WindowsEngine.ini` overrides it to:
    ```ini
    [OnlineSubsystem]
    DefaultPlatformService=Steam
    PollingIntervalInMs=200
    ```
    Notice retail `WindowsEngine.ini` does **not** set the Steam net driver override on its own—which is why HN1MP's `z_HelloNeighborMultiplayer_p.pak` overrides `WindowsEngine.ini` to force `SteamNetDriver` / `SteamNetConnection`.

### B. `OnlineSubsystemSteam` interfaces available in UE `4.20.3` (`Steamv139`)
The Mod Kit ships headers (not `.cpp` source) under `Engine\Plugins\Online\OnlineSubsystemSteam\Source\`:
- **`SteamNetDriver` / `SteamNetConnection` / `SocketsSteam` / `SocketSubsystemSteam`** — Steam P2P transport & NAT traversal with **no port forwarding or VPN required** (handles CGNAT/relay via Steam).
- **`OnlineSessionInterfaceSteam` / `OnlineSessionAsyncLobbySteam` / `OnlineSessionAsyncServerSteam`** — Steam lobbies (`Open`, `Friends Only`, searchable metadata) and server sessions.
- **`OnlineAuthInterfaceSteam` / `OnlineAuthHandlerSteam`** — **Built-in automated Steam auth ticket verification** via UE4's packet handler (`FOnSteamAuthFailure`, `FOnSteamAuthResult`, `ESteamAuthStatus`), kicking unauthenticated peers automatically.
- **`OnlineFriendsInterfaceSteam`** — Host-side immediate Steam friend lookup/verification.
- **`OnlineIdentityInterfaceSteam`** — Verified Steam `FUniqueNetId`.
- **`OnlineExternalUIInterfaceSteam`** — Steam overlay UI and game invites.
- **`OnlinePresenceInterfaceSteam`** — Rich Presence ("joinable" / act status).
- **`VoiceEngineSteam` / `VoiceInterfaceSteam` / `VoicePacketSteam`** — Built-in Steam voice chat support if desired later.
- **`OnlineSharedCloudInterfaceSteam` / `OnlineUserCloudInterfaceSteam`** — Steam Cloud storage APIs.

---

## 4. What Is Actually Possible (Honest Matrix)

| Capability | Status | Notes |
| --- | --- | --- |
| Headless `.uplugin` + `.pak` cooking via `RunUAT.bat` | **VERIFIED** | Works today in ~13s with zero errors. |
| No-port-forwarding / no-VPN P2P transport (`SteamNetDriver`) | **Confirmed in Mod Kit & retail DLL/INI** (live 2-account test pending) | Same mechanism HN1MP uses; built into UE `4.20.3` + `Steamv139`. |
| Steam lobbies, overlay invites, Rich Presence | **Available in `OnlineSubsystemSteam`** (live test pending) | Already wired to App ID `521890`. |
| Automated Steam auth tickets (`BeginAuthSession` packet handler) | **Available in `OnlineAuthInterfaceSteam`** (C++ / config gate) | Header-confirmed in Mod Kit; avoids trusting mock IDs. |
| Built-in Steam voice chat | **Available in `VoiceEngineSteam`** (optional) | Not in current scope, but already present. |
| Authoring custom UMG menus / maps / Blueprints | **Requires UE4 Editor GUI** | Binary `.uasset`/`.umap` files cannot be safely hand-edited as text. |
| Compiling custom UE `4.20.3` C++ plugin modules | **Blocked until `v141` is installed** | Only VS 2022 (`MSVC 14.44`) is currently installed. |
| Retail load of UE `4.20.3`-cooked `.pak` in UE `4.20.2` Steam build `4340169` | **UNVERIFIED (next live test)** | Needs clean Steam launch through **Modding** menu. |
| Two-account P2P connect & replication over Steam | **UNVERIFIED (next live test)** | Needs 2 Steam accounts (ideally separate networks). |

---

## 5. Recommended Next Steps

1. **Test loading `KaffeinsRetailProbe.pak` in retail build `4340169`** (clean test copy separate from HN1MP) to confirm UE `4.20.3` → `4.20.2` `.pak` compatibility and note whether `HelloNeighbor\Mods\KaffeinsRetailProbe\` or `HelloNeighbor\Plugins\KaffeinsRetailProbe\` is the exact folder picked up by the in-game **Modding** menu.
2. **Add a tiny replicated integer + on-screen build/subsystem marker** in the Mod Kit GUI (or a read-only UE4SS Lua script) so we can verify `OnlineSubsystemSteam`, App ID `521890`, and active `SteamNetDriver` at runtime.
3. **Run the two-account Steam P2P test** (no port forwarding, no VPN) and record discovery, connection, and replication separately in [STEAM-MATCHMAKING.md](STEAM-MATCHMAKING.md).
4. **Decide C++ path:** Either install the optional **VS 2017 `v141` toolset** to author native UE `4.20` C++ networking/auth modules (for `OnlineAuthHandlerSteam`, `GetFriendRelationship`, and encrypted password admission), or pair a Mod Kit content `.pak` with a separate native/UE4SS runtime bridge.

## Follow-up verification

A fresh headless cook completed with exit code 0, zero errors and 279 warnings. UnrealPak listed the same three entries, including the 2,255-byte probe map, under `../../../HelloNeighbor/Plugins/KaffeinsRetailProbe/`. During the Steam session, the stock title menu and Kaffeins submenu were visible. The probe map was staged temporarily and then moved back to the workspace. Its in-game load is still unverified.

The kit and Steam build both ship the menu's `BackButton_1`, `Back1`, `BackText_1`, `NormalFont`, and `tick` assets. The loader now uses `/Game/UMG/Images/tick.tick` for the installed startup patch indicator. Lua tests cover resolving the texture on demand and switching the install status. Game assets remain local to the player's installation.
