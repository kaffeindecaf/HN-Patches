# Kaffeins Patches title integration probe

The loader probe adds an original UMG widget to the original Hello Neighbor Steam title menu. It locates the active BPW_StartGame and appends an owned row to the VerticalBox containing the stock Modding button. The row references the installed BackButton_1 texture used by the stock Continue highlight. An owned image behind the button uses that texture, and the details are a separate collapsible widget. The startup and autosave wrapper is outside the insertion path.

## Test in the isolated Steam environment

Use a compatible UE4SS installation in the lab. HelloCraft reports testing on Steam Hello Neighbor with experimental UE4SS v3.0.1-1152-ge3ba1016. The UE4SS construction reference below is pinned to that commit. [HelloCraft development notes](https://github.com/AvanindraPatil/HelloCraft/blob/main/docs/DEVELOPING.md), [UE4SS object construction](https://github.com/UE4SS-RE/RE-UE4SS/blob/e3ba1016/docs/lua-api/global-functions/staticconstructobject.md)

Enable KaffeinsTitleMenu with enabled.txt in its mod directory. After the startup prompt, use Down from Quit or Up from the first entry to select Kaffeins Patches. Enter opens it and Escape goes back. Ctrl+Alt+F8 reports widget counts. See [runtime notes](../README.md) for the selector and build assumptions.

The mock exercises the stock selector, mouse activation, nested navigation, slider visibility, and restoration across menu reconstruction. Run it from HN-Patches with the existing work cache.

    rtk proxy npm --offline --cache .\work\retail-npm-cache exec --yes --package fengari-node-cli@0.1.0 -- fengari .\native-menu\loader\tests\title_menu_mock.lua
