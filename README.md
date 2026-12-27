# Kaffeins Patches

An open-source multiplayer & mod menu framework for the Windows Steam release of **Hello Neighbor** (App `521890`, build `4340169`, Unreal Engine `4.20.2`).

Play co-op over **Steam P2P (`Steamv139`) with no port forwarding, no VPN, and no LAN tunnel**, plus in-game tools, emotes, 3rd person camera, custom weapons, stability diagnostics, and verbose crash/mismatch logging.

> **Status:** Active playtest / development build. See [CONTRIBUTING.md](CONTRIBUTING.md) if you're jumping in to add **Fortnite building**, weapons, sync fixes, or UI upgrades!

---

## Features

- **Native In-Game Title Menu (`KAFFEINS PATCHES`)** — attached directly inside Hello Neighbor's menu using UE4SS & stock game UI styling.
- **Steam P2P Multiplayer (No Port Forwarding / No VPN)** — direct play via Steam ID (with **Copy Steam ID** / **Paste Host ID** buttons) plus Steam lobbies, friends-only checks, and TLS password admission.
- **Host-Authoritative Sync Engine** — handles items (e.g., Act 1 Red Key visibility), doors/locks, Fear Supermarket cart, water wobble scoping, cutscenes/transitions, Force Death recovery, and Neighbor modifiers.
- **3rd Person Camera (`F5`)** — toggle over-the-shoulder 3rd person ↔ 1st person in-game with wall-clip protection.
- **Emote Wheel (`B`)** — radial emote picker with bundled audio.
- **Secret Pump Shotgun (`Ctrl+Shift+P`)** — equips a Fortnite-inspired Pump Shotgun HUD overlay (crosshair, hitmarker, damage popups, reload, recoil, shot audio, and knockback on the Neighbor & co-op players), plus a custom low-poly Blender model at [`assets/pump_shotgun/`](assets/pump_shotgun/).
- **Verbose Crash & Mismatch Logging** — Lua and Python both append scrubbed entries (with full stack traces) into one canonical `kaffeins-patches.log`.
- **Self-Contained Installer** — `installer/build_installer.ps1` compiles a single `dist/KaffeinsPatchesInstaller.exe` bundling UE4SS, `.pak` files, Lua scripts, Python bridge, embedded Python `3.14.7`, and pinned crypto wheels.
- **Standalone Prototype & Trace Diffing** — local N-player prototype (`server.py` / `app.py`), `diagnostics_export.py`, and `trace_diff.py` for pinpointing player-to-player desyncs.

---

## In-Game Controls

| Key / Combo | Action |
| --- | --- |
| `F5` | Toggle 3rd Person ↔ 1st Person camera |
| `B` | Open / play Emote Wheel |
| `Tab` | In-game Pause / Kaffeins menu |
| `F6` | Force Respawn ("Force Death" recovery) |
| `Ctrl+Shift+P` | Secret combo: Equip / stow **Pump Shotgun** |
| `Left Click` / `R` | Fire / Reload Pump Shotgun (while equipped) |
| `Ctrl+Alt+F8` | Log title-menu diagnostics |

---

## Quick Start

### Players (using the compiled installer)
1. Download or build `dist/KaffeinsPatchesInstaller.exe`.
2. Close Hello Neighbor, run the installer, confirm your Steam folder (`build 4340169`), and click **Install / Update**.
3. Launch Hello Neighbor **through Steam** and open **KAFFEINS PATCHES** on the title screen.
4. To uninstall cleanly (saves untouched), re-run the installer and click **Uninstall**.

### Developers (run tests & build)
```powershell
# Run the Python test suite
python -m unittest discover -s tests

# Diff host vs. guest logs/snapshots for mismatches
python trace_diff.py --host host.log --guest guest.log --text

# Build the standalone Windows installer (requires cached UE4SS in work/native-menu-runtime/vendor or Steam install)
powershell -ExecutionPolicy Bypass -File .\installer\build_installer.ps1
```

---

## Where Logs Land

Both the Lua scripts (`[LUA]`) and Python bridge (`[PY]`) write to the same file:

```text
<Hello Neighbor>\HelloNeighbor\Binaries\Win64\ue4ss\Mods\KaffeinsTitleMenu\kaffeins-patches.log
```

Fallback (if game folder isn't writable): `%LOCALAPPDATA%\KaffeinsPatches\kaffeins-patches.log`.  
Installer log: `%LOCALAPPDATA%\KaffeinsPatches\installer.log`.

---

## Project Layout

```text
native-menu/
  loader/KaffeinsTitleMenu/Scripts/   # UE4SS Lua modules (main, coop, pause_menu, emotes, third_person, pump_shotgun)
  bridge/                             # Python companion bridge, Steam v139 P2P/matchmaking, weapons & emotes audio
  steam/                              # Tiny cooked .pak overrides (KaffeinsSteam_P.pak, KaffeinsEmotes_P.pak)
installer/                            # C# WinForms installer + build_installer.ps1
assets/pump_shotgun/                  # Custom Blender 5.3 Pump Shotgun (.py, .blend, .fbx, preview PNG)
emotes/                               # Blender emote source rigs & build scripts
probes/retail-loader/                 # Strictly read-only UE4SS lab probe
tests/                                # Unit, soak, and Lua mock tests
server.py / app.py / sync_engine.py   # Standalone N-player lobby & sync engine prototype
trace_diff.py / diagnostics_export.py # Mismatch diffing & scrubbed diagnostic bundles
```

---

## Deeper Docs

- [CONTRIBUTING.md](CONTRIBUTING.md) — guide for contributors (including adding **Fortnite building** & new features).
- [GOALS.md](GOALS.md) — full roadmap & open items.
- [MULTIPLAYER-SYNC.md](MULTIPLAYER-SYNC.md) — sync architecture & mismatch taxonomy.
- [STEAM-MATCHMAKING.md](STEAM-MATCHMAKING.md) — Steam lobbies, auth, and admission rules.
- [MODKIT-FINDINGS.md](MODKIT-FINDINGS.md) — Hello Neighbor Mod Kit (UE `4.20.3`) headless cook & Steam findings.
- [RETAIL-INTEGRATION.md](RETAIL-INTEGRATION.md) — build `4340169` retail notes.

---

## License

Shipped source code is licensed under the [MIT License](LICENSE). Do **not** commit proprietary Hello Neighbor game assets, Valve SDK binaries, raw UE4SS DLLs, logs, or secrets.
