"""Single-tick, trusted-host scheduling trigger for RW-5 apply_decay Tasks.

The scheduler selects one database-attested UTC slot and creates at most one
idempotent apply_decay Task per eligible Team. It never executes Tasks.
"""

from __future__ import annotations

import math
import re
import time
from collections import Counter
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from time import perf_counter
from typing import Any, Literal
from uuid import UUID

from sqlalchemy import func, select, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session, sessionmaker

from core.control_room import create_apply_decay_task_with_retry
from core.decay_identity import ScheduleSlotDecayTaskRequest
from core.models import DecayEpoch, Team, TeamPolicy
from core.operator_application import TrustedOperatorPrincipal
from core.policy import InvalidPolicyError, decay_policy
from core.snapshot_store import SnapshotStore

ScheduleOutcome = Literal[
    "created",
    "replayed",
    "rejected",
    "retry_exhausted",
    "error",
    "skipped_team_inactive",
    "skipped_team_paused",
    "skipped_no_decay_policy",
    "skipped_no_active_epoch",
    "skipped_missing_principal",
    "would_create",
]
ReportStatus = Literal["disabled", "dry_run", "completed"]
PrincipalLookup = (
    Mapping[UUID, TrustedOperatorPrincipal | None]
    | Callable[[UUID], TrustedOperatorPrincipal | None]
)

_OUTCOMES: tuple[ScheduleOutcome, ...] = (
    "created",
    "replayed",
    "rejected",
    "retry_exhausted",
    "error",
    "skipped_team_inactive",
    "skipped_team_paused",
    "skipped_no_decay_policy",
    "skipped_no_active_epoch",
    "skipped_missing_principal",
    "would_create",
)
_RETRYABLE_SQLSTATES = frozenset({"40001", "40P01"})
_REDACT_PATTERNS = (
    re.compile(r"(?i)bearer\s+\S+"),
    re.compile(r"(?i)(password|token|secret|api[_-]?key)\s*[:=]\s*\S+"),
    re.compile(r"://[^/@\s]+@"),
)


class DecaySchedulerError(RuntimeError):
    """Raised when a schedule tick cannot safely establish its global inputs."""


class DecayScheduleConfigError(ValueError):
    """Raised when scheduler configuration is outside the frozen bounds."""


@dataclass(frozen=True)
class DecayScheduleConfig:
    cadence_seconds: int = 3600
    max_teams: int = 100
    creator_max_attempts: int = 3
    max_team_retries: int = 2
    backoff_base_seconds: float = 0.25
    backoff_cap_seconds: float = 2.0
    enabled: bool = True
    dry_run: bool = False
    team_ids: tuple[UUID, ...] | None = None
    paused_team_ids: frozenset[UUID] = frozenset()
    last_slot_start_utc: datetime | None = None

    def __post_init__(self) -> None:
        int_bounds = (
            ("cadence_seconds", self.cadence_seconds, 60, 86_400),
            ("max_teams", self.max_teams, 1, 500),
            ("creator_max_attempts", self.creator_max_attempts, 1, 3),
            ("max_team_retries", self.max_team_retries, 0, 3),
        )
        for name, int_value, minimum, maximum in int_bounds:
            if (
                type(int_value) is not int
                or not minimum <= int_value <= maximum
            ):
                raise DecayScheduleConfigError(f"invalid_{name}")

        for name, bool_value in (
            ("enabled", self.enabled),
            ("dry_run", self.dry_run),
        ):
            if type(bool_value) is not bool:
                raise DecayScheduleConfigError(f"invalid_{name}")

        backoffs: list[float] = []
        for name, backoff_value in (
            ("backoff_base_seconds", self.backoff_base_seconds),
            ("backoff_cap_seconds", self.backoff_cap_seconds),
        ):
            if isinstance(backoff_value, bool) or not isinstance(
                backoff_value, (int, float)
            ):
                raise DecayScheduleConfigError(f"invalid_{name}")
            parsed = float(backoff_value)
            if not math.isfinite(parsed) or parsed < 0:
                raise DecayScheduleConfigError(f"invalid_{name}")
            backoffs.append(parsed)
            object.__setattr__(self, name, parsed)
        if backoffs[0] > backoffs[1]:
            raise DecayScheduleConfigError("backoff_base_exceeds_cap")

        if self.team_ids is not None:
            if not isinstance(self.team_ids, tuple) or any(
                not isinstance(team_id, UUID) for team_id in self.team_ids
            ):
                raise DecayScheduleConfigError("invalid_team_ids")
            object.__setattr__(
                self, "team_ids", tuple(sorted(set(self.team_ids)))
            )
        if not isinstance(self.paused_team_ids, frozenset) or any(
            not isinstance(team_id, UUID) for team_id in self.paused_team_ids
        ):
            raise DecayScheduleConfigError("invalid_paused_team_ids")
        if self.last_slot_start_utc is not None:
            slot_value = self.last_slot_start_utc
            if (
                not isinstance(slot_value, datetime)
                or slot_value.tzinfo is None
                or slot_value.utcoffset() != timedelta(0)
            ):
                raise DecayScheduleConfigError(
                    "last_slot_start_utc_must_be_utc_aware"
                )
            object.__setattr__(
                self, "last_slot_start_utc", slot_value.astimezone(timezone.utc)
            )


