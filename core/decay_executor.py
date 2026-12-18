"""Deterministic RW-5 decay planning, locked execution, and replay validation."""

from __future__ import annotations

import hashlib
import json
import time
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Literal
from uuid import UUID

from sqlalchemy import or_, select
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session

from core.database_locking import (
    CanonicalLockCoordinator,
    LockAcquisitionError,
)
from core.decay import format_decay_timestamp
from core.decay_identity import (
    DECAY_MAX_TRANSACTION_DURATION_MS,
    DecayManifestEnvelope,
    DecayRequestEventPayload,
    ManualDecayTaskRequest,
    ScheduleSlotDecayTaskRequest,
    parse_request_event_payload,
)
from core.models import (
    ConfidenceChange,
    DecayEpoch,
    DecayEpochBaseline,
    Event,
    EvidenceLink,
    Hypothesis,
    Outcome,
    Task,
    Team,
    TeamPolicy,
)
from core.policy import InvalidPolicyError, decay_policy
from core.snapshot_store import SnapshotIntegrityError, SnapshotStore


class DecayExecutionError(RuntimeError):
    """Base class for deterministic decay execution failures."""


class DecayEpochSupersededError(DecayExecutionError):
    """The Task's pinned epoch is no longer the active Team epoch."""

    def __init__(self) -> None:
        super().__init__("decay_epoch_superseded")


class DecayConfidenceStaleError(DecayExecutionError):
    """A confidence transition was committed after the Task manifest."""

    def __init__(self) -> None:
        super().__init__("decay_confidence_history_stale")


class DecayIntegrityError(DecayExecutionError):
    """Immutable decay history, anchor, or projection does not reconcile."""


class DecayExecutionStaleError(DecayExecutionError):
    """The read-only plan changed before canonical locks were acquired."""


class DecayTaskSupersededError(DecayExecutionError):
    """Clock high-water or rebase generation superseded this Task."""

    def __init__(self) -> None:
        super().__init__("decay_task_superseded")


class DecayExecutionLimitExceededError(DecayExecutionError):
    """The protected decay transaction exceeded its pinned duration cap."""

    def __init__(self) -> None:
        super().__init__("decay_execution_limit_exceeded")


class DecayInjectedFailure(DecayExecutionError):
    """Test-only fault injected at one named finalization boundary."""


@dataclass(frozen=True)
class PlannedDecayChange:
    hypothesis_id: UUID
    from_confidence: str
    to_confidence: str
    anchor_kind: str
    anchor_id: UUID
    window_ordinal: int
    transition_ordinal: int


@dataclass(frozen=True)
class DecayExecutionPlan:
    task_id: UUID
    team_id: UUID
    epoch_id: UUID
    epoch_ordinal: int
    policy_version: int
    algorithm_version: str
    as_of: datetime
    previous_last_clock_at: datetime
    changes: tuple[PlannedDecayChange, ...]
    skipped_hypotheses: tuple[tuple[UUID, str], ...]
    plan_hash: str


@dataclass(frozen=True)
class DecayFinalizationResult:
    event: Event
    team_revision: int
    transitions_applied: int


@dataclass(frozen=True)
class _HistoryRow:
    baseline: DecayEpochBaseline | None
    created_event: Event | None
    anchor_kind: str
    anchor_id: UUID
    anchor_at: datetime
    confidence: str
    last_confidence_change_id: UUID | None
    last_transition_ordinal: int | None
    decay_rows: tuple[ConfidenceChange, ...]
    newer_evidence: bool


_TEST_ELAPSED_MS: ContextVar[float | None] = ContextVar(
    "watch_rw5_decay_test_elapsed_ms", default=None
)
_TEST_FAULT_PHASE: ContextVar[str | None] = ContextVar(
    "watch_rw5_decay_test_fault_phase", default=None
)


@contextmanager
def override_decay_execution_for_test(
    *, elapsed_ms: float | None = None, fault_phase: str | None = None
):
    """Narrow deterministic duration/fault seam for PostgreSQL contract tests."""
    if elapsed_ms is not None and elapsed_ms < 0:
        raise ValueError("decay_test_elapsed_ms_invalid")
    if fault_phase is not None and fault_phase not in {
        "before_business_writes",
        "after_confidence_change_writes",
        "before_summary_event",
        "before_outcome_task_update",
    }:
        raise ValueError("decay_test_fault_phase_invalid")
    elapsed_token = _TEST_ELAPSED_MS.set(elapsed_ms)
    fault_token = _TEST_FAULT_PHASE.set(fault_phase)
    try:
        yield
    finally:
        _TEST_ELAPSED_MS.reset(elapsed_token)
        _TEST_FAULT_PHASE.reset(fault_token)


def maybe_inject_decay_fault(phase: str) -> None:
    """Raise only when a test explicitly selected this transaction boundary."""
    if _TEST_FAULT_PHASE.get() == phase:
        raise DecayInjectedFailure(f"decay_fault_injected:{phase}")


def _elapsed_ms(started: float) -> float:
    override = _TEST_ELAPSED_MS.get()
    if override is not None:
        return override
    return (time.monotonic() - started) * 1000.0


def _require_duration(started: float, maximum_ms: int) -> None:
    if _elapsed_ms(started) > maximum_ms:
        raise DecayExecutionLimitExceededError()


