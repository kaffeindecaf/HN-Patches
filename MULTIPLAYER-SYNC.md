# Multiplayer Synchronization Architecture & Protocol Reference

This document describes the **N-player (2, 3, 4+ players; default capacity 4, configurable 2–16) host-authoritative synchronization engine** implemented in the standalone **Kaffeins Patches** Python prototype (`protocol_version = "2.0.0"`, `mod_version = "0.2.0"`, target retail game Steam App `521890`, build `4340169`, Unreal Engine `4.20.2`).

> **Scope note:** All runtime behavior described here is implemented and verified in the standalone Python/HTTP/Tkinter prototype and aligned with the read-only Lua probe adapter stub (`ADAPTER_MODE = "read_only_stub"`). **No sync code has been bound to or executed inside the shipping `HelloNeighbor-Win64-Shipping.exe` yet.** See [MULTIPLAYER-HANDOFF.md](MULTIPLAYER-HANDOFF.md) for the exact verified vs. unverified boundary table and retail completion checklist.

## 1. Design Principles

- **Host authority:** One host owns canonical world state, transition IDs, epochs, revision increments, Neighbor AI modifiers, and admission decisions. Clients submit intents and render only authoritative state.
- **No hardcoded 2-player limits:** Every roster, cutscene barrier, item owner, water flag, locker state, recovery ticket, and cart action operates on arbitrary N connected players (configurable `2..16`, default `4`).
- **Deterministic derived visibility:** Item visibility is never controlled by ad-hoc client RPCs. Each item's `visible`, `visible_in_world`, `render_mode`, and `checksum` are derived purely from its authoritative `state`, `owner_player_id`, and `location`.
- **Self-healing divergence recovery:** Monotonic `state_rev`, `epoch`, deterministic SHA-256 composite and per-subsystem `state_hash`, and a bounded delta ring buffer allow clients to detect revision gaps, stale replies, or state drift and automatically fall back to a full snapshot resync.
- **Backward compatibility:** v1 lobby routes (`/health`, `/api/health`, `/api/lobbies`, create/join/ready/start/checkpoint/leave/reconnect) continue to work alongside v2.0.0 sync routes.
- **Strict secret & PII hygiene:** Passwords, PBKDF2 salts/hashes, bearer/session tokens, and unredacted identifiers are excluded from lobby listings, snapshots, and diagnostic trace outputs.

## 2. Module Map

| File | Role |
| --- | --- |
| [campaign_data.py](campaign_data.py) | Canonical catalog: 15 campaign boundaries (`A1-INTRO`–`FINALE-2`), acts `1–3`, prerequisites, 23 items (including `item_a1_red_key` and 8 Fear Supermarket items), 41 world objects, abilities (`crouch_concealment`, `shove`, `double_jump`), Finale requirements, and Neighbor modifier bounds. |
| [sync_engine.py](sync_engine.py) | Host-authoritative N-player state machine (`SyncEngine`, `PlayerState`, `ItemRecord`, `ActiveTransition`, `SyncError`): items, delta ring buffer, `state_hash`, cutscene barriers, world/routes, cart, water, abilities, modifiers, dual-Neighbor dedup, recovery hook, Finale-1/2, request idempotency cache, trace buffer. |
| [recovery.py](recovery.py) | Generalized N-player `PersonalRecovery` state machine (`CatchTicket`, `RecoveryReply`, `RequestStatus`) handling requester-only Force Death, `member_gen`, transition deferral, synthetic catch tickets when Neighbor AI is unavailable, global-reset-only unavailability, and dual-Neighbor catch deduplication. |
| [lobby_access.py](lobby_access.py) | `LobbyAccessPolicy`, PBKDF2-SHA256 constant-time password verification, atomic per-peer attempt rate limiting (`5` attempts / `30.0s`), Friends Only host allowlist/blocklist (`MAX_ALLOWLIST_SIZE = 64`), protocol/build compatibility checks, and browser query filtering. |
| [server.py](server.py) | Multi-threaded v2.0.0 HTTP lobby/session server (`LobbyStore`, `LobbyHttpServer`, `LobbyHttpHandler`), lease-expiry cleanup (`RECONNECT_GRACE_SECONDS = 120`, `MAX_LOBBIES = 128`, `MAX_REQUEST_BYTES = 4096`), strict JSON validation (`parse_constant`, `_safe_finite_float`, `allow_nan=False`), live Friends Only eviction + `revoked_tokens`, and opt-in `FaultInjector` (OFF by default). |
| [app.py](app.py) | Headless `ClientController` + thin 7-tab Tkinter `LobbyClient` view: multi-slot inflight tracking, monotonic `state_rev` guard, independent stdlib SHA-256 `state_hash` verifier, local item drift detector, request coalescing/idempotency, non-blocking `_InlinePromptDialog`, and live `trace_provider` hook into `stability_ui.open_stability_tools`. |
| [diagnostics_export.py](diagnostics_export.py) | Privacy-scrubbed diagnostic bundle generator (`SCHEMA_VERSION = "1.0"`, `build_diagnostic_bundle`, `export_diagnostic_bundle`, `format_diagnostic_bundle`) ingesting server/client/Lua JSONL traces, classifying 9 divergence categories, and emitting remediation hints. |
| [probes/retail-loader/KaffeinsRetailProbe/Scripts/sync_adapter.lua](probes/retail-loader/KaffeinsRetailProbe/Scripts/sync_adapter.lua) | Pure-Lua `read_only_stub` contract mirror aligned with v2.0.0 (`ready_for_live_bind = false`): boundary/item/endpoint specs, `state_rev`/`state_hash` delta-gap evaluator, Red Key/water/cart mismatch detectors, and idempotent Force Death sequencer. |