@dataclass(frozen=True)
class DecayScheduleTeamResult:
    team_id: UUID
    outcome: ScheduleOutcome
    task_id: UUID | None = None
    rejection_reason: str | None = None
    rejection_event_id: UUID | None = None
    error_type: str | None = None
    error_reason: str | None = None
    attempts: int = 0
    duration_ms: float = 0.0

    def to_json_dict(self) -> dict[str, Any]:
        return {
            "team_id": str(self.team_id),
            "outcome": self.outcome,
            "task_id": str(self.task_id) if self.task_id else None,
            "rejection_reason": self.rejection_reason,
            "rejection_event_id": (
                str(self.rejection_event_id)
                if self.rejection_event_id
                else None
            ),
            "error_type": self.error_type,
            "error_reason": self.error_reason,
            "attempts": self.attempts,
            "duration_ms": self.duration_ms,
        }


@dataclass(frozen=True)
class DecayScheduleTickReport:
    status: ReportStatus
    schedule_slot: str | None
    cadence_seconds: int
    slot_start_utc: datetime | None
    db_clock_utc: datetime | None
    missed_slots_since_last: int | None
    enabled: bool
    dry_run: bool
    counts: Mapping[str, int]
    total_candidates: int
    team_results: tuple[DecayScheduleTeamResult, ...]
    elapsed_ms: float
    all_ok: bool = field(init=False)

    def __post_init__(self) -> None:
        object.__setattr__(
            self,
            "all_ok",
            self.counts.get("error", 0) == 0
            and self.counts.get("retry_exhausted", 0) == 0,
        )

    def to_json_dict(self) -> dict[str, Any]:
        return {
            "status": self.status,
            "schedule_slot": self.schedule_slot,
            "cadence_seconds": self.cadence_seconds,
            "slot_start_utc": _format_utc(self.slot_start_utc),
            "db_clock_utc": _format_utc(self.db_clock_utc),
            "missed_slots_since_last": self.missed_slots_since_last,
            "enabled": self.enabled,
            "dry_run": self.dry_run,
            "counts": dict(self.counts),
            "total_candidates": self.total_candidates,
            "team_results": [
                item.to_json_dict() for item in self.team_results
            ],
            "elapsed_ms": self.elapsed_ms,
            "all_ok": self.all_ok,
        }


@dataclass(frozen=True)
class _Candidate:
    team_id: UUID
    preflight_outcome: ScheduleOutcome | None