def check_decay_transaction_duration(started: float) -> None:
    """Enforce the pinned transaction cap after TaskRuntime terminal writes too."""
    _require_duration(started, DECAY_MAX_TRANSACTION_DURATION_MS)


def classify_postgres_error(
    error: DBAPIError, *, transaction_isolation: str = "read committed"
) -> Literal[
    "retryable_lock",
    "retryable_serialization",
    "serialization_failure",
    "statement_timeout",
    "non_retryable",
]:
    """Classify PostgreSQL SQLSTATE without treating timeouts as lock retries."""
    original = error.orig
    sqlstate = getattr(original, "sqlstate", None) or getattr(
        original, "pgcode", None
    )
    if sqlstate in {"40P01", "55P03"}:
        return "retryable_lock"
    if sqlstate == "40001":
        return (
            "retryable_serialization"
            if transaction_isolation.lower() == "serializable"
            else "serialization_failure"
        )
    if sqlstate == "57014":
        return "statement_timeout"
    return "non_retryable"


def _canonical_json(value: object) -> bytes:
    return json.dumps(
        value,
        allow_nan=False,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
    ).encode("utf-8")


def _sha256(content: bytes) -> str:
    return "sha256:" + hashlib.sha256(content).hexdigest()


def _aware_utc(value: datetime) -> datetime:
    if value.tzinfo is None or value.utcoffset() is None:
        raise DecayIntegrityError("decay_timestamp_not_timezone_aware")
    return value.astimezone(timezone.utc)


def _parse_timestamp(value: str) -> datetime:
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except (AttributeError, ValueError) as error:
        raise DecayIntegrityError("decay_timestamp_invalid") from error
    return _aware_utc(parsed)


def _timedelta_microseconds(value: timedelta) -> int:
    return (
        value.days * 86_400_000_000
        + value.seconds * 1_000_000
        + value.microseconds
    )


def decay_window_microseconds(seconds: int | float) -> int:
    """Interpret the pinned TeamPolicy window at datetime's microsecond precision."""
    if isinstance(seconds, bool) or not isinstance(seconds, (int, float)):
        raise DecayIntegrityError("decay_window_invalid")
    try:
        window = timedelta(seconds=float(seconds))
    except (OverflowError, ValueError) as error:
        raise DecayIntegrityError("decay_window_invalid") from error
    window_us = _timedelta_microseconds(window)
    if window_us <= 0:
        raise DecayIntegrityError("decay_window_invalid")
    return window_us


def elapsed_window_count(
    anchor_at: datetime, as_of: datetime, window_us: int
) -> int:
    """Return floor((as_of-anchor)/window) using integer UTC microseconds only."""
    if isinstance(window_us, bool) or not isinstance(window_us, int) or window_us <= 0:
        raise ValueError("window_us_must_be_positive_integer")
    anchor_utc = _aware_utc(anchor_at)
    as_of_utc = _aware_utc(as_of)
    delta = as_of_utc - anchor_utc
    delta_us = _timedelta_microseconds(delta)
    if delta_us < 0:
        return 0
    return delta_us // window_us


def _load_manifest(
    session: Session, task: Task, team: Team, snapshot_store: SnapshotStore
) -> tuple[DecayManifestEnvelope, DecayRequestEventPayload]:
    from core.control_room import (
        DecayTaskConflictError,
        DecayTaskCorruptError,
        _validate_decay_task_replay,
    )

    events = list(
        session.scalars(
            select(Event).where(
                Event.task_id == task.id,
                Event.type == "apply_decay_requested",
            )
        )
    )
    if len(events) != 1 or not isinstance(events[0].payload, dict):
        raise DecayIntegrityError("decay_request_event_corrupt")
    try:
        payload = parse_request_event_payload(events[0].payload)
        if payload.task_id != task.id or payload.team_id != task.team_id:
            raise DecayIntegrityError("decay_request_event_identity_mismatch")
        request: ScheduleSlotDecayTaskRequest | ManualDecayTaskRequest
        if payload.identity_kind == "schedule_slot":
            request = ScheduleSlotDecayTaskRequest(
                team_id=payload.team_id,
                schedule_slot=payload.identity_key,
                algorithm_version=payload.algorithm_version,
                limit_profile_version=payload.limit_profile_version,
            )
        else:
            request = ManualDecayTaskRequest(
                team_id=payload.team_id,
                idempotency_token=payload.identity_key,
                algorithm_version=payload.algorithm_version,
                limit_profile_version=payload.limit_profile_version,
            )
        replay = _validate_decay_task_replay(
            session,
            task=task,
            team=team,
            request=request,
            snapshot_store=snapshot_store,
        )
        if replay.envelope is None:
            raise DecayIntegrityError("decay_manifest_missing")
        return replay.envelope, payload
    except DecayIntegrityError:
        raise
    except (DecayTaskCorruptError, DecayTaskConflictError) as error:
        raise DecayIntegrityError("decay_manifest_corrupt") from error
    except (SnapshotIntegrityError, ValueError, TypeError, KeyError) as error:
        raise DecayIntegrityError("decay_manifest_corrupt") from error


