# Force Death integration reference

The pause-menu **Force Death** action ("Simulate being caught by the Neighbor.") requests the game's ordinary personal Neighbor catch for the player who pressed it. In the standalone prototype, [recovery.py](recovery.py) (`PersonalRecovery`) runs inside [sync_engine.py](sync_engine.py) (`SyncEngine.recovery_op`) and emits a `CatchTicket` for the requesting player only. The future retail engine adapter owns presentation, respawn, and completion.

## Host-side N-player recovery contract

1. **Authenticated identity & monotonic requests:** Run one `PersonalRecovery` state machine on the host authority loop (for 2, 3, 4+ players). Derive `player_id` and `member_gen` from the authenticated connection — never trust a client-supplied target player ID. Clients send only a monotonic `request_number` / `request_id` per `(player_id, member_gen)`. Replays return `DUPLICATE` without issuing a second catch. Reconnecting without leaving preserves the sequence (`resume_player()`); leaving and rejoining issues a new `member_gen`.
2. **Requester-only catch & cleanup:** When a `CatchTicket` (`player_id`, `serial`, `source`, `neighbor_id`, `member_gen`) starts, `SyncEngine._apply_catch_side_effects()` drops carried objective items to a safe location or `fallback_spawn`, clears `in_water`/`water_wobble`/`water_zone`, clears Fear School locker state, sets `caught=True, respawning=True, input_locked=True, camera_mode="catch", audio_state="catch"`, and preserves all shared puzzles and other players untouched.
3. **Dual-Neighbor catch deduplication:** Route natural catches through `observe_neighbor_catch()` / `observe_dual_neighbor_catch()`. Simultaneous catches from Story Neighbor and Second Neighbor on the same player yield exactly **one** `CatchTicket` and one personal respawn.
4. **Missing/stuck Neighbor resilience:** Calling `set_neighbor_ai_available(False)` never blocks Force Death; it emits a ticket with `source = "force_death_synthetic"` so a frozen or missing AI actor cannot softlock recovery.
5. **Transition deferral & caught-player lock safety:** Lock recovery (`lock_transition(reason=..., global_reset_only=...)`) during unsafe world transitions. Normal transition locks queue at most one pending request per player; `unlock_transition()` updates `last_outcome = "started"` and emits tickets for still-connected players only. Contexts that only support a global reset set `global_reset_only=True` and return `UNAVAILABLE` with an explicit reason instead of resetting the team. When a cutscene completes or `retry_checkpoint` runs while a player is still `caught`/`respawning`, `SyncEngine` keeps their catch lock/camera active until their ticket resolves.
6. **Acknowledge or fail cleanly:** Acknowledge completion via `finish_catch()` / `finish_catch_by_serial()` (HTTP `POST /api/lobbies/{id}/recovery` `op: "ack"`) when respawn finishes and input returns. On adapter failure, call `fail_catch()` / `fail_catch_by_serial()` (`op: "fail"`) so the active ticket clears, the requester sees the reason, and retries work immediately. In `app.py` (`ClientController`), `_pending_force_death_id` is retained across network drops, HTTP `5xx`, and `429 rate_limited`, and synced from `snapshot.recovery.players[self_id].latest_request`.

The automated tests (`tests/test_recovery.py`, `tests/test_multiplayer_sync.py`, `tests/test_client.py`, `tests/test_campaign_e2e.py`) verify requester-only dispatch, replay idempotency, transition deferral, `unlock_transition()` outcomes, concurrent N-player requests, dual-Neighbor dedup, synthetic tickets, `global_reset_only` unavailability, safe Red Key release on Force Death, caught-lock preservation across transitions, and stale completion rejection. **Retail validation inside Steam build `4340169` remains UNVERIFIED.**

## Candidate hooks on Steam build 4340169

Read-only asset/binary inspection (`#9`) and `probes/retail-loader/KaffeinsRetailProbe/Scripts/probe_hooks.lua` (`ALLOW_LIVE_HOOKS = false`, `verified_runtime = false` on every candidate) identified the following symbols. Name presence does **not** establish a callable signature or player-scoped behavior.

| Asset / Binary | Candidate | Runtime question to confirm in clean Steam trace |
| --- | --- | --- |
| `Content/Player/BP_Human.uasset` | `OnNeighborCatchPlayer` | Delegate, event, or callable entry point? Which player owns catch & cleanup? |
| `Content/Sosed/BP_Sosed.uasset` | `Catch` | Leads to a player-scoped respawn, or can it restart the current sequence globally? |
| Shipping exe / HN1MP `dxgi.dll` | `AHuman::Die` | HN1MP hooks `AHuman::Die()` and adds `DeathReason` + `RPC Server/Client/Multicast Die`/`Refresh` on `BP_Human`. Safe to invoke in vanilla/Kaffeins without HN1MP? |
| Shipping exe | `OnCatchPlayer`, `OnFreeCatchPlayer`, `CatchPlayer__DelegateSignature`, `FreeCatchPlayer__DelegateSignature`, `GetPlayerRespawnDelay` | Notification delegates vs. callable entry points; authority-only vs. replicated? |

First observe an ordinary catch in a clean Steam build `4340169` session. Record which event begins the catch, whether it is authority-only, and which world state persists. Repeat as host and guest once a two-player retail probe exists, and bind the Force Death button **only** after a trace confirms a player-scoped catch entry point.