## 3. Protocol & HTTP API Contract (v2.0.0)

### Core Constants (`campaign_data.py`, `server.py`, `lobby_access.py`)

- `PROJECT_ID = "kaffeins-patches"`, `PROTOCOL_VERSION = "2.0.0"`, `SUPPORTED_PROTOCOLS = ("2.0.0", "1.0.0")`, `MOD_VERSION = "0.2.0"`
- `TARGET_STEAM_APP_ID = 521890`, `TARGET_STEAM_BUILD_ID = "4340169"`
- `SUPPORTED_REGIONS`: `global`, `na-east`, `na-west`, `eu-west`, `eu-central`, `ap-east`, `sa`, `lan`
- Default lobby capacity: `4` (configurable `2..16`), `MAX_LOBBIES = 128`, `MAX_REQUEST_BYTES = 4096`, `RECONNECT_GRACE_SECONDS = 120`
- Password brute-force limit: `PASSWORD_MAX_ATTEMPTS = 5` per `PASSWORD_WINDOW_SECONDS = 30.0`, reserved atomically under `LobbyStore._lock` keyed by `addr:<peer_addr>` (plus `steam_id` when supplied) to block both name-rotation and concurrent burst TOCTOU races.

### Structured Error Shape

All `4xx`/`5xx` responses return:

```json
{
  "error": "Human-readable explanation.",
  "code": "conflict_item_taken",
  "details": {},
  "snapshot": { "...optional current authoritative SyncSnapshot on conflict..." }
}
```

Key typed error codes include: `wrong_password`, `password_required`, `rate_limited`, `friends_only_denied`, `lobby_full`, `duplicate_player_name`, `protocol_mismatch`, `build_mismatch`, `invalid_membership`, `lobby_not_found`, `host_only`, `session_already_started`, `session_not_started`, `guests_not_ready`, `conflict_item_taken`, `conflict_item_unavailable`, `stale_item_revision`, `not_item_owner`, `missing_required_item`, `transition_already_active`, `transition_already_completed`, `no_active_transition`, `stale_transition_id`, `invalid_epoch`, `wrong_world_act`, `not_transition_participant`, `player_queued_for_transition`, `invalid_modifier_bounds`, `force_death_rejected`, `force_death_duplicate`, `force_death_already_caught`, and `force_death_unavailable`.

Non-finite JSON literals (`NaN`, `Infinity`, `-Infinity`) and overflowing huge integers (e.g. `10**400`) are rejected with HTTP `400` via `parse_constant` and `_safe_finite_float()`, and all responses serialize with `allow_nan=False`.

### Endpoints

