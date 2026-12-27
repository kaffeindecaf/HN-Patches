# Steam matchmaking and N-player admission

Target the original Windows Steam release, [Hello Neighbor App 521890](https://store.steampowered.com/app/521890/Hello_Neighbor/), starting with installed Steam build `4340169`. The shipping executable and Mod Kit / runtime integration need to expose the Steam and game callbacks described here. **The standalone desktop lobby (`server.py` / `lobby_access.py` / `app.py`) is an N-player (default 4, configurable `2–16`) local test fixture using plain HTTP and mock `steam_id` strings — it has no Steam account identity, Steam auth tickets, encrypted credential transport, or gameplay net driver.** The Epic-hosted Hello Neighbor Mod Kit is an authoring dependency only.

## Retail gate

1. Use the supported retail loading probe in [RETAIL-INTEGRATION.md](RETAIL-INTEGRATION.md). Launch the same unmodified Steam game build through Steam on two (and later three) machines signed in to separate accounts with access to the game. Use a project-owned test level and matching probe packages.
2. From the loaded probe, establish whether the game exposes `OnlineSubsystemSteam` rather than the offline/null subsystem. Record the active subsystem, reported App ID (`521890`), whether a logged-in identity is valid, which test map is loaded, and the active net driver. Log the result without exporting Steam IDs or credentials.
3. Inspect the matching UE `4.20` API and Mod Kit content for available session, identity, friends, and game invite hooks. Try creating and finding a probe session, then accepting an invite with the game running and closed. Verify that joining creates a networked pawn, that guest-owned movement input reaches the host, and that all clients see a replicated test marker. A successful lobby callback alone is insufficient.
4. Verify that the player identity used at admission is authenticated by the transport or by a supported Steam authentication flow (`BeginAuthSession`). If Blueprints expose only presence or a display name, keep Steam admission disabled pending an authorized bridge. Later Unreal documentation serves as reference only and requires verification against build `4340169`. [Epic Online Subsystem](https://dev.epicgames.com/documentation/unreal-engine/online-subsystem?application_version=4.27) · [Epic Online Subsystem Steam](https://dev.epicgames.com/documentation/unreal-engine/online-subsystem-steam?application_version=4.27)

Avoid shipping Valve SDK binaries, test app configuration, or proprietary game assets with the project.

## Create, discover, and invite

The in-game **Steam Matchmaking** screen uses the installed Steam v139 matchmaking and friends interfaces. It publishes build and protocol metadata, presents matching public results and friend lobbies, and supports host selection of the act and an invite recipient. The owner advertised in discovery is checked against Steam's authoritative lobby owner after joining. All three lobby modes travel through the retail companion's Steam packet channel and local game worlds. World snapshots and guest frames are gated on admission.

Password admission uses TLS 1.3 with a per-lobby certificate retrieved from the verified owner's lobby data. Only the public certificate is published. A password from the game UI is handed to the bridge in a short-lived local file and read into memory. It is never placed in lobby data, bridge state, or travel URLs. Friends Only checks the Steam packet sender's identity, Steam lobby membership, and the host account's current Steam relationship, including during play. Separate application auth tickets are not used in this packet path.

The installed portable bridge passed a single-account test that created Open, Password Only, and Steam Friends Only lobbies, checked their metadata, and generated the Act 2 launch request for each. It left each test lobby. The installed Steam game opened the new menu and completed filtered discovery. Guest admission and invite delivery still require another Steam account. For local checks, run `python -m unittest discover -s tests -p test_steam_matchmaking.py -v`.

| Mode | Standalone prototype (`lobby_access.py`) | Real Steam discovery | Real Steam host admission |
| --- | --- | --- | --- |
| Open | Verified (query filters, build/protocol check, capacity) | Public Steam lobby filtered for project ID & compatible protocol | Authenticated Steam peer, compatible build, available slot |
| Password Only | Verified (PBKDF2-SHA256 constant-time, atomic `5`/30s rate limit, never leaked) | Same browser as Open, with a lock indicator | Same plus current password through an authenticated, encrypted admission channel |
| Steam Friends Only | Verified with **mock** `steam_id` allowlist/blocklist + live eviction + `revoked_tokens` | Steam friends' playing/joinable view and Steam overlay invites | Verify authenticated peer is a current, immediate Steam friend of the actual gameplay host |

Steam's friends-only lobby type also permits invitees. Joining that lobby therefore cannot grant gameplay admission by itself. A direct or forwarded invite to a non-friend, pending friend request, friend of another guest, or blocked user must be rejected at the host, and a withdrawn friendship must disqualify later admission, live participation, or reconnect. Check relationship status on the host via Steam friends APIs and the transport-verified peer identity — never compare persona names or trust a Steam ID from an unauthenticated JSON or Blueprint parameter. [Valve matchmaking modes](https://partner.steamgames.com/doc/api/ISteamMatchmaking#ELobbyType) · [Valve GetFriendRelationship](https://partner.steamgames.com/doc/api/ISteamFriends#GetFriendRelationship)

Run public searches and the Steam friends view separately. Filter public lists by project identifier (`kaffeins-patches`), multiplayer protocol (`2.0.0`), compatible Steam build (`4340169`), and selected region. Publish only bounded display and routing metadata (project ID, build, protocol, lobby title, access mode, act, phase, verified host routing identity where required, and available slots). **Never publish passwords, salts, hashes, session tokens, or save data** in public or member metadata, rich presence, invite strings, or travel URLs. [Valve matchmaking and lobbies](https://partner.steamgames.com/doc/features/multiplayer/matchmaking)

## Admission and gameplay flow

1. **Find** a compatible lobby and read its owner, advertised route, access mode, modifiers preview, and session phase. **Join** is asynchronous, cancellable, and timeout-bounded; late results after cancellation clean up abandoned lobby membership or connections.
2. **Connect** to the advertised host using a verified network driver or approved Steam P2P path, confirming the authenticated host identity matches the expected host. Validate Steam auth tickets asynchronously before admission and close/cancel tickets per Valve's lifecycle. [Valve user authentication](https://partner.steamgames.com/doc/features/auth) · [Valve ISteamUser](https://partner.steamgames.com/doc/api/ISteamUser#BeginAuthSession)
3. **Admit** with verified host relationship or password, matching app/build/protocol, host phase, and capacity (`2–16`, default `4`). Rate-limit repeated password attempts per authenticated peer and time out pending reservations. Admitted state gates actor possession, gameplay RPCs, and snapshot transfer.
4. **Synchronize** from the listening host using one initial authoritative snapshot (`act`, `current_boundary`, `checkpoint`, `epoch`, `state_rev`, `state_hash`, items, world, cart, modifiers, and safe spawn). Apply deltas only after matching `state_rev` and `state_hash`; fall back to a full snapshot on gap or mismatch. Queue joins arriving during a cutscene at a safe checkpoint with clear UI status. See [MULTIPLAYER-SYNC.md](MULTIPLAYER-SYNC.md). [Epic client-server model](https://dev.epicgames.com/documentation/en-us/unreal-engine/client-server-model?application_version=4.27)
5. **Play and reconnect.** Keep camera effects owner-local (water wobble), interpolate remote movement, and reserve reliable delivery for sparse state transitions. After a temporary connection loss, reauthenticate the same Steam account, recheck access/friendship revocation, and resync without duplicating actors. If the gameplay host closes or leaves, end the session cleanly — Steam lobby ownership transfer alone cannot migrate an Unreal world. [Epic networking overview](https://dev.epicgames.com/documentation/en-us/unreal-engine/networking-overview?application_version=4.27)

Test native Unreal session and `SteamNetDriver` support first, then evaluate Steam Networking Sockets / Steam Datagram Relay eligibility separately. Keep lobby discovery, connection transport, and gameplay replication measurable as three distinct checks. [Valve networking sockets](https://partner.steamgames.com/doc/api/ISteamNetworkingSockets) · [Valve Steam Datagram Relay](https://partner.steamgames.com/doc/features/multiplayer/steamdatagramrelay)

## Failure feedback

| Result | User-facing status | Expected state |
| --- | --- | --- |
| Offline, Steam context unavailable, or subsystem offline | Steam is unavailable. Reconnect and try again. | No Steam sessions advertised and no guessing identity |
| No matching sessions | No compatible lobbies found | Browser stays usable with filters and reload |
| Wrong password, rate limit, or non-friend | Incorrect password / too many attempts / host accepts Steam friends only | Release pending slot and preserve the menu |
| Full or no longer joinable | Lobby full, starting, or closed | Refresh the row and allow a new selection |
| Build or protocol mismatch | Host and guest need matching versions | Display both versions, release pending slot before gameplay |
| Timeout, relay unavailable, or blocked connection | Could not connect to the host | Drop partial state, show Retry and Back, keep firewall settings intact |
| Transition in progress | Waiting to join at the next safe point | Show act/phase and allow cancellation |
| Host gone or Steam lobby owner changed | Host session ended | Release actor/join state and return to the menu |

## Retail acceptance matrix

All rows below remain **UNVERIFIED in shipping Steam build `4340169`**:

- **Two and three machines, distinct Steam accounts:** Create each access mode, verify browser vs. friends visibility and joining, and verify rejection of non-friends, another guest's friend, blocked, and pending relationships across browser, friends list, warm invite, cold invite, and live connection (including mid-session unfriend/block revocation).
- **Password secrecy:** Verify unrelated accounts can see a Password Only lobby but receive zero world data prior to admission. Verify wrong/right password, rate limiting, and zero leakage in public metadata, diagnostics, or logs.
- **Session lifecycle:** Test cancellation during discovery, invite, connection, and auth; simultaneous joins for the last seat; host close or Steam disconnect; and starting a fresh session without restarting the game.
- **Gameplay & smoothness:** Connect on LAN and separate internet connections, test with ~100 ms RTT/jitter/loss, join Act 2 mid-puzzle and mid-cutscene, reconnect without duplicating actors, and test water wobble independently across 2P and 3P.
- **Scope:** Log Steam build, mod version, protocol, active subsystem/driver, and host/guest roles using session-local scrubbed correlation IDs. Desktop/standalone tests (`tests/test_fault_injection.py`, `tests/test_server.py`, `tests/test_client.py`) never mark a retail Steam test complete.