def _format_utc(value: datetime | None) -> str | None:
    if value is None:
        return None
    return value.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def _read_database_clock(
    session_factory: sessionmaker[Session],
) -> datetime:
    with session_factory() as session:
        with session.begin():
            session.execute(
                text("SET TRANSACTION ISOLATION LEVEL READ COMMITTED, READ ONLY")
            )
            value = session.scalar(select(func.clock_timestamp()))
    if not isinstance(value, datetime) or value.tzinfo is None:
        raise DecaySchedulerError("decay_schedule_database_clock_invalid")
    return value.astimezone(timezone.utc)


def _load_candidates(
    session_factory: sessionmaker[Session],
    config: DecayScheduleConfig,
) -> list[_Candidate]:
    if config.team_ids is not None and len(config.team_ids) > config.max_teams:
        raise DecaySchedulerError("decay_schedule_team_limit_exceeded")

    with session_factory() as session:
        with session.begin():
            session.execute(
                text("SET TRANSACTION ISOLATION LEVEL READ COMMITTED, READ ONLY")
            )
            query = select(Team).order_by(Team.id)
            if config.team_ids is None:
                teams = list(
                    session.scalars(query.limit(config.max_teams + 1)).all()
                )
                if len(teams) > config.max_teams:
                    raise DecaySchedulerError(
                        "decay_schedule_team_limit_exceeded"
                    )
            else:
                teams = list(
                    session.scalars(
                        query.where(Team.id.in_(config.team_ids))
                    ).all()
                )

            candidates: list[_Candidate] = []
            for team in teams:
                if team.status != "active":
                    outcome: ScheduleOutcome | None = "skipped_team_inactive"
                elif team.id in config.paused_team_ids:
                    outcome = "skipped_team_paused"
                else:
                    policy = session.scalar(
                        select(TeamPolicy)
                        .where(TeamPolicy.team_id == team.id)
                        .order_by(TeamPolicy.version.desc())
                        .limit(1)
                    )
                    try:
                        if policy is None:
                            raise InvalidPolicyError(
                                "decay_schedule_policy_missing"
                            )
                        decay_policy(policy.rules)
                    except InvalidPolicyError:
                        outcome = "skipped_no_decay_policy"
                    else:
                        active_epoch_id = session.scalar(
                            select(DecayEpoch.id).where(
                                DecayEpoch.team_id == team.id,
                                DecayEpoch.status == "active",
                            )
                        )
                        outcome = (
                            None
                            if active_epoch_id is not None
                            else "skipped_no_active_epoch"
                        )
                candidates.append(_Candidate(team.id, outcome))
    return candidates


def _resolve_principal(
    lookup: PrincipalLookup, team_id: UUID
) -> TrustedOperatorPrincipal | None:
    principal = (
        lookup.get(team_id)
        if isinstance(lookup, Mapping)
        else lookup(team_id)
    )
    if principal is not None and not isinstance(
        principal, TrustedOperatorPrincipal
    ):
        raise TypeError("principal_for_team_returned_invalid_type")
    return principal


def _sqlstate(error: DBAPIError) -> str | None:
    original = error.orig
    for name in ("sqlstate", "pgcode"):
        value = getattr(original, name, None)
        if isinstance(value, str):
            return value
    diagnostic = getattr(original, "diag", None)
    value = getattr(diagnostic, "sqlstate", None)
    return value if isinstance(value, str) else None


def _safe_error_reason(error: Exception) -> str:
    reason = " ".join(str(error).split())
    for pattern in _REDACT_PATTERNS:
        reason = pattern.sub("[redacted]", reason)
    return reason[:160] or "unspecified_error"


