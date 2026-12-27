# Native Hello Neighbor menu preview

The native target is the Steam title screen on build 4340169. It uses the game's own UMG widget tree. The standalone desktop prototype remains an independent multiplayer test harness.

## Files

- loader/KaffeinsTitleMenu/Scripts/main.lua attaches an original row to the stock title menu during a Steam launch.
- model/menu.lua contains the independent menu state, focus, and feature gates for the later adapter.
- loader/tests/title_menu_mock.lua and tests/test_native_menu_model.lua exercise the original Lua code in a local interpreter.

## Runtime

The lab used UE4SS v3.0.1-1152-ge3ba1016, the build published as tested in HelloCraft's development notes. The original source package includes only Kaffeins Patches code and documentation. Run the menu loader only on the matching Steam build with its normal Steam launch. Keep other title-menu overrides disabled for this test. [UE4SS configuration reference](https://docs.ue4ss.com/guides/configuration.html), [HelloCraft development notes](https://github.com/AvanindraPatil/HelloCraft/blob/9392d0ffbe4046fe4e84e5fdb97d6b77cb84723d/docs/DEVELOPING.md)

After launch, pass the game's Press to Continue screen to create the stock main menu. Choose **Kaffeins Patches → Multiplayer → Play Online via Steam → Steam Matchmaking** for lobby hosting, discovery, and invites. See the [Steam playtest guide](steam/PLAY.txt).

## Steam Matchmaking

The host can select an act, room name, and Steam lobby capacity. Open and Password Only appear in filtered Steam discovery. Friends Only can be found through participating Steam friends or an invitation. The bridge validates the real Steam lobby owner after joining. Password Only checks the password inside TLS 1.3, using a per-lobby certificate published by that owner. The host checks Steam's reported sender ID, lobby membership, and current friendship for Friends Only. Lobby games use local Unreal worlds linked by the companion's Steam packet channel. Restricted worlds have no direct listen-server address that could bypass admission.

A one-account Steam test created each access mode, verified its Act 2 metadata and launch request, closed it, and ran filtered discovery inside the game. Local tests cover forwarded nonfriend invitations, live membership changes, wrong passwords, and certificate mismatch. Cross-account discovery, Steam invite delivery and reception, and actual two-player gameplay remain live test gates.

## Steam Direct and live co-op

Direct hosting uses HOST OPEN CO-OP and a shared Steam ID. Anyone with the ID can try to join an open game. Lobby and direct Steam co-op use local game worlds linked through Steam packets. See [live campaign co-op](COOP-PLAYTEST.md) for scope, local two-process results and remaining checks. The LAN browser still uses the earlier native connection path.

From the repository root, rebuild the config PAK after INI changes with the Hello Neighbor Mod Kit. The second command packages the ZIP alone and verifies the pinned Python embeddable archive. It requires the UE4SS vendor cache or the matching installed runtime.

```powershell
& .\native-menu\steam\build.ps1
& .\installer\build_installer.ps1 -PortableOnly
```

In a lab already running this UE4SS version, enable KaffeinsTitleMenu with enabled.txt in its own mod folder. To disable the test module, close the game and move that file outside the folder. Ctrl+Alt+F8 reports the title widget count in the UE4SS log.

## Title navigation

The loader appends the button to the live ButtonsMenuPause array. The game updates SelectorMenuPause when navigating. Move down from Quit or up from the first row and press Enter. Escape backs out one page at a time. The loader temporarily sets CurScreen to 255 to keep the stock handlers idle on patch pages, then restores the previous screen on close.

The menu reads its font from Modding, uses BackButton_1 for the highlight, and measures the spacer above Quit. Whole-style assignment from Lua can crash this build. Use the existing texture references and individual font fields.

## Verification

A scripted test in the Steam executable exercised the title widget's native navigation alongside the patch handlers, including opening Neighbor Modifiers, backing out, and reopening. The loader mock covers selection with and without Continue. Physical keyboard, mouse, and controller paths still need end-to-end testing.

## Verbose diagnostics

The native loader writes bounded UMG warnings, attachment breadcrumbs, and bridge command IDs to the UE4SS log. The bridge writes rotating bridge.log files next to its runtime state. The files include failure types, function names and line numbers, command IDs, and HTTP statuses. Logs omit command payloads.

**Run Diagnostics** generates a local crash-report.txt in the bridge runtime folder. Run **python stability.py --verbose** from the project folder for the same per-report data without launching the game. It includes the report file's UTC timestamp, category, Unreal version, uptime, GameState, and render-thread wait when present. Recent details are limited to ten reports. The shared diagnostics export keeps its existing aggregate format.

## In-game Settings

Open **Esc → Settings** while playing to find **Force Death** and **Multiplayer Settings**. Click a row, or press Tab to focus the added rows, then Enter to select. Within a patch page, use the arrows and Enter or click a row. Escape returns to Settings.

Choose **Force Death → Simulate a Catch**, or press **F6** in pause Settings for immediate personal recovery. F6 also works if Unreal cannot create the extra rows. The title menu's Force Death toggle must be on. Wait for any cutscene to finish first.

Solo recovery returns your pawn to a level start, clears movement and input locks, and sends the pawn's catch notification. Steam co-op sends a personal request to the host. The host chooses the checkpoint or a safe fallback and releases your carried items. Your client retries a failed teleport before confirming recovery. This does not restart the act or reset the team. The full stock catch presentation and two-account Steam behavior still need verification.

Multiplayer Settings takes its roster from the current host's live Unreal connections. Confirm a guest by name to send the engine's kick notice and remove the selected guest's pawn and controller. Reconnected players must be selected again. The pause menu mock covers the confirmation, stale-connection guard, and guest permissions. A two-machine retail kick test is still open.

## Emote wheel

Press **B** during free play, choose **Billy Bounce** or **She Buggin** with Left or Right, and press B or Enter to start. Tab cycles between the two slots. Moving, entering water, a cutscene, or pausing cancels the dance.

The wheel closes during playback and the local camera stays in first person. Teammates see the retargeted animation from KaffeinsEmotes_P.pak. Windows plays one local music loop at a time. Your own emote takes priority. The closest dancing teammate plays at full volume through 300 Unreal units, fading to silence at 1,500.

Both ends advertise support in the Steam motion handshake. The two IDs use spare bits of the existing pose flag byte. Older peers keep the original encoding. No clips, file names or audio travel over the network. All players should install the same package for emotes. The first release was tested with simulated motion in the retail executable and a separate in-memory host and guest transport test. Independent Steam accounts still need a live session.

The wheel lives in `loader/KaffeinsTitleMenu/Scripts/emotes.lua`, remote playback in `coop.lua`, and the two WAVs in `bridge/emotes/`. Replace the WAVs with PCM tracks using the same names on each installation. New animation clips must be retargeted to the player skeleton and cooked for this version of Unreal before integration.
