# Contributing to Kaffeins Patches

Welcome! Thanks for helping build **Kaffeins Patches** (especially **Fortnite-style building**, new weapons/gadgets, smoother co-op, and bug fixes).

---

## 1. Setup

1. Clone the repo:
   ```powershell
   git clone https://github.com/kaffeindecaf/HN-Patches.git
   cd HN-Patches
   ```
2. Install **Python 3.14+** (Windows recommended; no external pip packages needed for running unit tests).
3. Optional tools:
   - **Node.js** + `fengari` (for fast Lua syntax & mock VM checks without launching the game).
   - **Hello Neighbor Mod Kit** (UE `4.20.3` from Epic Games) if cooking new `.pak` meshes/materials/maps.
   - **Blender 5.x** if modeling props/weapons (see `assets/pump_shotgun/build_pump_shotgun.py` for an example headless script).
4. Run the existing test suite to verify your checkout:
   ```powershell
   python -m unittest discover -s tests
   ```

---

## 2. How to Add a New In-Game Feature (e.g., Fortnite Building!)

The cleanest pattern is a **self-contained Lua module** (just like `emotes.lua`, `third_person.lua`, and `pump_shotgun.lua`):

1. Create your module at:
   `native-menu/loader/KaffeinsTitleMenu/Scripts/<your_feature>.lua`
   - Expose `M.start(...)` returning a small API table (`toggle`, `is_enabled`, etc.).
   - Wrap UE4 reflection calls with `pcall` and check `IsValid()` before touching actors/widgets (UE `4.20.2` can invalidate objects during level travel/cutscenes).
   - Log important events, errors, and mismatches via the `log_event(severity, component, message)` callback passed from `main.lua` so everything lands in `kaffeins-patches.log`.
2. Load & bind it in `native-menu/loader/KaffeinsTitleMenu/Scripts/main.lua` right alongside `third_person.lua` and `pump_shotgun.lua`.
   - Avoid taking already-used keys: `F5` (3rd person), `B` (emotes), `Tab` (pause menu), `F6` (force respawn), `Ctrl+Shift+P` (pump shotgun), `Ctrl+Alt+F8` (diagnostics), arrow keys/`Enter`/`Esc` (menus).
3. If your feature needs **audio or co-op networking**:
   - Add a new action name to `LOGGED_ACTIONS` and `handle_command()` in `native-menu/bridge/native_menu_bridge.py`.
   - For multiplayer state (like synced Fortnite **walls, ramps, floors, and edits**), sync compact build records through `native-menu/bridge/coop_sync.py` so every player sees the same structures and late joiners receive them in snapshots!
4. Add your new `.lua` file (and any tiny `.wav` / `.pak` assets) to `installer/build_installer.ps1`.
5. Rebuild and test:
   ```powershell
   powershell -ExecutionPolicy Bypass -File .\installer\build_installer.ps1
   ```

### Tips Specifically for Fortnite Building
- Start with **grid-snapped pieces** (`wall`, `floor`, `ramp`/`stair`, `cone`/`roof`) placed via camera raycast (`KismetSystemLibrary:LineTraceSingle`) snapped to a fixed grid (e.g. `300 UU` horizontal × `260 UU` vertical).
- Keep a clean blueprint preview ghost widget/actor before confirming placement with Left Click.
- **Keep `.pak` meshes lightweight** (low-poly FBX cooked in the Mod Kit — see `MODKIT-FINDINGS.md` for the working headless `RunUAT.bat` command).
- For **co-op sync**: give every placed piece a deterministic grid key (e.g. `wall:x:y:z:rot`), host-validate placement & destruction, and replicate creation/removal as sparse **reliable** delta events (never in the fast player-motion stream).

---

## 3. Branch & Pull Request Rules

- Work on a feature branch (e.g. `feat/fortnite-building`, `fix/coop-interp`, `feat/pump-3d-mesh`) rather than pushing straight to `main` / `master`.
- Keep PRs focused and describe:
  - What you added or fixed.
  - How you tested it (unit tests, Lua mock test, or live 2-player Steam test).
  - Attach scrubbed logs (`kaffeins-patches.log`) if fixing a crash or desync.
- Run `python -m unittest discover -s tests` before opening a PR.

---

## 4. What NOT to Commit

`.gitignore` already blocks these — please don't force-add them:
- `work/`, `dist/`, `__pycache__/`, `*.pyc`, `*.tmp`
- `*.exe`, `*.dll`, `*.zip`, `*.pdb`, `*.dmp`
- `*.log`, `crash-report.txt`, `kaffeins_config.json`, `native-menu/bridge/runtime/`
- Proprietary Hello Neighbor game files, HN1MP files (`dxgi.dll`, `z_HelloNeighborMultiplayer_p.pak`), or Valve SDK binaries
- Raw passwords, tokens, API keys, or unredacted personal files
- Large Blender backups (`*.blend1`, `*.blend2`) or giant raw texture/FBX dumps (prefer small script-generated assets or cooked `.pak` files)