def _require_started_attempt(session: Session, task: Task, attempt: int) -> None:
    if (
        task.task_type != "apply_decay"
        or task.status != "running"
        or type(task.attempt_count) is not int
        or task.attempt_count != attempt
        or attempt < 1
    ):
        raise DecayIntegrityError("decay_task_fence_invalid")
    starts = list(
        session.scalars(
            select(Event).where(
                Event.task_id == task.id,
                Event.type == "task_started",
                Event.payload["attempt_count"].as_integer() == attempt,
            )
        )
    )
    if len(starts) != 1:
        raise DecayIntegrityError("decay_task_started_event_invalid")
    payload = starts[0].payload
    if (
        not isinstance(payload, dict)
        or payload.get("from_status") != "pending"
        or payload.get("to_status") != "running"
        or payload.get("attempt_count") != attempt
    ):
        raise DecayIntegrityError("decay_task_started_event_invalid")


def _validate_policy(
    session: Session, task: Task, envelope: DecayManifestEnvelope
) -> None:
    policy = session.scalar(
        select(TeamPolicy).where(
            TeamPolicy.team_id == task.team_id,
            TeamPolicy.version == task.policy_version,
        )
    )
    if (
        policy is None
        or policy.version != envelope.policy_version
        or policy.version <= 0
    ):
        raise DecayIntegrityError("decay_pinned_policy_missing")
    try:
        parsed = decay_policy(policy.rules)
    except InvalidPolicyError as error:
        raise DecayIntegrityError("decay_pinned_policy_invalid") from error
    if (
        parsed.decay_action != envelope.decay_action
        or _timedelta_microseconds(parsed.decay_window)
        != decay_window_microseconds(envelope.decay_window_seconds)
    ):
        raise DecayIntegrityError("decay_pinned_policy_mismatch")


def _eligible_evidence(
    session: Session,
    *,
    team_id: UUID,
    epoch_id: UUID,
    hypothesis_ids: list[UUID],
    revision_watermark: int,
) -> tuple[dict[UUID, EvidenceLink], set[UUID]]:
    if not hypothesis_ids:
        return {}, set()
    eligible = list(
        session.scalars(
            select(EvidenceLink)
            .where(
                EvidenceLink.team_id == team_id,
                EvidenceLink.epoch_id == epoch_id,
                EvidenceLink.subject_kind == "hypothesis",
                EvidenceLink.hypothesis_id.in_(hypothesis_ids),
                EvidenceLink.stance.in_(("supports", "challenges")),
                EvidenceLink.team_revision <= revision_watermark,
            )
            .order_by(
                EvidenceLink.hypothesis_id,
                EvidenceLink.team_revision.desc(),
                EvidenceLink.accepted_at.desc().nullslast(),
                EvidenceLink.id.desc(),
            )
        )
    )
    latest: dict[UUID, EvidenceLink] = {}
    for link in eligible:
        if link.hypothesis_id is not None:
            latest.setdefault(link.hypothesis_id, link)

    newer_ids: set[UUID] = {
        identifier
        for identifier in session.scalars(
            select(EvidenceLink.hypothesis_id)
            .where(
                EvidenceLink.team_id == team_id,
                EvidenceLink.epoch_id == epoch_id,
                EvidenceLink.subject_kind == "hypothesis",
                EvidenceLink.hypothesis_id.in_(hypothesis_ids),
                EvidenceLink.stance.in_(("supports", "challenges")),
                EvidenceLink.team_revision > revision_watermark,
            )
            .distinct()
        )
        if identifier is not None
    }
    return latest, newer_ids


