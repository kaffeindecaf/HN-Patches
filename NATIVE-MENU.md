# Kaffeins Patches native menu

The target is a **Kaffeins Patches** entry on the original Hello Neighbor title screen, before starting or selecting a modded map. Author an original UMG widget in the Hello Neighbor Mod Kit and prove two separate behaviors on Windows Steam App 521890, build 4340169. See [retail integration notes](RETAIL-INTEGRATION.md) for the runtime probe and build evidence.

## Prove the widget can cook and load

1. Open the title-specific [Hello Neighbor Mod Kit](https://store.epicgames.com/p/hello-neighbor--modkit) through Epic Games Launcher. In the editor, use **Create Mod**, call it **KaffeinsPatchesProbe**, and use the generated empty map as the test map.
2. In the mod's own content folder, create Widget Blueprint **WBP_KaffeinsPatchesProbe** with a Button containing **Kaffeins Patches** and a collapsed TextBlock containing **Native widget loaded**. Bind the button's OnClicked event to toggle that text between Visible and Collapsed.
3. In the probe map's Level Blueprint, use **Event BeginPlay**, **Get Player Controller** for player 0, **Create Widget** (set the class and Owning Player), then **Add to Viewport**. If the demo map needs it, enable the cursor and set Game and UI input mode on the demo controller. Test keyboard focus and click in Play In Editor. [Epic's UMG authoring reference](https://dev.epicgames.com/documentation/en-us/unreal-engine/creating-widgets?application_version=4.27)
4. Use the Mod Kit's **Package** action and record the authoring editor version, package output layout and target Steam build. Package from the title-specific editor because tinyBuild's 4.20.3 update required repackaging previously shipped mods. [tinyBuild's engine and Mod Kit update](https://store.steampowered.com/news/posts/?appids=521890&enddate=1570705255&feed=steam_community_announcements)
5. On a clean retail test install, try the official **Modding > Level** selection flow. The official instructions cover Workshop distribution, and the Mod Kit can also package a local file. A local package in the title's **HelloNeighbor\Mods** layout has community precedent. Compare the output structure to a known-good package before staging it. A pass here confirms the widget cooks, mounts, and receives focus/click input in the retail executable. [Official packaging and player workflow](https://store.steampowered.com/news/posts/?appids=521890&enddate=1529348014&feed=steam_community_announcements) · [Local package layout example](https://www.moddb.com/news/drhello-update-30-steam-pak)

## Prove stock title-screen attachment

The official Modding workflow selects level and Neighbor content after the title screen already exists. I found no documented hook in that workflow that grants a Workshop package automatic startup code or a slot in the stock title menu. A mod map's custom opening screen only passes the first test.

Once the marker cooks, use the title-screen probe in [retail integration notes](RETAIL-INTEGRATION.md) to verify which of **BP_WidgetStartMenu_C** or **BPW_StartGame_C** is live, when its panel exists, and what owns focus. In a development install with a verified hook, attach one original button to the confirmed stock menu container on the game thread. Track its owning instance so an open/close cycle, menu reconstruction or return from gameplay cannot duplicate the button. Use the same probe label and panel to keep the runtime test independent of the lobby backend. [UE4SS game-thread dispatch reference](https://docs.ue4ss.com/lua-api/global-functions/executeingamethread.html)

| Trial | Pass condition |
| --- | --- |
| Cold launch through Steam | One Kaffeins Patches entry appears on the original title screen before selecting any mod map. |
| Keyboard, mouse, and controller | The entry opens the panel with each input and preserves stock focus and navigation on Back. |
| Exit to menu and reopen | The entry and panel continue to work after menu reconstruction with no duplicate attachment. |
| Patch disabled on restart | Standard title navigation is available and the probe entry is absent. |

After those tests, connect each control to its actual capability. The panel needs separate statuses for a prepared startup workaround and an active game process, and for LAN lobby control versus multiplayer hooks verified in the shipping game.

## Mod Kit status

The installed Hello Neighbor Mod Kit (UE 4.20.3) successfully cooked the empty `KaffeinsRetailProbe` map. UnrealPak listed the map under the expected plugin mount point. Loading this package through Modding in the Steam build and cooking an original Widget Blueprint are still open. See [Mod Kit findings](MODKIT-FINDINGS.md).

The Mod Kit and Steam installation both contain `BackButton_1`, `Back1`, `BackText_1`, `NormalFont`, and the game's `tick` texture. The live menu references those assets from Steam. Patches & Stability uses the stock tick for the installed state, with a drawn glyph if the texture cannot load.

## Live source-backed preview

The UE4SS route reached the stock Steam title screen on build 4340169 with the earlier multiplayer mod disabled. The original Kaffeins row is a child of the same VerticalBox as the native Modding entry. It reuses BackButton_1 and the stock label font. The row participates in the stock selector. Enter opens the patch menu and Escape returns to the previous page. Multiplayer gameplay and physical input verification remain separate tests. See [native-menu/README.md](native-menu/README.md).
