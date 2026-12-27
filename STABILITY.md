# Steam stability diagnostics & diagnostic bundles

Run from the `HN-Patches` folder. Add `--json` for machine-readable output and `--check-network` for an opt-in, strictly read-only network/firewall readiness check.

~~~powershell
python stability.py
python stability.py --check-network
python stability.py --check-network --json
~~~

For a custom Steam or Saved directory, pass `--game` or `--saved`. Output uses strict allowlist sanitization (`sanitize_report()`) and omits absolute paths, crash IDs, raw messages, rule names, IP addresses, and custom environment values. Supports both modern (`"path"`) and legacy (`"1"`) `libraryfolders.vdf` layouts and rejects XML DTD/ENTITY payloads (including UTF-16 null-stripped variants).

## Crash classification (11 categories)

In-memory classification distinguishes:

- `startup_openssl_cpu_cap` (guarded against runtime `Assert` logs containing `libcrypto` in stack frames)
- `render_thread_timeout` (checked before `assertion` because UE sets `IsAssert=true`)
- `graphics_device_error` (DXGI/D3D/GPU driver/VRAM)
- `network_connection_error` (Winsock/`WSAE*`/`NetDriver`/SteamAPI/firewall — avoids skeletal-mesh `Socket` false positives)
- `mod_asset_mismatch` (PAK/uasset/Blueprint/`LinkerLoad`/HN1MP)
- `out_of_memory` (incl. UE `4.20` `bIsOOM=1`/`true` and word-boundary `\boom\b`)
- `access_violation`
- `assertion` (checked before `null_pointer`)
- `null_pointer`
- `unclassified`
- `unreadable`

Anonymous `crash_context_signals` counts track `modded_gamestate_crashes`, `base_gamestate_crashes`, and `render_timeout_exceeds_uptime` (with `math.isfinite()` guards) without ever exposing raw `GameStateName`, crash IDs, or timestamps.

## Startup compatibility & launch-option wrapper (`patch_install.py`)

tinyBuild publishes `OPENSSL_ia32cap=:~0x20000000` for the Intel startup crash (keep the leading colon). `patch_install.py` never modifies global environment variables, Steam files, or firewall rules:

- Strict backward-compatible commands: `status`, `prepare`, `remove`
- Safe quote-aware commands: `inspect`, `prepare-safe`, `remove-safe`, `upgrade`
- `cmd.exe` vs. `CommandLineToArgvW` validation rejects `\r`/`\n`/`\0`, `%`, unbalanced quotes, mid-token quotes (e.g. `-a" "-b`), odd backslashes before `"`, unquoted `&|<>^()`, existing `%command%`, and conflicting/missing-colon `OPENSSL_ia32cap`; detects duplicate, malformed, or legacy wrappers and preserves safe custom user args across wrap, upgrade, and undo. Real Windows `cmd.exe` execution tests verify safe forwarding of spaces, `(x86)`, quotes, `a&b`, and `!` delayed-expansion safety.

On this PC, Steam build `4340169` was found and `OPENSSL_ia32cap=:~0x20000000` was already present at machine scope and inherited by the diagnostics process. **Actual Steam-to-game process inheritance remains a retail test.** [tinyBuild startup support](https://tinybuild.theymes.com/hc/en/hello-neighbor/articles/pc-the-game-crashes-at-start-17), [Intel compatibility guidance](https://www.intel.com/content/www/us/en/developer/articles/troubleshooting/openssl-sha-crash-bug-requires-application-update.html)

## Read-only network & firewall readiness (`--check-network`)

When enabled, `stability.py --check-network` checks (without changing anything):

- Loopback bind readiness
- Running Steam client process
- Active Windows Firewall profile state
- Per-app Windows Defender Firewall aggregate rule counts for `HelloNeighbor-Win64-Shipping.exe` (no rule names, paths, or IPs emitted; any firewall exception remains an explicit per-app user choice)

Latest local read-only run (`#10`): loopback ready, Steam running, firewall profile enabled, `inbound allow=2`, `inbound block=0`, `outbound allow=0`, `outbound block=0`.

## Saved render-thread timeouts & modded crash context

Latest local read-only scan (`#9`, `#12`): **3 saved crash reports** (UE `4.20.2`, all `bIsOOM=0`):

- **2 `render_thread_timeout`** assertions on base engine **`GameState`** with identical callstacks and reported wait **exceeding** `SecondsSinceStart` (`132791.62s` vs `22056s`; `3343.74s` vs `523s`). The underlying cause remains unverified (consistent with possible OS sleep/Modern Standby clock jump or idle GPU stall).
- **1 `unclassified`** native crash (`IsAssert=false`, empty `ErrorMessage`, `SecondsSinceStart=818`) on modded **`BP_GameState_C`** (HN1MP-only class).

Compare clean and modded runs on the same build and graphics settings, and keep startup workaround, render-thread timeouts, and firewall/network symptoms as separate test runs. [tinyBuild general troubleshooting](https://tinybuild.theymes.com/hc/en/hello-neighbor/articles/general-troubleshooting-24)

## Privacy-scrubbed diagnostic bundle exporter (`diagnostics_export.py`)

Combines a sanitized stability report, optional server/client/Lua `[KaffeinsRetailProbe][JSONL]` trace events, 9 divergence categories (`item_visibility_mismatch`, `state_hash_or_rev_mismatch`, `cutscene_barrier_issue`, `water_effect_leak`, `supermarket_cart_mismatch`, `force_death_failure`, `late_join_or_reconnect_issue`, `connection_or_firewall_issue`, `second_neighbor_issue`), and remediation hints into a strict schema `1.0` JSON bundle (`allow_nan=False`, atomic write, caller-supplied bundle re-sanitization):

~~~powershell
python diagnostics_export.py --check-network --text
python diagnostics_export.py --client-trace client.jsonl --server-trace server.jsonl --out bundle.json
~~~

Scrubbing drops sensitive keys, redacts Windows/UNC/POSIX paths (including spaces and forward slashes), IPs, SteamID64, GUIDs, emails, UE4CC crash IDs, Bearer tokens, and prefixed secret key-values (`wrong_password=`, `resume_token=`, case-insensitive `OPENSSL_IA32CAP=`), aliases arbitrary player/session IDs, and strips non-finite floats. In the desktop client (`app.py`), **Stability tools -> Export bundle...** automatically ingests live scrubbed client + cached server traces via `trace_provider`, and honors the network-probe checkbox immediately.

## Modded host and join testing

For multiplayer, keep firewall configuration steady and test launching to the title screen, creating a lobby, joining from a second (and third) Steam account, and staying connected through at least one map transition. Record which step fails and rerun `python diagnostics_export.py --check-network` afterward. Lobby reachability, startup success, modded native crashes, and render-thread stalls are separate test results.

## Detailed crash reports

Run **python stability.py --verbose** for up to ten recent saved reports. Add **--json** for structured output. In-game **Run Diagnostics** also writes crash-report.txt in the native bridge runtime folder. The detailed report includes the saved report file's UTC timestamp, crash type, Unreal version, game state, and timings when available. Treat file time as a correlation aid rather than the precise instant of a crash.