def _team_result(
    team_id: UUID,
    outcome: ScheduleOutcome,
    *,
    started_at: float,
    attempts: int = 0,
    task_id: UUID | None = None,
    rejection_reason: str | None = None,
    rejection_event_id: UUID | None = None,
    error: Exception | None = None,
) -> DecayScheduleTeamResult:
    return DecayScheduleTeamResult(
        team_id=team_id,
        outcome=outcome,
        task_id=task_id,
        rejection_reason=rejection_reason,
        rejection_event_id=rejection_event_id,
        error_type=type(error).__name__ if error else None,
        error_reason=_safe_error_reason(error) if error else None,
        attempts=attempts,
        duration_ms=round((perf_counter() - started_at) * 1000, 3),
    )


def _retry_delay(config: DecayScheduleConfig, retry_index: int) -> float:
    return min(
        config.backoff_base_seconds * (2**retry_index),
        config.backoff_cap_seconds,
    )


def _create_for_team(
    session_factory: sessionmaker[Session],
    snapshot_store: SnapshotStore,
    config: DecayScheduleConfig,
    team_id: UUID,
    principal: TrustedOperatorPrincipal,
    schedule_slot: str,
    sleeper: Callable[[float], None],
) -> DecayScheduleTeamResult:
    started_at = perf_counter()
    retries = 0
    attempts = 0
    request = ScheduleSlotDecayTaskRequest(
        team_id=team_id, schedule_slot=schedule_slot
    )

    while True:
        attempts += 1
        try:
            result = create_apply_decay_task_with_retry(
                session_factory,
                principal=principal,
                request=request,
                snapshot_store=snapshot_store,
                max_attempts=config.creator_max_attempts,
            )
        except DBAPIError as error:
            if _sqlstate(error) not in _RETRYABLE_SQLSTATES:
                return _team_result(
                    team_id,
                    "error",
                    started_at=started_at,
                    attempts=attempts,
                    error=error,
                )
            if retries >= config.max_team_retries:
                return _team_result(
                    team_id,
                    "retry_exhausted",
                    started_at=started_at,
                    attempts=attempts,
                    error=error,
                )
            try:
                sleeper(_retry_delay(config, retries))
            except Exception as sleep_error:
                return _team_result(
                    team_id,
                    "error",
                    started_at=started_at,
                    attempts=attempts,
                    error=sleep_error,
                )
            retries += 1
            continue
        except Exception as error:
            return _team_result(
                team_id,
                "error",
                started_at=started_at,
                attempts=attempts,
                error=error,
            )

        outcome = getattr(result, "outcome", None)
        if outcome == "retry_required":
            if retries >= config.max_team_retries:
                return _team_result(
                    team_id, "retry_exhausted", started_at=started_at,
                    attempts=attempts,
                )
            try:
                sleeper(_retry_delay(config, retries))
            except Exception as sleep_error:
                return _team_result(
                    team_id,
                    "error",
                    started_at=started_at,
                    attempts=attempts,
                    error=sleep_error,
                )
            retries += 1
            continue
        if outcome == "rejected":
            return _team_result(
                team_id,
                "rejected",
                started_at=started_at,
                attempts=attempts,
                task_id=getattr(result, "task_id", None),
                rejection_reason=getattr(result, "rejection_reason", None),
                rejection_event_id=getattr(result, "rejection_event_id", None),
            )
        if outcome in {"created", "replayed"}:
            return _team_result(
                team_id,
                outcome,
                started_at=started_at,
                attempts=attempts,
                task_id=getattr(result, "task_id", None),
            )
        protocol_error = DecaySchedulerError(
            "decay_schedule_creator_outcome_invalid"
        )
        return _team_result(
            team_id, "error", started_at=started_at,
            attempts=attempts, error=protocol_error,
        )