| Method & Path | Auth | Purpose & Key Payload / Response Fields |
| --- | --- | --- |
| `GET /health`, `GET /api/health` | Public | Liveness check (`{"ok": true}`). |
| `GET /api/catalog` | Public | Returns project/protocol/build IDs, regions, acts, all 15 `boundaries`, `abilities` (dict), supermarket item IDs, Neighbor modifier bounds/presets, and Finale requirements. |
| `GET /api/lobbies` | Public / optional `steam_id` | Query filters: `region`, `q`, `access`, `act`, `compatible_only=1`, `protocol`, `build`, `steam_id`. Returns `{"lobbies": [LobbySummary]}` with `joinable`, `compatible`, `modifiers`, `allowlist_count`. `friends_only` rooms are hidden unless `steam_id` is the host or an active non-blocked friend. No members, passwords, hashes, or tokens exposed. |
| `POST /api/lobbies` | Public | Creates lobby (`name`, `player`, `act`, `visibility` `open`/`password`/`friends_only`/`friends`, optional `password`, `capacity` `2..16`, `region`, `protocol_version`, `steam_build_id`, `mod_version`, `steam_id`, `allowed_friends`, `modifiers`, `transition_timeout_s`). Returns `201 {lobby, token, player_id, member_gen, is_host, session_id, snapshot}`. |
| `GET /api/lobbies/{id}` | Public or `?token=` | Returns `{lobby}` plus `{snapshot}` when a valid member token is supplied. |
| `POST /api/lobbies/{id}/join` | Access policy | Enforces `open`, `password` (PBKDF2 constant-time outside store lock + atomic rate limit), or `friends_only` (host allowlist/blocklist), build/protocol compatibility, and capacity under lock. Returns `{lobby, token, player_id, member_gen, is_host, session_id, queued, snapshot}`. |
| `POST /api/lobbies/{id}/reconnect` | Token | Validates optional `steam_id` strictly against `member.steam_id` (prevents spoofed revocation bypass and rejects non-string types with `400`). Re-checks `friends_only` revocation. Accepts `since_rev`, `state_hash`; returns `{lobby, token, player_id, member_gen, is_host, session_id, snapshot, sync}`. |
| `POST /api/lobbies/{id}/ready` | Token | Sets `ready` bool before session start. |
| `POST /api/lobbies/{id}/start` | Host | Starts session once at least one guest is joined and all guests are ready. |
| `POST /api/lobbies/{id}/checkpoint` | Host | Updates `checkpoint` (and optional `boundary_id`) after session start. |
| `POST /api/lobbies/{id}/leave` | Token | Host leave closes the room (`{"lobby": null}`). Guest leave calls `engine.remove_player`, safely releasing items, water, lockers, Force Death pending state, and cutscene barriers. |
| `POST /api/lobbies/{id}/friends` | Host | `op`: `add` \| `remove` \| `block` \| `unblock` \| `set`. Immediately evicts removed/blocked connected guests, records their token in `lobby.revoked_tokens`, and triggers `engine.remove_player(..., reason="friendship_revoked")`. |
| `GET\|POST /api/lobbies/{id}/snapshot` | Token | Returns full authoritative `{snapshot, lobby}`. |
| `GET\|POST /api/lobbies/{id}/sync` | Token | Takes `since_rev` and optional `state_hash`. Returns `{mode: "noop" \| "delta" \| "full", reason?, state_rev, state_hash, epoch, events, snapshot?, lobby}`. |
| `POST /api/lobbies/{id}/items` | Token | `op`: `pickup` \| `drop` \| `place` \| `use`; `item_id`, optional `target_id`, `location`, `expected_rev`, `request_id`. On `409` conflict, includes authoritative `item` and `snapshot`. |
| `POST /api/lobbies/{id}/world` | Token | `object_id`, `op`: `unlock` \| `open` \| `close` \| `remove_boards` \| `toggle_switch` \| `set_valve` \| `deploy_ladder` \| `move_prop` \| `enter_locker` \| `exit_locker`. |
| `POST /api/lobbies/{id}/cutscene` | Token | `op`: `trigger` \| `ready` \| `loaded` \| `ack` \| `skip` \| `retry_checkpoint` \| `check_timeout` with `boundary_id`, `transition_id`, `epoch`, `act`, `request_id`. |
| `POST /api/lobbies/{id}/water` | Token | `op`: `enter` \| `exit`, optional `water_zone`, `request_id`. Strictly scopes state to the calling player. |
| `POST /api/lobbies/{id}/cart` | Token | `op`: `add` \| `remove` \| `checkout` \| `reset`, optional `item_id`, `reason`, `request_id`. Blocks queued late-joiners from resetting the cart. |
| `POST /api/lobbies/{id}/abilities` | Token | `op`: `grant`, `ability_id`, optional `target_player_id`. |
| `POST /api/lobbies/{id}/modifiers` | Host | Updates `speed_preset`, `speed_multiplier`, `second_neighbor_enabled`, `detection_range`, `reaction_time`, `chase_persistence` within `[0.5, 2.0]`. |
| `POST /api/lobbies/{id}/neighbor` | Host | `op`: `catch` \| `dual_catch` \| `set_state`. |
| `POST /api/lobbies/{id}/recovery` | Token | `op`: `request` \| `ack` \| `fail` with monotonic `request_id` / `ticket_serial` / `reason`. |
| `POST /api/lobbies/{id}/finale` | Token | `op`: `activate_device` \| `enter_upper_house` \| `advance_defense` \| `complete`. |
| `GET\|POST /api/lobbies/{id}/diagnostics` | Token | Queries ring-buffered, scrubbed trace events (`since_seq`, `limit`). |

