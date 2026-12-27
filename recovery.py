"""Host-side personal recovery (Force Death) state machine for N-player sessions.

Call from the host authority loop (or under the session lock). The engine adapter
or SyncEngine supplies authenticated membership identity and executes the personal
catch/respawn cleanup (releasing held items safely, clearing water/camera/input
locks for the requester only, and preserving shared world state and other players).
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum, auto
from typing import Any


class RequestStatus(Enum):
    REJECTED = auto()
    DUPLICATE = auto()
    QUEUED = auto()
    ALREADY_CAUGHT = auto()
    STARTED = auto()
    UNAVAILABLE = auto()


@dataclass(frozen=True)
class CatchTicket:
    """Identifies one host-approved personal catch for one player."""

    player_id: str
    serial: int
    source: str = "force_death"  # "force_death" | "force_death_synthetic" | "neighbor_catch"
    neighbor_id: str | None = None
    member_gen: int = 1

    def to_dict(self) -> dict[str, Any]:
        return {
            "player_id": self.player_id,
            "serial": self.serial,
            "source": self.source,
            "neighbor_id": self.neighbor_id,
            "member_gen": self.member_gen,
        }


@dataclass(frozen=True)
class RecoveryReply:
    status: RequestStatus
    catch: CatchTicket | None = None
    reason: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "status": self.status.name.lower(),
            "catch": self.catch.to_dict() if self.catch is not None else None,
            "reason": self.reason,
        }


@dataclass
class _PlayerRecovery:
    member_gen: int = 1
    latest_request: int = 0
    pending: bool = False
    pending_request: int | None = None
    active_catch: CatchTicket | None = None
    last_outcome: str | None = None
    last_reason: str | None = None
    last_completed_serial: int | None = None


class PersonalRecovery:
    """N-player host-authoritative Force Death & personal catch coordinator.

    Guarantees:
    - Requester-only dispatch: one player's Force Death never catches or respawns others.
    - Idempotent monotonic request_number per (player_id, member_gen); retries return DUPLICATE.
    - Transition deferral: queues one catch per requester while unsafe transitions are locked,
      cancels departed players before unlock, and emits at most one catch per remaining player.
    - Dual-Neighbor deduplication: simultaneous catches from Story Neighbor and Second Neighbor
      on the same player yield exactly one CatchTicket and one personal respawn.
    - Missing/stuck Neighbor resilience: Force Death never blocks when Neighbor AI is absent
      or stuck; it dispatches a synthetic host-authoritative catch ticket cleanly.
    - Global-reset-only reporting: when a context has no personal catch path, keeps recovery
      unavailable with an explicit reason rather than corrupting shared team state.
    - Safe failure recovery: `fail_catch` clears the active ticket and records the reason so
      the player can retry cleanly.
    """

    def __init__(self) -> None:
        self._players: dict[str, _PlayerRecovery] = {}
        self._generations: dict[str, int] = {}
        self._transition_locked: bool = False
        self._lock_reason: str | None = None
        self._global_reset_only: bool = False
        self._neighbor_ai_available: bool = True
        self._catch_serial: int = 0

    @property
    def transition_locked(self) -> bool:
        return self._transition_locked

    @property
    def lock_reason(self) -> str | None:
        return self._lock_reason

    @property
    def global_reset_only(self) -> bool:
        return self._global_reset_only

    @property
    def neighbor_ai_available(self) -> bool:
        return self._neighbor_ai_available

    def set_neighbor_ai_available(self, available: bool) -> None:
        """Record whether the Neighbor AI actor is currently responsive.

        A missing or stuck Neighbor AI MUST NOT block Force Death; it only switches
        the ticket source to 'force_death_synthetic' for diagnostics/adapter handling.
        """
        self._neighbor_ai_available = bool(available)

    def add_player(self, player_id: str, *, member_gen: int | None = None) -> int:
        """Register a host-assigned membership ID for the session."""
        if player_id in self._players:
            return self._players[player_id].member_gen
        next_gen = member_gen if member_gen is not None else self._generations.get(player_id, 0) + 1
        self._generations[player_id] = next_gen
        self._players[player_id] = _PlayerRecovery(member_gen=next_gen)
        return next_gen

    def resume_player(self, player_id: str) -> bool:
        """Keep existing sequence & generation when a member reconnects without leaving."""
        return player_id in self._players

    def remove_player(self, player_id: str) -> CatchTicket | None:
        """Cancel queued/active recovery for a player who left or expired."""
        removed = self._players.pop(player_id, None)
        return removed.active_catch if removed is not None else None

    def lock_transition(
        self,
        *,
        reason: str = "world_transition",
        global_reset_only: bool = False,
    ) -> None:
        """Defer personal catches while the world cannot safely respawn players."""
        self._transition_locked = True
        self._lock_reason = reason
        self._global_reset_only = bool(global_reset_only)

    def unlock_transition(self) -> tuple[CatchTicket, ...]:
        """Emit one catch per still-connected player with a queued request."""
        self._transition_locked = False
        self._lock_reason = None
        self._global_reset_only = False
        tickets: list[CatchTicket] = []
        for player_id, player in self._players.items():
            if player.pending and player.active_catch is None:
                source = "force_death" if self._neighbor_ai_available else "force_death_synthetic"
                ticket = self._start_catch(player_id, player, source=source)
                player.last_outcome = "started"
                player.last_reason = (
                    None if self._neighbor_ai_available else "synthetic_catch_neighbor_unavailable"
                )
                tickets.append(ticket)
        return tuple(tickets)

    def request_force_death(self, player_id: str, request_number: int) -> RecoveryReply:
        """Accept only requests for the authenticated membership supplied by the host."""
        player = self._players.get(player_id)
        if player is None or type(request_number) is not int or request_number < 1:
            return RecoveryReply(RequestStatus.REJECTED, reason="invalid_player_or_request_number")
        if request_number <= player.latest_request:
            player.last_outcome = "duplicate"
            return RecoveryReply(
                RequestStatus.DUPLICATE,
                catch=player.active_catch,
                reason="duplicate_request_number",
            )
        player.latest_request = request_number
        if player.active_catch is not None:
            player.last_outcome = "already_caught"
            return RecoveryReply(
                RequestStatus.ALREADY_CAUGHT,
                catch=player.active_catch,
                reason="catch_already_in_progress",
            )
        if self._global_reset_only:
            player.last_outcome = "unavailable"
            player.last_reason = self._lock_reason or "global_reset_only_context"
            return RecoveryReply(
                RequestStatus.UNAVAILABLE,
                reason=player.last_reason,
            )
        if self._transition_locked:
            player.pending = True
            player.pending_request = request_number
            player.last_outcome = "queued"
            player.last_reason = self._lock_reason or "transition_locked"
            return RecoveryReply(
                RequestStatus.QUEUED,
                reason=player.last_reason,
            )
        source = "force_death" if self._neighbor_ai_available else "force_death_synthetic"
        ticket = self._start_catch(player_id, player, source=source)
        player.last_outcome = "started"
        player.last_reason = None if self._neighbor_ai_available else "synthetic_catch_neighbor_unavailable"
        return RecoveryReply(RequestStatus.STARTED, ticket, reason=player.last_reason)

    def observe_neighbor_catch(
        self,
        player_id: str,
        *,
        neighbor_id: str = "story_neighbor",
    ) -> CatchTicket | None:
        """Track an ordinary Neighbor catch; deduplicates simultaneous dual-Neighbor catches."""
        player = self._players.get(player_id)
        if player is None or player.active_catch is not None:
            return None
        ticket = self._start_catch(
            player_id,
            player,
            source="neighbor_catch",
            neighbor_id=neighbor_id,
        )
        player.last_outcome = "neighbor_caught"
        player.last_reason = f"caught_by:{neighbor_id}"
        return ticket

    def observe_dual_neighbor_catch(
        self,
        player_id: str,
        neighbor_ids: tuple[str, ...] = ("story_neighbor", "second_neighbor"),
    ) -> CatchTicket | None:
        """Process simultaneous catches from multiple Neighbors, yielding at most ONE catch."""
        first_ticket: CatchTicket | None = None
        for neighbor_id in neighbor_ids:
            ticket = self.observe_neighbor_catch(player_id, neighbor_id=neighbor_id)
            if ticket is not None and first_ticket is None:
                first_ticket = ticket
        return first_ticket

    def active_catch_for(self, player_id: str) -> CatchTicket | None:
        player = self._players.get(player_id)
        return player.active_catch if player is not None else None

    def finish_catch(self, catch: CatchTicket) -> bool:
        """Release recovery after this specific catch completes and input is restored."""
        player = self._players.get(catch.player_id)
        if player is None or player.active_catch != catch:
            return False
        player.active_catch = None
        player.last_completed_serial = catch.serial
        player.last_outcome = "completed"
        player.last_reason = None
        return True

    def finish_catch_by_serial(self, player_id: str, serial: int) -> CatchTicket | None:
        """Acknowledge completion by (player_id, serial) for HTTP/RPC adapters."""
        player = self._players.get(player_id)
        if player is None or player.active_catch is None or player.active_catch.serial != serial:
            return None
        ticket = player.active_catch
        player.active_catch = None
        player.last_completed_serial = ticket.serial
        player.last_outcome = "completed"
        player.last_reason = None
        return ticket

    def fail_catch(self, catch: CatchTicket, reason: str = "catch_execution_failed") -> bool:
        """End a failed catch ticket and preserve the failure reason so the player can retry."""
        player = self._players.get(catch.player_id)
        if player is None or player.active_catch != catch:
            return False
        player.active_catch = None
        player.last_outcome = "failed"
        player.last_reason = reason
        return True

    def fail_catch_by_serial(
        self, player_id: str, serial: int, reason: str = "catch_execution_failed"
    ) -> CatchTicket | None:
        player = self._players.get(player_id)
        if player is None or player.active_catch is None or player.active_catch.serial != serial:
            return None
        ticket = player.active_catch
        player.active_catch = None
        player.last_outcome = "failed"
        player.last_reason = reason
        return ticket

    def player_state(self, player_id: str) -> dict[str, Any] | None:
        player = self._players.get(player_id)
        if player is None:
            return None
        return {
            "player_id": player_id,
            "member_gen": player.member_gen,
            "latest_request": player.latest_request,
            "pending": player.pending,
            "active_catch": player.active_catch.to_dict() if player.active_catch else None,
            "active_catch_serial": player.active_catch.serial if player.active_catch else None,
            "last_outcome": player.last_outcome,
            "last_reason": player.last_reason,
            "last_completed_serial": player.last_completed_serial,
        }

    def snapshot(self) -> dict[str, Any]:
        return {
            "transition_locked": self._transition_locked,
            "lock_reason": self._lock_reason,
            "global_reset_only": self._global_reset_only,
            "neighbor_ai_available": self._neighbor_ai_available,
            "players": {
                player_id: self.player_state(player_id)
                for player_id in sorted(self._players.keys())
            },
        }

    def _start_catch(
        self,
        player_id: str,
        player: _PlayerRecovery,
        *,
        source: str = "force_death",
        neighbor_id: str | None = None,
    ) -> CatchTicket:
        self._catch_serial += 1
        catch = CatchTicket(
            player_id=player_id,
            serial=self._catch_serial,
            source=source,
            neighbor_id=neighbor_id,
            member_gen=player.member_gen,
        )
        player.pending = False
        player.pending_request = None
        player.active_catch = catch
        return catch