def _build_histories(
    session: Session,
    *,
    team: Team,
    epoch: DecayEpoch,
    envelope: DecayManifestEnvelope,
    hypotheses: dict[UUID, Hypothesis],
) -> dict[UUID, _HistoryRow]:
    entries = envelope.entries
    hypothesis_ids = [entry.hypothesis_id for entry in entries]
    if not hypothesis_ids:
        return {}

    baselines = list(
        session.scalars(
            select(DecayEpochBaseline).where(
                DecayEpochBaseline.team_id == team.id,
                DecayEpochBaseline.epoch_id == epoch.id,
                DecayEpochBaseline.hypothesis_id.in_(hypothesis_ids),
            )
        )
    )
    baseline_by_id = {row.hypothesis_id: row for row in baselines}

    created_events = list(
        session.scalars(
            select(Event).where(
                Event.type == "hypothesis_created",
                Event.payload["team_id"].astext == str(team.id),
                Event.payload["epoch_id"].astext == str(epoch.id),
                Event.payload["hypothesis_id"].astext.in_(
                    [str(item) for item in hypothesis_ids]
                ),
            )
        )
    )
    events_by_id: dict[UUID, list[Event]] = {}
    for event in created_events:
        try:
            hypothesis_id = UUID(event.payload["hypothesis_id"])
        except (KeyError, TypeError, ValueError) as error:
            raise DecayIntegrityError("decay_creation_event_corrupt") from error
        events_by_id.setdefault(hypothesis_id, []).append(event)

    evidence_by_id, newer_evidence_ids = _eligible_evidence(
        session,
        team_id=team.id,
        epoch_id=epoch.id,
        hypothesis_ids=hypothesis_ids,
        revision_watermark=envelope.team_revision_watermark,
    )
    baseline_change_ids = [
        row.last_included_confidence_change_id
        for row in baselines
        if row.last_included_confidence_change_id is not None
    ]
    history_scope = [ConfidenceChange.epoch_id == epoch.id]
    if baseline_change_ids:
        history_scope.append(ConfidenceChange.id.in_(baseline_change_ids))
    confidence_rows = list(
        session.scalars(
            select(ConfidenceChange)
            .where(
                ConfidenceChange.team_id == team.id,
                ConfidenceChange.hypothesis_id.in_(hypothesis_ids),
                or_(*history_scope),
            )
            .order_by(
                ConfidenceChange.hypothesis_id,
                ConfidenceChange.team_revision,
                ConfidenceChange.transition_ordinal.asc().nullslast(),
            )
        )
    )
    changes_by_id: dict[UUID, list[ConfidenceChange]] = {}
    for change in confidence_rows:
        changes_by_id.setdefault(change.hypothesis_id, []).append(change)

    result: dict[UUID, _HistoryRow] = {}
    for entry in entries:
        hypothesis = hypotheses.get(entry.hypothesis_id)
        if hypothesis is None:
            raise DecayIntegrityError("decay_hypothesis_missing")
        if hypothesis.team_id != team.id or hypothesis.thread_id != entry.thread_id:
            raise DecayIntegrityError("decay_hypothesis_identity_mismatch")
        if hypothesis.status not in {"active", "superseded", "rejected"}:
            raise DecayIntegrityError("decay_hypothesis_status_unknown")
        if hypothesis.status in {"superseded", "rejected"}:
            continue

        baseline = baseline_by_id.get(hypothesis.id)
        creation_candidates = events_by_id.get(hypothesis.id, [])
        if len(creation_candidates) > 1:
            raise DecayIntegrityError("decay_creation_event_ambiguous")
        created_event = creation_candidates[0] if creation_candidates else None
        all_changes = changes_by_id.get(hypothesis.id, [])
        current_epoch_changes = [
            row for row in all_changes
            if row.epoch_id == epoch.id
        ]
        pinned_ordinal = entry.last_transition_ordinal or 0
        if any(
            row.team_revision > envelope.team_revision_watermark
            or (
                row.transition_ordinal is not None
                and row.transition_ordinal > pinned_ordinal
            )
            for row in current_epoch_changes
        ):
            raise DecayConfidenceStaleError()

        if baseline is not None:
            if (
                baseline.team_id != team.id
                or baseline.epoch_id != epoch.id
                or baseline.hypothesis_id != hypothesis.id
                or baseline.anchor_kind != "epoch_baseline"
                or baseline.anchor_id != baseline.id
                or baseline.baseline_team_revision != epoch.baseline_team_revision
                or baseline.baseline_team_revision > envelope.team_revision_watermark
                or baseline.baseline_at.tzinfo is None
                or baseline.baseline_at.utcoffset() is None
                or _aware_utc(baseline.baseline_at) != _aware_utc(epoch.origin_at)
                or baseline.baseline_confidence not in {"low", "moderate", "high"}
            ):
                raise DecayIntegrityError("decay_anchor_corrupt")
            confidence = baseline.baseline_confidence
            previous_ordinal = 0
            if baseline.last_included_confidence_change_id is not None:
                previous = next(
                    (
                        item for item in all_changes
                        if item.id == baseline.last_included_confidence_change_id
                    ),
                    None,
                )
                if (
                    previous is None
                    or previous.team_id != team.id
                    or previous.hypothesis_id != hypothesis.id
                    or previous.to_confidence != baseline.baseline_confidence
                    or previous.team_revision > baseline.baseline_team_revision
                ):
                    raise DecayIntegrityError(
                        "decay_baseline_confidence_origin_corrupt"
                    )
                previous_ordinal = previous.transition_ordinal or 0
        else:
            confidence = "low"
            previous_ordinal = 0
            if created_event is None:
                raise DecayIntegrityError("decay_confidence_origin_missing")
            payload = created_event.payload
            if (
                not isinstance(payload, dict)
                or payload.get("hypothesis_id") != str(hypothesis.id)
                or payload.get("team_id") != str(team.id)
                or payload.get("thread_id") != str(hypothesis.thread_id)
                or payload.get("epoch_id") != str(epoch.id)
                or payload.get("epoch_ordinal") != epoch.epoch_ordinal
                or payload.get("confidence") != "low"
                or isinstance(payload.get("team_revision"), bool)
                or not isinstance(payload.get("team_revision"), int)
                or not 0 < payload["team_revision"] <= envelope.team_revision_watermark
                or not isinstance(payload.get("accepted_at"), str)
            ):
                raise DecayIntegrityError("decay_confidence_origin_corrupt")
            _parse_timestamp(payload["accepted_at"])

        anchor_kind: str
        anchor_id: UUID
        anchor_at: datetime
        evidence = evidence_by_id.get(hypothesis.id)
        if evidence is not None:
            if (
                evidence.team_revision <= 0
                or evidence.epoch_id != epoch.id
                or evidence.accepted_at is None
                or evidence.accepted_at.tzinfo is None
                or evidence.accepted_at.utcoffset() is None
                or evidence.stance not in {"supports", "challenges"}
            ):
                raise DecayIntegrityError("decay_anchor_corrupt")
            anchor_kind = "evidence_link"
            anchor_id = evidence.id
            anchor_at = _aware_utc(evidence.accepted_at)
        elif baseline is not None:
            anchor_kind = "epoch_baseline"
            anchor_id = baseline.id
            anchor_at = _aware_utc(baseline.baseline_at)
        else:
            if created_event is None:
                raise DecayIntegrityError("decay_anchor_corrupt")
            payload = created_event.payload
            if not isinstance(payload, dict):
                raise DecayIntegrityError("decay_anchor_corrupt")
            anchor_kind = "hypothesis_created_event"
            anchor_id = created_event.id
            anchor_at = _parse_timestamp(payload["accepted_at"])

        if (
            anchor_kind != entry.anchor_kind
            or anchor_id != entry.anchor_id
            or format_decay_timestamp(anchor_at) != entry.anchor_at
            or (baseline.id if baseline is not None else None) != entry.baseline_id
            or (
                evidence.id if evidence is not None else None
            ) != entry.last_eligible_evidence_link_id
        ):
            raise DecayIntegrityError("decay_anchor_corrupt")

        replay_changes = [
            row for row in current_epoch_changes
            if row.team_revision <= envelope.team_revision_watermark
            and (
                baseline is None
                or row.team_revision > baseline.baseline_team_revision
            )
        ]
        replay_changes.sort(
            key=lambda row: (
                row.team_revision,
                row.transition_ordinal or 0,
            )
        )
        last_change_id: UUID | None = (
            baseline.last_included_confidence_change_id if baseline is not None
            else None
        )
        for change in replay_changes:
            if (
                change.transition_ordinal is None
                or change.team_revision <= 0
                or change.accepted_at is None
                or change.transition_ordinal != previous_ordinal + 1
                or change.from_confidence != confidence
                or change.to_confidence not in {"low", "moderate", "high"}
            ):
                raise DecayIntegrityError("decay_confidence_chain_corrupt")
            confidence = change.to_confidence
            previous_ordinal = change.transition_ordinal
            last_change_id = change.id

        if (
            confidence != hypothesis.confidence
            or confidence != entry.reconstructed_confidence
        ):
            raise DecayIntegrityError("decay_confidence_projection_mismatch")

        if (
            last_change_id != entry.last_confidence_change_id
            or (previous_ordinal or None) != entry.last_transition_ordinal
        ):
            raise DecayConfidenceStaleError()

        prior_decay = tuple(
            row for row in current_epoch_changes
            if row.cause_kind == "decay"
            and row.epoch_id == epoch.id
            and row.policy_version == envelope.policy_version
            and row.algorithm_version == envelope.algorithm_version
            and row.anchor_kind == anchor_kind
            and row.anchor_id == anchor_id
        )
        prior_decay = tuple(sorted(
            prior_decay,
            key=lambda row: (row.window_ordinal or 0, str(row.id)),
        ))
        ordinals = [row.window_ordinal for row in prior_decay]
        if ordinals != list(range(1, len(ordinals) + 1)):
            raise DecayIntegrityError("decay_window_history_not_contiguous")
        result[hypothesis.id] = _HistoryRow(
            baseline=baseline,
            created_event=created_event,
            anchor_kind=anchor_kind,
            anchor_id=anchor_id,
            anchor_at=anchor_at,
            confidence=confidence,
            last_confidence_change_id=last_change_id,
            last_transition_ordinal=previous_ordinal or None,
            decay_rows=prior_decay,
            newer_evidence=hypothesis.id in newer_evidence_ids,
        )
    return result