### Request Idempotency Cache

`_get_cached_request` and `_store_cached_request` in `sync_engine.py` keep a bounded cache (`MAX_REQUEST_CACHE_PER_PLAYER = 64`) keyed by `(scope, op, request_id)` per `(player_id, member_gen)`. Reusing the same `request_id` string across different endpoints or operations (e.g., `items` vs. `world`) never collides.

## 4. Authoritative Item & Act 1 Red Key Visibility Model

Every replicated item (23 canonical entries in `campaign_data.py`, led by `item_a1_red_key`) is represented by `ItemRecord` with fields:

`item_id`, `name`, `act`, `zone`, `state`, `location`, `fallback_spawn`, `owner_player_id`, `owner_gen`, `placed_target`, `target_object_id`, `objective_critical`, `consumable`, `supermarket_item`, `required_for_checkout`, `revision`, `visible`, `visible_in_world`, `render_mode`, `checksum`.

### Lifecycle States & Derived Visibility

| `state` | `visible_in_world` | `visible` | `render_mode` / Meaning |
| --- | --- | --- | --- |
| `world` | `True` | `True` | Present at `location` in world; interactable for pickup. |
| `placed` | `True` | `True` | Placed on `placed_target` (e.g. cart slot or socket). |
| `carried` | `False` | `True` | Held by `(owner_player_id, owner_gen)`; hidden from world floor, rendered in owner's hand/slot. |
| `consumed` | `False` | `False` | Consumed after unlocking target (e.g. Red Key used on `door_a1_basement`). |
| `hidden_story` | `False` | `False` | Hidden pending story state or transition gate. |

Note the critical distinction between `visible` (rendered anywhere) and `visible_in_world` (rendered on the world floor). Both `app.py` (`verify_local_items_against_snapshot()`) and `sync_adapter.lua` (`detect_item_visibility_mismatch()`) check `visible_in_world` and `revision` (avoiding false positives on carried keys stuck in `FM_Inventory`).

### Conflict & Safety Rules

- **Atomic single-winner grabs:** Simultaneous pickups serialize inside the host lock. The loser receives HTTP `409` (`conflict_item_taken`, or `stale_item_revision` when supplying an outdated `expected_rev`) plus the authoritative `item` and full `snapshot`.
- **Safe release on interruption:** On player disconnect, explicit leave, lease expiry (`120s`), Neighbor catch, or Force Death, `_release_player_items()` drops carried objective items to `location` if safe or `fallback_spawn` if the player's location is in `_UNSAFE_DROP_LOCATIONS` (`""`, `"void"`, `"out_of_bounds"`, `"underwater"`, `"invalid"`). Keys are never deleted or duplicated.
- **No inventory cap loss:** Players carry up to `MAX_INVENTORY_SLOTS = 4` items; full inventory rejects pickup cleanly without mutating the world item.

## 5. Monotonic Revision, Delta Event Log & `state_hash` Auto-Resync

- `SyncEngine` maintains a monotonic `state_rev`, a session `epoch`, a compact delta ring buffer (`DEFAULT_DELTA_LOG_SIZE = 256`), and per-revision hashes (`_rev_hashes`, starting at revision `1`).
- `_compute_hashes()` computes deterministic SHA-256 digests (`_short_hash(..., length=16)`) with `sort_keys=True, separators=(",", ":"), allow_nan=False` over five subsystems (`items`, `world`, `cart`, `cutscene`, `players`) plus a composite `state_hash`.
- `sync_since(since_rev, state_hash)`:
  - Returns `mode = "noop"` when `since_rev == state_rev` and `state_hash` matches (if supplied).
  - Returns `mode = "delta"` with ordered `{rev, event_id, epoch, kind, payload, state_hash_after}` entries when `since_rev` is inside the ring buffer window and the client's hash matches `_rev_hashes[since_rev]`.
  - Automatically returns `mode = "full"` with the complete `SyncSnapshot` and an explicit `reason` whenever `since_rev` is behind the ring buffer, ahead of the server (`future_rev`), missing from `_rev_hashes`, or disagrees on `state_hash`.