def _build_report(
    *,
    status: ReportStatus,
    config: DecayScheduleConfig,
    schedule_slot: str | None,
    slot_start_utc: datetime | None,
    db_clock_utc: datetime | None,
    missed_slots_since_last: int | None,
    team_results: tuple[DecayScheduleTeamResult, ...],
    elapsed_ms: float,
) -> DecayScheduleTickReport:
    counts = Counter(item.outcome for item in team_results)
    outcome_counts: dict[str, int] = {
        name: int(counts.get(name, 0)) for name in _OUTCOMES
    }
    return DecayScheduleTickReport(
        status=status,
        schedule_slot=schedule_slot,
        cadence_seconds=config.cadence_seconds,
        slot_start_utc=slot_start_utc,
        db_clock_utc=db_clock_utc,
        missed_slots_since_last=missed_slots_since_last,
        enabled=config.enabled,
        dry_run=config.dry_run,
        counts=outcome_counts,
        total_candidates=len(team_results),
        team_results=team_results,
        elapsed_ms=round(elapsed_ms, 3),
    )


def run_decay_schedule_tick(
    session_factory: sessionmaker[Session],
    snapshot_store: SnapshotStore,
    config: DecayScheduleConfig,
    principal_for_team: PrincipalLookup,
    *,
    sleeper: Callable[[float], None] = time.sleep,
) -> DecayScheduleTickReport:
    """Run one stateless schedule tick; never execute or dispatch a Task."""
    started_at = perf_counter()
    if not config.enabled:
        return _build_report(
            status="disabled",
            config=config,
            schedule_slot=None,
            slot_start_utc=None,
            db_clock_utc=None,
            missed_slots_since_last=None,
            team_results=(),
            elapsed_ms=(perf_counter() - started_at) * 1000,
        )

    if config.team_ids is not None and len(config.team_ids) > config.max_teams:
        raise DecaySchedulerError("decay_schedule_team_limit_exceeded")

    db_clock_utc = _read_database_clock(session_factory)
    epoch = datetime(1970, 1, 1, tzinfo=timezone.utc)
    elapsed_seconds = int((db_clock_utc - epoch).total_seconds())
    slot_seconds = (elapsed_seconds // config.cadence_seconds) * (
        config.cadence_seconds
    )
    slot_start_utc = epoch + timedelta(seconds=slot_seconds)
    schedule_slot = (
        f"rw5p-v1-cadence-{config.cadence_seconds}s-"
        f"{slot_start_utc.strftime('%Y%m%dT%H%M%SZ')}"
    )
    missed_slots: int | None = None
    last_slot = config.last_slot_start_utc
    if last_slot is not None:
        if last_slot >= slot_start_utc:
            missed_slots = 0
        else:
            missed_slots = max(
                0,
                int(
                    (slot_start_utc - last_slot).total_seconds()
                    // config.cadence_seconds
                )
                - 1,
            )

    candidates = _load_candidates(session_factory, config)
    results: list[DecayScheduleTeamResult] = []
    for candidate in candidates:
        started_team = perf_counter()
        if candidate.preflight_outcome is not None:
            results.append(
                _team_result(
                    candidate.team_id,
                    candidate.preflight_outcome,
                    started_at=started_team,
                )
            )
            continue
        try:
            principal = _resolve_principal(
                principal_for_team, candidate.team_id
            )
        except Exception as error:
            results.append(
                _team_result(
                    candidate.team_id,
                    "error",
                    started_at=started_team,
                    error=error,
                )
            )
            continue
        if principal is None:
            results.append(
                _team_result(
                    candidate.team_id,
                    "skipped_missing_principal",
                    started_at=started_team,
                )
            )
            continue
        if config.dry_run:
            results.append(
                _team_result(
                    candidate.team_id, "would_create",
                    started_at=started_team,
                )
            )
            continue
        results.append(
            _create_for_team(
                session_factory,
                snapshot_store,
                config,
                candidate.team_id,
                principal,
                schedule_slot,
                sleeper,
            )
        )

    return _build_report(
        status="dry_run" if config.dry_run else "completed",
        config=config,
        schedule_slot=schedule_slot,
        slot_start_utc=slot_start_utc,
        db_clock_utc=db_clock_utc,
        missed_slots_since_last=missed_slots,
        team_results=tuple(results),
        elapsed_ms=(perf_counter() - started_at) * 1000,
    )
