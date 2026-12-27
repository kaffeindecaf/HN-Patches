# Windows development setup

Run these commands in PowerShell from the HN-Patches directory.

## Prototype

The prototype uses Python's standard library. The installed Python 3.14.7 was verified. No virtual environment or package installation is required.

~~~powershell
powershell -NoProfile -File .\tools\check-dev-environment.ps1
python server.py
~~~

The prototype server defaults to 127.0.0.1:8765. In two other terminals, run the Tkinter clients with the commands in README.md. For the prototype's full launch and smoke-test instructions, see the project README.

Run the automated tests from the project directory.

~~~powershell
python -m unittest discover -s tests -v
~~~

The probe's Lua VM tests use a Lua 5.3 or 5.4 interpreter on PATH, or a Fengari CLI available through Node. Without a local runner, the static probe checks still run and unittest reports the VM checks as skipped.

The tool check is read-only. Point it at another Steam library or a custom Mod Kit install with the relevant path switches.

~~~powershell
powershell -NoProfile -File .\tools\check-dev-environment.ps1 -GamePath 'D:\SteamLibrary\steamapps\common\Hello Neighbor' -ModKitPath 'D:\Epic Games\HelloDevKit'
~~~

## Verified on this PC

| Component | Result |
| --- | --- |
| Python | 3.14.7 |
| Git | 2.55.0.windows.5 |
| CMake | 4.4.3 |
| MSVC and Windows SDK | Visual Studio Community 2022 and SDK 10.0.26100.0 compiled, linked, and ran an x64 smoke program |
| Legacy MSVC | Visual Studio Installer did not report v141 |
| Steam copy | App 521890, build 4340169. Saved crash reports identify Unreal Engine 4.20.2 |
| Unreal tooling | Hello Neighbor Mod Kit, UE4 editor, and UnrealPak were not found in the default or Epic Launcher-registered install locations |

## Retail-game integration

1. Install the [official Hello Neighbor Mod Kit](https://store.epicgames.com/p/hello-neighbor--modkit) through Epic Games and rerun the tool check. Use its editor and cooker for the first packaged test.
2. Cook a project-owned test asset that gives visible confirmation when loaded. Check whether the documented retail mod path can load it on Steam build 4340169, then check whether the supported mod hooks can attach a Kaffeins Patches menu. An editor-only success does not establish that the package or hook works in the shipping build. [Hello Neighbor Mod Kit release](https://www.unrealengine.com/blog/hello-neighbor-mod-kit-released-mod-contest-announced?lang=en-US)
3. If native UE 4.20 code is needed, verify the Mod Kit's compiler requirements. Epic's stock UE 4.20 release generated Visual Studio 2017 projects by default. The installed Visual Studio 2022 x64 compiler is sufficient for standalone Windows experiments, and the smoke check only verifies that standalone compiler path. [UE 4.20 release notes](https://www.unrealengine.com/blog/unreal-engine-4-20-released?lang=en-US)
4. Verify the packaged test on a clean Steam copy before combining it with any separately installed multiplayer mod. Record the Steam build ID, package version, and whether the mod loader and menu were observed in the shipping build. Keep game binaries, cooked base-game content, save data, and third-party mod files out of the source tree.
5. For in-game network verification, use a host and a joining client on separate Steam accounts with matching game and mod builds. Cover both host and client entering water, a join during Act 2, the first basement cutscene, and both views of the Fear Supermarket cart. Capture the host and client outcomes for each run. Retail Steam access modes also need two-account checks because the standalone lobby clients cannot validate Steam identity or invitations.