- On the client side (`app.py` `ClientController`), an independent stdlib SHA-256 verifier checks every received snapshot and rejects malformed snapshot shapes (returning `(False, "snapshot verification error: ...")` instead of silently passing). Out-of-order stale revisions are dropped, revision gaps or hash mismatches trigger `request_full_snapshot()` (cancelling any superseded inflight poll), and `ok_reconnect()` applies the included `snapshot` before checking `sync` to avoid redundant fetches.

## 6. Cutscene & Transition Barrier State Machine

All **15 campaign boundaries** from [CAMPAIGN-QA.md](CAMPAIGN-QA.md) are defined canonically in `campaign_data.py`:

| ID | Act | Trigger Rule | Barrier Mode | Timeout | Late-Join Policy | Story Neighbor Only | 2nd Neighbor | Grants Ability |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| `A1-INTRO` | 1 | `first_trigger_commits_once` | `all_connected_ready` | `15.0s` | `queue_until_complete` | Yes | No | — |
| `A1-DOOR` | 1 | `first_trigger_commits_once` | `checkpoint_only` | `10.0s` | `immediate` | No | Yes | — |
| `A1-BASE` | 1 | `first_trigger_commits_once` | `all_connected_ready` | `20.0s` | `queue_until_complete` | Yes | No | — |
| `A1-EXIT` | 1 | `first_trigger_commits_once` | `all_connected_ready` | `20.0s` | `queue_until_complete` | Yes | No | — |
| `A2-INTRO` | 2 | `first_trigger_commits_once` | `all_connected_ready` | `15.0s` | `queue_until_complete` | Yes | No | — |
| `A2-ROUTES` | 2 | `first_trigger_commits_once` | `checkpoint_only` | `10.0s` | `immediate` | No | Yes | — |
| `A2-EXIT` | 2 | `first_trigger_commits_once` | `all_connected_ready` | `20.0s` | `queue_until_complete` | Yes | No | — |
| `A3-INTRO` | 3 | `first_trigger_commits_once` | `all_connected_ready` | `20.0s` | `queue_until_complete` | Yes | No | — |
| `A3-HOUSE` | 3 | `first_trigger_commits_once` | `checkpoint_only` | `10.0s` | `immediate` | No | Yes | — |
| `F-MARKET` | 3 | `explicit_barrier` | `all_connected_ready` | `15.0s` | `queue_until_complete` | Yes | No | `crouch_concealment` |
| `F-SCHOOL` | 3 | `explicit_barrier` | `all_connected_ready` | `15.0s` | `queue_until_complete` | Yes | No | `shove` |
| `F-DARK` | 3 | `explicit_barrier` | `all_connected_ready` | `15.0s` | `queue_until_complete` | Yes | No | `double_jump` |
| `A3-BASE` | 3 | `first_trigger_commits_once` | `all_connected_ready` | `20.0s` | `queue_until_complete` | Yes | No | — |
| `FINALE-1` | 3 | `first_trigger_commits_once` | `all_connected_ready` | `20.0s` | `queue_until_complete` | Yes | No | — |
| `FINALE-2` | 3 | `first_trigger_commits_once` | `all_connected_ready` | `20.0s` | `queue_until_complete` | Yes | No | — |

### Barrier Guarantees