def _build_plan(
    session: Session,
    *,
    task: Task,
    team: Team,
    epoch: DecayEpoch,
    envelope: DecayManifestEnvelope,
    hypotheses: dict[UUID, Hypothesis],
) -> DecayExecutionPlan:
    histories = _build_histories(
        session,
        team=team,
        epoch=epoch,
        envelope=envelope,
        hypotheses=hypotheses,
    )
    as_of = _parse_timestamp(envelope.as_of)
    window_us = decay_window_microseconds(envelope.decay_window_seconds)
    changes: list[PlannedDecayChange] = []
    skipped: list[tuple[UUID, str]] = []

    for entry in sorted(envelope.entries, key=lambda item: str(item.hypothesis_id)):
        hypothesis = hypotheses[entry.hypothesis_id]
        if hypothesis.status in {"superseded", "rejected"}:
            skipped.append((hypothesis.id, "hypothesis_not_active"))
            continue
        history = histories[hypothesis.id]
        if history.newer_evidence:
            skipped.append((hypothesis.id, "newer_evidence_after_watermark"))
            continue

        elapsed = elapsed_window_count(history.anchor_at, as_of, window_us)
        prior_windows = len(history.decay_rows)
        if prior_windows > elapsed:
            raise DecayIntegrityError("decay_window_history_ahead_of_clock")
        if (
            history.decay_rows
            and history.decay_rows[-1].to_confidence != history.confidence
        ):
            raise DecayIntegrityError("decay_window_confidence_chain_corrupt")

        band = history.confidence
        transition_ordinal = history.last_transition_ordinal or 0
        for window_ordinal in range(prior_windows + 1, elapsed + 1):
            if band == "low":
                break
            next_band = "moderate" if band == "high" else "low"
            transition_ordinal += 1
            changes.append(
                PlannedDecayChange(
                    hypothesis_id=hypothesis.id,
                    from_confidence=band,
                    to_confidence=next_band,
                    anchor_kind=history.anchor_kind,
                    anchor_id=history.anchor_id,
                    window_ordinal=window_ordinal,
                    transition_ordinal=transition_ordinal,
                )
            )
            band = next_band

    skipped.sort(key=lambda item: (str(item[0]), item[1]))
    changes.sort(
        key=lambda item: (
            str(item.hypothesis_id),
            item.window_ordinal,
            item.transition_ordinal,
        )
    )
    payload = {
        "task_id": str(task.id),
        "team_id": str(team.id),
        "epoch_id": str(epoch.id),
        "epoch_ordinal": epoch.epoch_ordinal,
        "policy_version": envelope.policy_version,
        "algorithm_version": envelope.algorithm_version,
        "as_of": format_decay_timestamp(as_of),
        "previous_last_clock_at": format_decay_timestamp(epoch.last_clock_at),
        "clock_rebase_generation": epoch.clock_rebase_generation,
        "changes": [
            {
                "hypothesis_id": str(item.hypothesis_id),
                "from_confidence": item.from_confidence,
                "to_confidence": item.to_confidence,
                "anchor_kind": item.anchor_kind,
                "anchor_id": str(item.anchor_id),
                "window_ordinal": item.window_ordinal,
                "transition_ordinal": item.transition_ordinal,
            }
            for item in changes
        ],
        "skipped_hypotheses": [
            {"hypothesis_id": str(identifier), "reason": reason}
            for identifier, reason in skipped
        ],
    }
    return DecayExecutionPlan(
        task_id=task.id,
        team_id=team.id,
        epoch_id=epoch.id,
        epoch_ordinal=epoch.epoch_ordinal,
        policy_version=envelope.policy_version,
        algorithm_version=envelope.algorithm_version,
        as_of=as_of,
        previous_last_clock_at=_aware_utc(epoch.last_clock_at),
        changes=tuple(changes),
        skipped_hypotheses=tuple(skipped),
        plan_hash=_sha256(_canonical_json(payload)),
    )


