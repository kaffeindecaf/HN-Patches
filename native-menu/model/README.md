# Native title menu model

The Lua module defines the Kaffeins Patches title entry, category pages, focus order, and capability gates. It does not create Unreal widgets or enable features on its own.

## Retail asset references

- Interactive title widget class â€” /Game/UMG/Start/BPW_StartGame.BPW_StartGame_C. The cooked title widget has CanvasPanel, VerticalBox, Overlay, WidgetSwitcher, Buttons, ButtonsMenuPause, ButtonSelector, LinkButtons, SelectButton, and SetUserFocus names. Confirm which panels and slots are live before inserting the tab.
- Startup wrapper class â€” /Game/UMG/Start/BP_WidgetStartMenu.BP_WidgetStartMenu_C. It imports the interactive title widget and contains startup overlays.
- Text â€” the title widget imports /Game/Fonts/NormalFont and /Game/Fonts/FuturaOrto_Font. Prefer inheriting a live stock button's font settings and brushes. The cooked BackButton references do not establish which local split package to load directly.
- Input hints â€” the title widget imports /Game/UMG/Images/Icon_Gamepad_A and /Game/UMG/Images/Icon_Gamepad_B. The wrapper imports /Game/UMG/Images/Icon_Enter. These textures are present in the Steam installation.

These observations are from the locally installed Steam build 4340169. Package and class names were inspected read-only. Live widget instances and resolved slot properties require a running game. No assets are copied into this project.

## Adapter contract

Load menu.lua as a local module. Register the native button from Model.entry. Scope one model instance to one local player/controller and one live title menu. When the adapter receives a title activation, dispatch open. Route up/down to previous/next, mouse focus to focus with a row ID, confirm to activate, and escape/controller back to back. Forward focus effects to UMG. A close effect restores focus to the injected title entry and releases the mod's input binding. Return stock input handling when no patch page is open.

Each view contains the active page, title, focus ID, and rows. Disabled rows remain focusable so the adapter can show their unavailable reason. They never emit feature actions. Call set_capabilities with available action IDs and confirmed toggle settings. Capabilities accept true for an implemented action or a string for an unavailable reason. On a toggle action, execute the backend operation first and reflect the returned state only after success. The desired field conveys the requested toggle state.

From the repository root, run lua tests/test_native_menu_model.lua. The tests exercise opening and closing, focus wrapping and restoration, unsupported actions, and toggle state confirmation.