- **Host-owned identity:** Each active transition carries a unique `transition_id` and `epoch`.
- **Irreversible commit-once:** Completed boundaries cannot be re-triggered (`transition_already_completed`). Duplicate callbacks return idempotent success; `skip` after `ack` returns `duplicate=True` without overwriting `acked` or bumping `state_rev`.
- **Strict rejection:** Stale `transition_id`, wrong `epoch`, wrong `act`, and non-participant callbacks are rejected with typed errors.
- **Per-player barrier progression:** `pending (0) -> ready (1) -> loaded (2) -> acked|skipped (3)`.
- **Timeout fallback:** `check_timeouts()` completes stalled transitions after `wait_timeout_seconds` with an explicit `fallback_reason` so a lagging player never hangs the session indefinitely.
- **Disconnect & lease-expiry auto-release:** Removing a participant mid-cutscene drops them from the barrier and automatically completes the transition once remaining participants are done (or releases queued late joiners if all active participants disconnect).
- **Late-join safe queueing:** Players joining during a `queue_until_complete` transition are marked `queued_for_transition` (`camera_mode = "menu_queued"`) and auto-released at the valid post-transition checkpoint when the sequence ends.
- **Lock restoration safety:** `_complete_active_transition()` and `retry_checkpoint()` restore `input_locked = False, camera_mode = "gameplay", audio_state = "normal"` **only** when `not p.caught and not p.respawning`, keeping still-caught players in catch lock until their catch ticket resolves.

## 7. Act 2 Routes, Fear Supermarket Cart & Finale Phases

- **Act 2 alternate routes (`A2-ROUTES`):** Completing `route_a2_gate`, `route_a2_boards`, or `route_a2_trampoline` records monotonically in `routes.completed_routes`. Completed routes never re-lock, and `A2-EXIT` commits once (`routes.a2_exit_committed`). Closing/opening `valve_a2_pool` updates `pool_a2_water` and clears `in_water`/`water_wobble` for affected players when drained.
- **Fear Supermarket (`F-MARKET`):** Canonical cart holds up to `SUPERMARKET_CART_MAX_SLOTS = 8` items. Required checkout set (`SUPERMARKET_REQUIRED_ITEMS`, 5 items): `cart_apple`, `cart_bread`, `cart_cereal`, `cart_milk`, `cart_soup`. Decoys: `cart_shoe`, `cart_paint`, `cart_tv`. Wrong vs. right checkout outcomes match for every player, capture/reset returns cart contents cleanly to aisles and increments `reset_count`, passing grants `crouch_concealment`, and queued late-joiners are rejected (`player_queued_for_transition`) from resetting the team's cart.
- **Finale-1 (`FINALE-1`):** Three canonical device IDs (`device_finale_umbrella_launcher`, `device_finale_switch_left`, `device_finale_switch_right`) drive `FINALE_1_REQUIRED_HITS = 3` (deduplicating repeat hits per device) to unlock `entrance_finale_upper_house`.
- **Finale-2 (`FINALE-2`):** Four sequential defense phases (`FINALE_2_REQUIRED_DEFENSE_PHASES = 4`) followed by a commit-once closing door/credits transition.

## 8. Per-Player Scoped Effects & Abilities

- **Water & wobble:** `in_water`, `water_wobble`, `water_zone`, and `audio_state = "underwater"` are stored strictly per `PlayerState` and are never broadcast to other players. Water state auto-clears on explicit `exit`, Neighbor catch, Force Death, respawn, act transition, disconnect/lease expiry, and pool drain.
- **Abilities:** `crouch_concealment` (`F-MARKET`), `shove` (`F-SCHOOL`), and `double_jump` (`F-DARK`) persist across act transitions and reconnects per player and in `team_abilities`.

## 9. Force Death & Personal Recovery Integration

See [RECOVERY.md](RECOVERY.md) for the full contract and build `4340169` candidate hooks. Summary of `SyncEngine` + `PersonalRecovery` integration:

- Requester-only catch dispatch keyed by authenticated `(player_id, member_gen)` and monotonic `request_id`.
- Idempotent replay returns `DUPLICATE`; retries on timeout/5xx/429 in `ClientController` retain `_pending_force_death_id` and synchronize from `snapshot.recovery.players[self_id].latest_request`.
- Starting a catch drops carried objective items safely (`_release_player_items`), clears water state, locks input/camera/audio to catch mode, and preserves all shared puzzles and other players.
- Simultaneous Story Neighbor + Second Neighbor catches yield exactly **one** `CatchTicket` and one respawn (`observe_dual_neighbor_catch`).
- Missing or stuck Neighbor AI switches the ticket source to `force_death_synthetic` instead of blocking recovery.
- Unsafe transitions queue at most one deferred request per player; `unlock_transition()` updates `last_outcome = "started"` and emits tickets for still-connected players only.

## 10. Neighbor AI & Second Neighbor Suspension