def _active_epoch(session: Session, team_id: UUID) -> DecayEpoch | None:
    return session.scalar(
        select(DecayEpoch).where(
            DecayEpoch.team_id == team_id,
            DecayEpoch.status == "active",
        )
    )


def _task_hypotheses(
    session: Session, envelope: DecayManifestEnvelope
) -> dict[UUID, Hypothesis]:
    identifiers = [entry.hypothesis_id for entry in envelope.entries]
    if not identifiers:
        return {}
    rows = list(
        session.scalars(
            select(Hypothesis)
            .where(
                Hypothesis.team_id == envelope.team_id,
                Hypothesis.id.in_(identifiers),
            )
            .order_by(Hypothesis.id)
        )
    )
    return {row.id: row for row in rows}


def plan_decay_execution(
    session: Session,
    task: Task,
    snapshot_store: SnapshotStore,
) -> tuple[str, None] | tuple[None, Any]:
    """Build a read-only deterministic plan or identify a terminal clock fence."""
    from core.control_room import _validate_decay_task_envelope

    _validate_decay_task_envelope(
        task,
        task_id=task.id,
        team_id=task.team_id,
    )
    _require_started_attempt(session, task, task.attempt_count)
    team = session.get(Team, task.team_id)
    if team is None or team.status != "active":
        raise DecayIntegrityError("decay_team_not_active")
    envelope, request_payload = _load_manifest(session, task, team, snapshot_store)
    _validate_policy(session, task, envelope)
    epoch = _active_epoch(session, team.id)
    if (
        epoch is None
        or epoch.id != envelope.epoch_id
        or epoch.policy_version != envelope.policy_version
        or epoch.algorithm_version != envelope.algorithm_version
    ):
        raise DecayEpochSupersededError()
    as_of = _parse_timestamp(envelope.as_of)
    if (
        envelope.clock_rebase_generation != epoch.clock_rebase_generation
        or as_of < _aware_utc(epoch.last_clock_at)
    ):
        return "decay_task_superseded", None
    hypotheses = _task_hypotheses(session, envelope)
    plan = _build_plan(
        session,
        task=task,
        team=team,
        epoch=epoch,
        envelope=envelope,
        hypotheses=hypotheses,
    )
    from core.task_runtime import DecayExecutionObservation

    return None, DecayExecutionObservation(
        manifest_snapshot_ref=request_payload.manifest_snapshot_ref,
        manifest_content_hash=request_payload.manifest_content_hash,
        envelope_integrity_hash=request_payload.envelope_integrity_hash,
        plan_hash=plan.plan_hash,
        as_of=envelope.as_of,
        semantic_request_fingerprint=request_payload.semantic_request_fingerprint,
        clock_rebase_generation=envelope.clock_rebase_generation,
    )


def finalize_decay_in_session(
    session: Session,
    *,
    coordinator: CanonicalLockCoordinator,
    task: Task,
    observation: Any,
    snapshot_store: SnapshotStore,
    transaction_started: float,
) -> DecayFinalizationResult:
    """Revalidate under canonical locks and commit all decay writes in this Tx."""
    from core.control_room import _validate_decay_task_envelope

    _validate_decay_task_envelope(task, task_id=task.id, team_id=task.team_id)
    _require_started_attempt(session, task, task.attempt_count)
    team = coordinator.lock_team(task.team_id)
    if team.status != "active":
        raise DecayIntegrityError("decay_team_not_active")
    envelope, request_payload = _load_manifest(session, task, team, snapshot_store)
    _validate_policy(session, task, envelope)
    if (
        observation.manifest_snapshot_ref != request_payload.manifest_snapshot_ref
        or observation.manifest_content_hash != request_payload.manifest_content_hash
        or observation.envelope_integrity_hash
        != request_payload.envelope_integrity_hash
        or observation.semantic_request_fingerprint
        != request_payload.semantic_request_fingerprint
        or observation.clock_rebase_generation != envelope.clock_rebase_generation
        or not observation.plan_hash.startswith("sha256:")
        or len(observation.plan_hash) != 71
        or observation.as_of != envelope.as_of
    ):
        raise DecayIntegrityError("decay_execution_observation_mismatch")

    epoch = _active_epoch(session, team.id)
    if (
        epoch is None
        or epoch.id != envelope.epoch_id
        or epoch.policy_version != envelope.policy_version
        or epoch.algorithm_version != envelope.algorithm_version
    ):
        raise DecayEpochSupersededError()
    as_of = _parse_timestamp(envelope.as_of)
    if (
        envelope.clock_rebase_generation != epoch.clock_rebase_generation
        or as_of < _aware_utc(epoch.last_clock_at)
    ):
        raise DecayTaskSupersededError()

    thread_ids = sorted({entry.thread_id for entry in envelope.entries})
    hypothesis_ids = sorted(
        {entry.hypothesis_id for entry in envelope.entries}
    )
    try:
        locked_threads = coordinator.lock_threads(thread_ids)
        locked_hypotheses = coordinator.lock_hypotheses(hypothesis_ids)
    except LockAcquisitionError as error:
        raise DecayIntegrityError("decay_locked_projection_missing") from error
    if len(locked_threads) != len(thread_ids):
        raise DecayIntegrityError("decay_thread_projection_missing")
    hypotheses = {item.id: item for item in locked_hypotheses}
    if len(hypotheses) != len(hypothesis_ids):
        raise DecayIntegrityError("decay_hypothesis_projection_missing")

    plan = _build_plan(
        session,
        task=task,
        team=team,
        epoch=epoch,
        envelope=envelope,
        hypotheses=hypotheses,
    )
    if plan.plan_hash != observation.plan_hash:
        raise DecayExecutionStaleError("decay_execution_plan_changed")
    _require_duration(transaction_started, envelope.max_transaction_duration_ms)
    maybe_inject_decay_fault("before_business_writes")

    revision = team.world_memory_revision
    applied: list[dict[str, Any]] = []
    if plan.changes:
        revision = coordinator.allocate_world_memory_revision(team.id)
        for item in plan.changes:
            idempotency_key = (
                f"decay:{epoch.id}:{envelope.policy_version}:"
                f"{envelope.algorithm_version}:{item.anchor_kind}:"
                f"{item.anchor_id}:{item.window_ordinal}"
            )
            if len(idempotency_key) > 128:
                raise DecayIntegrityError("decay_idempotency_key_too_long")
            change = ConfidenceChange(
                id=UUID(
                    hashlib.sha256(
                        (
                            f"{task.id}:{item.hypothesis_id}:"
                            f"{item.window_ordinal}"
                        ).encode("utf-8")
                    ).hexdigest()[:32]
                ),
                team_id=team.id,
                hypothesis_id=item.hypothesis_id,
                from_confidence=item.from_confidence,
                to_confidence=item.to_confidence,
                cause_kind="decay",
                evidence_link_id=None,
                created_by_task_id=task.id,
                idempotency_key=idempotency_key,
                team_revision=revision,
                epoch_id=epoch.id,
                accepted_at=as_of,
                transition_ordinal=item.transition_ordinal,
                policy_version=envelope.policy_version,
                algorithm_version=envelope.algorithm_version,
                anchor_kind=item.anchor_kind,
                anchor_id=item.anchor_id,
                window_ordinal=item.window_ordinal,
                created_at=as_of,
            )
            session.add(change)
            session.flush()
            hypotheses[item.hypothesis_id].confidence = item.to_confidence
            session.flush()
            applied.append(
                {
                    "hypothesis_id": str(item.hypothesis_id),
                    "from_confidence": item.from_confidence,
                    "to_confidence": item.to_confidence,
                    "anchor_kind": item.anchor_kind,
                    "anchor_id": str(item.anchor_id),
                    "window_ordinal": item.window_ordinal,
                    "transition_ordinal": item.transition_ordinal,
                    "confidence_change_id": str(change.id),
                }
            )
        maybe_inject_decay_fault("after_confidence_change_writes")

    _require_duration(transaction_started, envelope.max_transaction_duration_ms)
    maybe_inject_decay_fault("before_summary_event")
    previous_clock = format_decay_timestamp(epoch.last_clock_at)
    epoch.last_clock_at = as_of
    summary = Event(
        id=UUID(
            hashlib.sha256(
                f"{task.id}:decay_applied".encode("utf-8")
            ).hexdigest()[:32]
        ),
        task_id=task.id,
        type="decay_applied",
        payload={
            "schema_version": 1,
            "task_id": str(task.id),
            "team_id": str(team.id),
            "attempt_count": task.attempt_count,
            "epoch_id": str(epoch.id),
            "epoch_ordinal": epoch.epoch_ordinal,
            "previous_last_clock_at": previous_clock,
            "new_last_clock_at": format_decay_timestamp(as_of),
            "team_revision": revision,
            "transitions_applied": len(applied),
            "skipped_hypotheses": [
                {"hypothesis_id": str(identifier), "reason": reason}
                for identifier, reason in plan.skipped_hypotheses
            ],
            "applied_changes": applied,
            "execution_plan_hash": plan.plan_hash,
        },
        created_at=as_of,
    )
    session.add(summary)
    session.flush()
    _require_duration(transaction_started, envelope.max_transaction_duration_ms)
    return DecayFinalizationResult(
        event=summary,
        team_revision=revision,
        transitions_applied=len(applied),
    )