- Only the host can mutate `/modifiers` or `/neighbor`.
- Speed presets: `slower = 0.75`, `default = 1.0`, `faster = 1.35`. All numeric multipliers (`speed_multiplier`, `detection_range`, `reaction_time`, `chase_persistence`) are strictly bounded to `[0.5, 2.0]` and reject bools, `NaN`, `Inf`, and overflowing integers.
- When `second_neighbor_enabled` is `True`, `_reconcile_neighbor_suspension()` automatically sets `story_neighbor_only = True` and `second_neighbor_suspended = True` during scripted cutscenes, puzzles, and minigames, and restores the Second Neighbor during supported free-roam boundaries (`A1-DOOR`, `A2-ROUTES`, `A3-HOUSE`).
- Fear School lockers (`enter_locker` / `exit_locker`) provide catch immunity while occupied during bell phases.

## 11. Diagnostic Trace Schema & Mismatch Root-Cause Taxonomy

### Trace Event Schema (`SyncEngine.get_diagnostics` & `diagnostics_export.py`)

`SyncEngine` ring-buffers up to `DEFAULT_TRACE_BUFFER_SIZE = 512` events with keys:

`seq`, `ts`, `session_id`, `lobby_id`, `act`, `boundary_id`, `transition_id`, `epoch`, `event_id`, `state_rev`, `kind`, `actor_id`, `player_id`, `outcome`, `code`, `details`.

`diagnostics_export.py` (schema `1.0`) ingests server, client, and Lua `[KaffeinsRetailProbe][JSONL]` traces, strips sensitive keys and secret/path/IP/SteamID/GUID/email/UE4CC patterns (including prefixed keys like `wrong_password=` and case-insensitive `OPENSSL_IA32CAP=`), aliases arbitrary identities, drops non-finite floats (`allow_nan=False`), and classifies **9 divergence categories**:

`item_visibility_mismatch`, `state_hash_or_rev_mismatch`, `cutscene_barrier_issue`, `water_effect_leak`, `supermarket_cart_mismatch`, `force_death_failure`, `late_join_or_reconnect_issue`, `connection_or_firewall_issue`, `second_neighbor_issue`.

### Client-Server Mismatch Root-Cause Taxonomy