def validate_decay_replay(
    session: Session,
    *,
    task: Task,
    outcome: Outcome,
    snapshot_store: SnapshotStore,
) -> None:
    """Validate terminal Task/Outcome/snapshot/events without replaying writes."""
    if (
        outcome.outcome_type != "task_execution"
        or outcome.recorded_by_task_id != task.id
        or outcome.team_id != task.team_id
        or outcome.subject_kind != "task"
        or outcome.subject_id != task.id
        or outcome.observation_snapshot_ref is None
        or outcome.observation_hash is None
        or outcome.observed_at is None
    ):
        raise DecayIntegrityError("recorded_terminal_outcome_corrupt")
    try:
        content = snapshot_store.read(outcome.observation_snapshot_ref)
        if _sha256(content) != outcome.observation_hash:
            raise DecayIntegrityError("recorded_decay_observation_hash_mismatch")
        payload = json.loads(content.decode("utf-8"))
    except (SnapshotIntegrityError, UnicodeDecodeError, json.JSONDecodeError) as error:
        raise DecayIntegrityError("recorded_decay_observation_corrupt") from error
    if not isinstance(payload, dict):
        raise DecayIntegrityError("recorded_decay_observation_corrupt")
    try:
        observed_at = _parse_timestamp(payload["observed_at"])
    except (KeyError, TypeError, ValueError) as error:
        raise DecayIntegrityError("recorded_decay_observation_corrupt") from error
    if observed_at != _aware_utc(outcome.observed_at):
        raise DecayIntegrityError("recorded_decay_observation_time_mismatch")
    category = payload.get("result_category")
    if category == "success_decay_applied":
        expected_status = "done"
        terminal_type = "task_completed"
    elif category == "terminal_stopped":
        expected_status = "stopped"
        terminal_type = "task_stopped"
    elif category == "terminal_failure":
        expected_status = "failed"
        terminal_type = "task_failed"
    else:
        raise DecayIntegrityError("recorded_decay_result_category_invalid")
    if task.status != expected_status:
        raise DecayIntegrityError("recorded_terminal_outcome_corrupt")
    terminal_events = list(
        session.scalars(
            select(Event).where(
                Event.task_id == task.id,
                Event.type == terminal_type,
                Event.payload["attempt_count"].as_integer() == payload.get("attempt"),
            )
        )
    )
    if len(terminal_events) != 1:
        raise DecayIntegrityError("recorded_decay_terminal_event_corrupt")
    event_payload = terminal_events[0].payload
    if (
        not isinstance(event_payload, dict)
        or event_payload.get("outcome_id") != str(outcome.id)
        or event_payload.get("observation_snapshot_ref")
        != outcome.observation_snapshot_ref
        or event_payload.get("observation_hash") != outcome.observation_hash
        or event_payload.get("attempt_count") != payload.get("attempt")
        or event_payload.get("result_category") != category
        or event_payload.get("to_status") != expected_status
        or (
            expected_status == "stopped"
            and event_payload.get("stopped_reason") != payload.get("stopped_reason")
        )
    ):
        raise DecayIntegrityError("recorded_decay_terminal_event_corrupt")
    applied_events = list(
        session.scalars(
            select(Event).where(
                Event.task_id == task.id,
                Event.type == "decay_applied",
            )
        )
    )
    if category == "success_decay_applied":
        execution = payload.get("decay_execution")
        summary = applied_events[0].payload if len(applied_events) == 1 else None
        if (
            not isinstance(execution, dict)
            or not isinstance(summary, dict)
            or summary.get("task_id") != str(task.id)
            or summary.get("team_id") != str(task.team_id)
            or summary.get("attempt_count") != payload.get("attempt")
            or summary.get("epoch_id") is None
            or summary.get("execution_plan_hash") != execution.get("plan_hash")
            or summary.get("new_last_clock_at") != execution.get("as_of")
            or not isinstance(summary.get("skipped_hypotheses"), list)
            or not isinstance(summary.get("applied_changes"), list)
            or isinstance(summary.get("transitions_applied"), bool)
            or not isinstance(summary.get("transitions_applied"), int)
            or summary.get("transitions_applied") != len(summary["applied_changes"])
        ):
            raise DecayIntegrityError("recorded_decay_summary_event_corrupt")
    elif applied_events:
        raise DecayIntegrityError("stopped_decay_task_has_business_event")