| Symptom (Player Report) | Read-Only Retail Evidence (Build 4340169, #9) | Hypothesis (Needs 2-Client Trace) | Standalone Prototype Fix | Retail Hook Needed |
| --- | --- | --- | --- | --- |
| **Act 1 Red Key visible to one player, invisible to another** | `BP_Key_Universal_C` lives in streamed sublevel `Content/Maps/Act1/NeighborHouseContent.umap` (no `bReplicates`). HN1MP attaches `BP_FlatSyncComponent_C` (transform/velocity/mode only; no `bHiddenInGame`/`OnRep_` state) and sends one-shot multicast RPCs (`PickUp`, `Drop`, `ReplicateInventory`, `SelectSlot`). | Missed multicast RPC, late sublevel streaming leaving client stuck in `FM_Inventory`/hidden, or `TryAddReplicator` race. | Authoritative `ItemRecord` with `state`, `owner_player_id`, `owner_gen`, `revision`, `visible_in_world`, `checksum`, and auto-resync. | `BP_Key_Universal_C`, `UFlatComponent::SetMode`, `BP_Human::PickUp/GetActorsInSlots`, `BP_Lock_Red::Open`. |
| **First basement cutscene cut off** | HN1MP adds `CurrentCutscene`/`PlayCutscene`/`VoteSkipCutscene` and `BP_ActionConfirmatorComponent`, while `BP_Act1_Basement` only adds `GetPlayers`/`Array_Length`/`SelectFloat` (no epoch/barrier). | First client callback terminates sequence prematurely; duplicate/stale ACK skips playback. | Host-owned `transition_id` + `epoch` barrier coordinator, commit-once, timeout fallback, lock restoration. | `AHuman::PlayCutScene`, `BP_Act1_Basement` cutscene events, `TeleportScene`/`LoadLevel`. |
| **Act 2 late join blocks progression** | `BP_Act2` adds `bReplicates`/`EventRefreshGameDataMP`; `BP_Act2BasementBoxExit` and `BP_Act2HospitalBoxExit` only check `IsServer`; state split across `BP_Act2`, `BP_WaterCube`, sync components, and `SaveSystem`. | Late joiner misses prior actor/objective state or spawns behind an already-closed gate. | Complete `SyncSnapshot` on join/reconnect, monotonic `A2-ROUTES`, `queue_until_complete` safe checkpoint queueing. | `BP_Act2::FinishBasement`, `BP_Act2BasementBoxExit`/`HospitalBoxExit`, `EventRefreshGameDataMP`. |
| **Fear Supermarket cart contents differ** | `BP_Goods_1..5` are unoverridden vanilla `FlatActor`s; `BP_CartSpline` replicates spline `Pos` only; `BP_HumanCashBox` checks `IsOverlappingActor` for `PurchasesInCart`. | Physics drift inside cart causes divergent overlap sets between clients and checkout. | Canonical cart slot array (max 8), server-validated 5-item checkout, consistent capture/reset. | `BP_CartSpline_C`, `BP_HumanCashBox_C`, `BP_Goods_1..5_C`. |
| **Global water wobble on all clients** | `BP_Water.uasset` and `BP_WaterCube.uasset` are unoverridden; vanilla `BP_WaterCube` binds `Box` overlap -> `FindHuman`/`SetUnderWater`/sound-mix without checking `OtherActor == LocalPawn`. | Remote replicated `BP_Human_C` overlapping water triggers local player's post-process/audio. | Strictly per-player `in_water`/`water_wobble`/`audio_state`, cleared on exit/catch/Force Death/drain/transition. | `BP_WaterCube` `SetUnderWater`/`BeginOverlap`/`EndOverlap`, `BP_Human::SetUnderWater`/`IsUnderWater`. |
| **Stuck player / Force Death** | Candidates: `BP_Human::OnNeighborCatchPlayer`, `BP_Sosed::Catch`, `AHuman::Die` (HN1MP `dxgi.dll` hook). Callable safety unverified. | No safe personal-catch entry point yet; risk of triggering global reset. | `PersonalRecovery` requester-only catch tickets, `force_death_synthetic`, dual-Neighbor dedup, transition deferral. | Verified personal-catch entry point confirmed in clean retail trace before binding. |

### Extended Cross-Player Mismatch Classes (`trace_diff.py`)

In addition to the 6 core symptoms above, [trace_diff.py](trace_diff.py) tracks these additional player-to-player divergence classes across snapshots, diagnostics JSON, and raw UE4SS `[KaffeinsRetailProbe][JSONL]` logs:

| Category | Severity | What it catches |
| --- | --- | --- |
| `item_visibility_split_brain` | `critical` | Any item (incl. Act 1 Red Key) where `visible_in_world`, `visible`, `state`, `owner_player_id`, `owner_gen`, `render_mode`, `placed_target`, `revision`, or `checksum` differs between host and guest, or exists on one client only. |
| `cutscene_barrier_desync` | `critical` | Divergent `epoch` or `cutscene` barrier state across players. |
| `checkpoint_or_act_drift` | `critical` | Divergent `act`, `checkpoint`, `current_boundary`, `routes`, or player roster. |
| `catch_or_recovery_desync` | `high` | Divergent `caught`, `respawning`, `input_locked`, or `camera_mode` (e.g., player stuck locked after a transition). |
| `world_object_state_mismatch` | `high` | Desynced doors, locks, boards, switches/tumblers, valves (pool drain), or deployed ladders. |
| `cart_state_mismatch` | `high` | Divergent Fear Supermarket cart items, count, checkout, or reset state. |
| `locker_occupancy_desync` | `high` | Fear School player marked inside a locker on one client and exposed on another. |
| `subsystem_hash_mismatch` | `high` | Composite `state_hash` or per-subsystem (`items`, `world`, `cart`, `cutscene`, `players`) hash mismatch. |
| `water_effect_leak` | `medium` | `water_wobble`/`audio_state=underwater` active while `in_water=False`, or mismatched water state across peers. |
| `ability_state_mismatch` | `medium` | `crouch_concealment`, `shove`, or `double_jump` granted on one client and missing on another. |
| `neighbor_modifier_mismatch` | `medium` | Divergent host `modifiers` or `neighbors` (`story_neighbor_only`, `second_neighbor_suspended`). |
| `event_stream_divergence` | `high` | First diverging event when aligned by `(session_id, state_rev, transition_id, event_id)`. |

Usage:

```powershell
python trace_diff.py --host host.json --guest guest1.json --guest guest2.json --text
python trace_diff.py --host host_ue4ss.log --guest guest_ue4ss.log --json
```

Returns exit code `0` when aligned and `1` when mismatches are detected; scrubs passwords, tokens, SteamIDs, and IPv4 addresses automatically.
