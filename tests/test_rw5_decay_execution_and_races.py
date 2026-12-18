"""PostgreSQL proofs for RW-5 deterministic decay execution and TaskRuntime races."""

from __future__ import annotations

import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from uuid import UUID, uuid4

import pytest
from sqlalchemy import delete, func, select, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session, sessionmaker

from core.control_room import create_apply_decay_task
from core.database_locking import CanonicalLockCoordinator
from core.decay import (
    bootstrap_decay_epoch,
    override_decay_clock_for_test,
    rebase_decay_epoch_clock,
    transition_decay_epoch,
)
from core.decay_executor import (
    DecayInjectedFailure,
    classify_postgres_error,
    decay_window_microseconds,
    elapsed_window_count,
    override_decay_execution_for_test,
)
from core.decay_identity import (
    DECAY_ALLOWED_WRITES,
    ManualDecayTaskRequest,
    ScheduleSlotDecayTaskRequest,
    canonical_decay_task_id,
)
from core.models import (
    ConfidenceChange,
    DecayEpoch,
    Event,
    EvidenceLink,
    Hypothesis,
    Outcome,
    Signal,
    SignalDisposition,
    Task,
    Team,
    TeamPolicy,
    Thread,
)
from core.operator_application import (
    OperatorGrant,
    TrustedOperatorPrincipal,
)
from core.snapshot_store import SnapshotStore
from core.task_runtime import TaskNotEligible, TaskNotFinalizable, TaskRuntime

pytestmark = pytest.mark.isolated_db


@dataclass(frozen=True)
class Context:
    team_id: UUID
    policy_id: UUID
    thread_id: UUID
    source_task_id: UUID
    signal_id: UUID
    hypothesis_ids: tuple[UUID, ...]
    anchor_at: datetime


def _principal(team_id: UUID, *actions: str) -> TrustedOperatorPrincipal:
    return TrustedOperatorPrincipal(
        issuer="https://host.example/identity",
        subject="rw5-decay-executor",
        grants=frozenset(
            OperatorGrant(team_id=team_id, action=action) for action in actions
        ),
    )


def _seed(
    session_factory: sessionmaker[Session],
    snapshot_store: SnapshotStore,
    *,
    hypothesis_count: int = 1,
    confidence: str = "low",
    statuses: tuple[str, ...] | None = None,
) -> Context:
    now = datetime.now(timezone.utc).replace(microsecond=0) - timedelta(days=1)
    team_id, policy_id, thread_id, source_task_id, signal_id = (
        uuid4() for _ in range(5)
    )
    hypothesis_ids = tuple(uuid4() for _ in range(hypothesis_count))
    selected_statuses = statuses or tuple("active" for _ in hypothesis_ids)
    if len(selected_statuses) != hypothesis_count:
        raise ValueError("status_count_mismatch")
    snapshot_ref, snapshot_hash = snapshot_store.put(b"RW-5 execution fixture")

    with session_factory.begin() as session:
        session.add(
            Team(
                id=team_id,
                domain="rw5_decay_execution",
                status="active",
                world_memory_revision=0,
            )
        )
        session.flush()
        session.add(
            TeamPolicy(
                id=policy_id,
                team_id=team_id,
                version=1,
                rules={"decay": {"decay_window_seconds": 60}},
            )
        )
        session.flush()
        session.add(
            Thread(
                id=thread_id,
                team_id=team_id,
                domain="rw5_decay_execution",
                title="RW-5 decay execution fixture",
                status="active",
                created_at=now,
                last_updated_at=now,
            )
        )
        session.add(
            Task(
                id=source_task_id,
                team_id=team_id,
                task_type="operator_update",
                status="done",
                attempt_count=1,
                policy_version=1,
                objective_id=None,
                plan_id=None,
                plan_action_id=None,
                allowed_writes=["Hypothesis", "EvidenceLink", "ConfidenceChange"],
                budget={"max_tool_calls": 0, "max_cost_usd": 0.0},
                completed_at=now,
                max_attempts=3,
            )
        )
        session.add(
            Signal(
                id=signal_id,
                domain="rw5_decay_execution",
                source_type="fixture",
                origin_url=f"https://example.test/rw5-execution/{team_id}",
                fetched_at=now,
                content_hash=snapshot_hash,
                snapshot_ref=snapshot_ref,
            )
        )
        session.flush()
        for hypothesis_id, status in zip(
            hypothesis_ids, selected_statuses, strict=True
        ):
            session.add(
                Hypothesis(
                    id=hypothesis_id,
                    team_id=team_id,
                    thread_id=thread_id,
                    statement=f"RW-5 execution hypothesis {hypothesis_id}",
                    status=status,
                    confidence=confidence,
                    created_at=now,
                    last_touched_at=now,
                )
            )
        session.flush()
        for hypothesis_id in hypothesis_ids:
            session.add(
                Event(
                    id=uuid4(),
                    task_id=source_task_id,
                    type="hypothesis_created",
                    payload={
                        "task_id": str(source_task_id),
                        "team_id": str(team_id),
                        "hypothesis_id": str(hypothesis_id),
                        "thread_id": str(thread_id),
                        "confidence": confidence,
                    },
                    created_at=now,
                )
            )
    return Context(
        team_id=team_id,
        policy_id=policy_id,
        thread_id=thread_id,
        source_task_id=source_task_id,
        signal_id=signal_id,
        hypothesis_ids=hypothesis_ids,
        anchor_at=now,
    )


def _bootstrap(session_factory: sessionmaker[Session], context: Context) -> UUID:
    with override_decay_clock_for_test(context.anchor_at):
        with session_factory.begin() as session:
            result = bootstrap_decay_epoch(
                session,
                principal=_principal(context.team_id, "bootstrap_decay_epoch"),
                team_id=context.team_id,
            )
    return result.epoch_id


def _create_task(
    session_factory: sessionmaker[Session],
    context: Context,
    snapshot_store: SnapshotStore,
    *,
    as_of: datetime,
    slot: str,
):
    request = ScheduleSlotDecayTaskRequest(
        team_id=context.team_id,
        schedule_slot=slot,
    )
    with override_decay_clock_for_test(as_of):
        with session_factory.begin() as session:
            return create_apply_decay_task(
                session,
                principal=_principal(context.team_id, "apply_decay"),
                request=request,
                snapshot_store=snapshot_store,
            )


def _epoch(session: Session, team_id: UUID) -> DecayEpoch:
    value = session.scalar(
        select(DecayEpoch).where(
            DecayEpoch.team_id == team_id,
            DecayEpoch.status == "active",
        )
    )
    assert value is not None
    return value


def _insert_evidence(
    session_factory: sessionmaker[Session],
    context: Context,
    *,
    hypothesis_id: UUID,
    accepted_at: datetime,
    stance: str = "supports",
) -> UUID:
    link_id = uuid4()
    with session_factory.begin() as session:
        coordinator = CanonicalLockCoordinator(session)
        team = coordinator.lock_team(context.team_id)
        coordinator.lock_threads([context.thread_id])
        coordinator.lock_hypotheses([hypothesis_id])
        epoch = _epoch(session, context.team_id)
        revision = coordinator.allocate_world_memory_revision(team.id)
        session.add(
            EvidenceLink(
                id=link_id,
                team_id=team.id,
                subject_kind="hypothesis",
                evaluation_id=None,
                hypothesis_id=hypothesis_id,
                originating_task_id=context.source_task_id,
                source_kind="signal",
                outcome_id=None,
                signal_id=context.signal_id,
                snapshot_ref=None,
                snapshot_hash=None,
                stance=stance,
                quote_text=None,
                quote_start=None,
                quote_end=None,
                reference_key=f"rw5-execution-{link_id}",
                created_at=accepted_at,
                team_revision=revision,
                epoch_id=epoch.id,
                accepted_at=accepted_at,
            )
        )
    return link_id


def _query_state(
    session_factory: sessionmaker[Session], context: Context, task_id: UUID
) -> dict[str, object]:
    with session_factory() as session:
        team = session.get(Team, context.team_id)
        epoch = _epoch(session, context.team_id)
        task = session.get(Task, task_id)
        hypothesis = session.get(Hypothesis, context.hypothesis_ids[0])
        assert team is not None and task is not None and hypothesis is not None
        changes = list(
            session.scalars(
                select(ConfidenceChange)
                .where(
                    ConfidenceChange.team_id == context.team_id,
                    ConfidenceChange.hypothesis_id == hypothesis.id,
                    ConfidenceChange.cause_kind == "decay",
                    ConfidenceChange.created_by_task_id == task_id,
                )
                .order_by(ConfidenceChange.window_ordinal)
            )
        )
        outcome = session.scalar(
            select(Outcome).where(
                Outcome.recorded_by_task_id == task_id,
                Outcome.outcome_type == "task_execution",
            )
        )
        summaries = list(
            session.scalars(
                select(Event).where(
                    Event.task_id == task_id,
                    Event.type == "decay_applied",
                )
            )
        )
        return {
            "team_revision": team.world_memory_revision,
            "last_clock_at": epoch.last_clock_at,
            "task_status": task.status,
            "task_completed_at": task.completed_at,
            "confidence": hypothesis.confidence,
            "last_touched_at": hypothesis.last_touched_at,
            "changes": changes,
            "outcome": outcome,
            "summaries": summaries,
        }


def test_window_math_is_half_open_microsecond_utc_and_dst_independent() -> None:
    window_us = decay_window_microseconds(60)
    anchor_local = datetime(
        2026, 3, 8, 1, 59, 30, tzinfo=timezone(timedelta(hours=-5))
    )
    anchor = anchor_local.astimezone(timezone.utc)
    exact = anchor + timedelta(microseconds=window_us)
    before = elapsed_window_count(
        anchor, exact - timedelta(microseconds=1), window_us
    )
    assert before == 0
    assert elapsed_window_count(anchor, exact, window_us) == 1
    after = elapsed_window_count(
        anchor, exact + timedelta(microseconds=1), window_us
    )
    assert after == 1
    later_local = datetime(
        2026, 3, 8, 3, 0, 30, tzinfo=timezone(timedelta(hours=-4))
    )
    assert elapsed_window_count(anchor_local, later_local, window_us) == 1


@pytest.mark.parametrize(
    ("sqlstate", "isolation", "expected"),
    [
        ("40P01", "read committed", "retryable_lock"),
        ("55P03", "read committed", "retryable_lock"),
        ("40001", "read committed", "serialization_failure"),
        ("40001", "serializable", "retryable_serialization"),
        ("57014", "read committed", "statement_timeout"),
        ("23514", "serializable", "non_retryable"),
    ],
)
def test_postgres_sqlstate_classification(sqlstate, isolation, expected) -> None:
    error = DBAPIError("SELECT 1", {}, SimpleNamespace(sqlstate=sqlstate))
    assert classify_postgres_error(
        error, transaction_isolation=isolation
    ) == expected


def test_admission_rejects_a_forged_apply_decay_task(
    session_factory: sessionmaker[Session],
    snapshot_store: SnapshotStore,
) -> None:
    context = _seed(session_factory, snapshot_store)
    _bootstrap(session_factory, context)
    request = ScheduleSlotDecayTaskRequest(
        team_id=context.team_id, schedule_slot="forged"
    )
    task_id = canonical_decay_task_id(request)
    with session_factory.begin() as session:
        session.add(
            Task(
                id=task_id,
                team_id=context.team_id,
                task_type="apply_decay",
                status="pending",
                attempt_count=0,
                policy_version=1,
                objective_id=None,
                plan_id=None,
                plan_action_id=None,
                signal_id=None,
                identity_version=None,
                allowed_writes=list(DECAY_ALLOWED_WRITES),
                budget={
                    "max_tool_calls": 0,
                    "max_cost_usd": 0.0,
                    "deadline_seconds": 5,
                },
                max_attempts=3,
            )
        )
    runtime = TaskRuntime(session_factory, snapshot_store)
    with pytest.raises(TaskNotEligible):
        runtime.admit(task_id)
    with session_factory() as session:
        task = session.get(Task, task_id)
        starts = list(
            session.scalars(
                select(Event).where(
                    Event.task_id == task_id,
                    Event.type == "task_started",
                )
            )
        )
        assert task is not None
        assert task.status == "pending"
        assert task.attempt_count == 0
        assert starts == []


def test_high_to_low_multi_window_catchup_and_low_noop(
    session_factory: sessionmaker[Session],
    snapshot_store: SnapshotStore,
) -> None:
    context = _seed(session_factory, snapshot_store, confidence="high")
    _bootstrap(session_factory, context)
    window = timedelta(seconds=60)
    as_of = context.anchor_at + 3 * window + timedelta(microseconds=1)
    task_result = _create_task(
        session_factory, context, snapshot_store, as_of=as_of, slot="three-windows"
    )
    assert task_result.task_id is not None
    original_last_touched: datetime | None = None
    with session_factory() as session:
        hypothesis = session.get(Hypothesis, context.hypothesis_ids[0])
        thread = session.get(Thread, context.thread_id)
        assert hypothesis is not None and thread is not None
        original_last_touched = hypothesis.last_touched_at
        original_thread_updated = thread.last_updated_at
    runtime = TaskRuntime(session_factory, snapshot_store)
    result = runtime.execute_apply_decay(task_result.task_id)
    assert result.status == "done"
    state = _query_state(session_factory, context, task_result.task_id)
    changes = state["changes"]
    assert [row.window_ordinal for row in changes] == [1, 2]
    assert [(row.from_confidence, row.to_confidence) for row in changes] == [
        ("high", "moderate"),
        ("moderate", "low"),
    ]
    assert state["confidence"] == "low"
    assert state["team_revision"] == 1
    assert state["last_clock_at"] == as_of
    assert state["outcome"] is not None
    assert len(state["summaries"]) == 1
    with session_factory() as session:
        hypothesis = session.get(Hypothesis, context.hypothesis_ids[0])
        thread = session.get(Thread, context.thread_id)
        assert hypothesis is not None and thread is not None
        assert hypothesis.last_touched_at == original_last_touched
        assert thread.last_updated_at == original_thread_updated
        assert thread.status == "active"

    later = as_of + window
    second = _create_task(
        session_factory, context, snapshot_store, as_of=later, slot="low-floor"
    )
    assert second.task_id is not None
    runtime.execute_apply_decay(second.task_id)
    after = _query_state(session_factory, context, second.task_id)
    assert after["confidence"] == "low"
    assert after["team_revision"] == 1
    assert after["last_clock_at"] == later
    assert after["changes"] == []


def test_multi_task_catchup_uses_next_decay_window_ordinal(
    session_factory: sessionmaker[Session],
    snapshot_store: SnapshotStore,
) -> None:
    context = _seed(session_factory, snapshot_store, confidence="high")
    _bootstrap(session_factory, context)
    first_at = context.anchor_at + timedelta(seconds=60)
    first = _create_task(
        session_factory, context, snapshot_store, as_of=first_at, slot="window-one"
    )
    assert first.task_id is not None
    runtime = TaskRuntime(session_factory, snapshot_store)
    runtime.execute_apply_decay(first.task_id)
    second_at = context.anchor_at + timedelta(seconds=120)
    second = _create_task(
        session_factory, context, snapshot_store, as_of=second_at, slot="window-two"
    )
    assert second.task_id is not None
    runtime.execute_apply_decay(second.task_id)
    with session_factory() as session:
        changes = list(
            session.scalars(
                select(ConfidenceChange)
                .where(
                    ConfidenceChange.team_id == context.team_id,
                    ConfidenceChange.hypothesis_id == context.hypothesis_ids[0],
                    ConfidenceChange.cause_kind == "decay",
                )
                .order_by(ConfidenceChange.window_ordinal)
            )
        )
    assert [row.window_ordinal for row in changes] == [1, 2]
    assert [(row.from_confidence, row.to_confidence) for row in changes] == [
        ("high", "moderate"),
        ("moderate", "low"),
    ]


@pytest.mark.parametrize("stance", ["supports", "challenges"])
def test_eligible_evidence_after_manifest_is_skipped_then_resets_age(
    session_factory: sessionmaker[Session],
    snapshot_store: SnapshotStore,
    stance: str,
) -> None:
    context = _seed(session_factory, snapshot_store, confidence="high")
    _bootstrap(session_factory, context)
    first_at = context.anchor_at + timedelta(seconds=60)
    stale_task = _create_task(
        session_factory, context, snapshot_store, as_of=first_at, slot=f"old-{stance}"
    )
    assert stale_task.task_id is not None
    accepted_at = first_at + timedelta(microseconds=1)
    _insert_evidence(
        session_factory,
        context,
        hypothesis_id=context.hypothesis_ids[0],
        accepted_at=accepted_at,
        stance=stance,
    )
    runtime = TaskRuntime(session_factory, snapshot_store)
    runtime.execute_apply_decay(stale_task.task_id)
    stale_state = _query_state(session_factory, context, stale_task.task_id)
    assert stale_state["confidence"] == "high"
    assert stale_state["team_revision"] == 1
    summary = stale_state["summaries"][0].payload
    assert summary["skipped_hypotheses"] == [
        {
            "hypothesis_id": str(context.hypothesis_ids[0]),
            "reason": "newer_evidence_after_watermark",
        }
    ]

    before_due = accepted_at + timedelta(seconds=60, microseconds=-1)
    fresh_before = _create_task(
        session_factory, context, snapshot_store,
        as_of=before_due, slot=f"fresh-before-{stance}"
    )
    assert fresh_before.task_id is not None
    runtime.execute_apply_decay(fresh_before.task_id)
    state_before = _query_state(session_factory, context, fresh_before.task_id)
    assert state_before["confidence"] == "high"
    assert state_before["team_revision"] == 1

    exact_due = accepted_at + timedelta(seconds=60)
    fresh_exact = _create_task(
        session_factory, context, snapshot_store,
        as_of=exact_due, slot=f"fresh-exact-{stance}"
    )
    assert fresh_exact.task_id is not None
    runtime.execute_apply_decay(fresh_exact.task_id)
    state_exact = _query_state(session_factory, context, fresh_exact.task_id)
    assert state_exact["confidence"] == "moderate"
    assert state_exact["team_revision"] == 2


def test_mentions_do_not_reset_baseline_age(
    session_factory: sessionmaker[Session],
    snapshot_store: SnapshotStore,
) -> None:
    context = _seed(session_factory, snapshot_store, confidence="high")
    _bootstrap(session_factory, context)
    mention_at = context.anchor_at + timedelta(seconds=30)
    _insert_evidence(
        session_factory,
        context,
        hypothesis_id=context.hypothesis_ids[0],
        accepted_at=mention_at,
        stance="mentions",
    )
    as_of = context.anchor_at + timedelta(seconds=60)
    created = _create_task(
        session_factory, context, snapshot_store, as_of=as_of, slot="mentions"
    )
    assert created.task_id is not None
    TaskRuntime(session_factory, snapshot_store).execute_apply_decay(created.task_id)
    state = _query_state(session_factory, context, created.task_id)
    assert state["confidence"] == "moderate"
    assert state["team_revision"] == 2


@pytest.mark.parametrize("inactive_status", ["superseded", "rejected"])
def test_inactive_manifest_member_is_skipped_while_active_member_decays(
    session_factory: sessionmaker[Session],
    snapshot_store: SnapshotStore,
    inactive_status: str,
) -> None:
    context = _seed(
        session_factory,
        snapshot_store,
        hypothesis_count=2,
        confidence="high",
    )
    _bootstrap(session_factory, context)
    as_of = context.anchor_at + timedelta(seconds=60)
    created = _create_task(
        session_factory, context, snapshot_store, as_of=as_of, slot="mixed-status"
    )
    assert created.task_id is not None
    with session_factory.begin() as session:
        session.execute(
            text("UPDATE public.hypotheses SET status = :status WHERE id = :id"),
            {"id": context.hypothesis_ids[1], "status": inactive_status},
        )
    TaskRuntime(session_factory, snapshot_store).execute_apply_decay(created.task_id)
    with session_factory() as session:
        active = session.get(Hypothesis, context.hypothesis_ids[0])
        inactive = session.get(Hypothesis, context.hypothesis_ids[1])
        summary = session.scalar(
            select(Event).where(
                Event.task_id == created.task_id,
                Event.type == "decay_applied",
            )
        )
        assert active is not None and inactive is not None and summary is not None
        assert active.confidence == "moderate"
        assert inactive.confidence == "high"
        assert summary.payload["skipped_hypotheses"] == [
            {
                "hypothesis_id": str(context.hypothesis_ids[1]),
                "reason": "hypothesis_not_active",
            }
        ]


def test_rebase_generation_stops_stale_task_and_allows_fresh_request(
    session_factory: sessionmaker[Session],
    snapshot_store: SnapshotStore,
) -> None:
    context = _seed(session_factory, snapshot_store, confidence="high")
    epoch_id = _bootstrap(session_factory, context)
    stale_at = context.anchor_at + timedelta(seconds=60)
    stale = _create_task(
        session_factory, context, snapshot_store, as_of=stale_at, slot="before-rebase"
    )
    assert stale.task_id is not None
    with override_decay_clock_for_test(stale_at + timedelta(microseconds=1)):
        with session_factory.begin() as session:
            rebase_decay_epoch_clock(
                session,
                principal=_principal(context.team_id, "rebase_decay_epoch_clock"),
                team_id=context.team_id,
                reason="test clock source correction",
            )
    runtime = TaskRuntime(session_factory, snapshot_store)
    stopped = runtime.execute_apply_decay(stale.task_id)
    assert stopped.status == "stopped"
    with session_factory() as session:
        task = session.get(Task, stale.task_id)
        epoch = session.get(DecayEpoch, epoch_id)
        assert task is not None and epoch is not None
        stop_event = session.scalar(
            select(Event).where(
                Event.task_id == stale.task_id,
                Event.type == "task_stopped",
            )
        )
        assert stop_event is not None
        assert stop_event.payload["stopped_reason"] == "decay_task_superseded"
        assert epoch.last_clock_at == stale_at + timedelta(microseconds=1)
        assert session.scalar(
            select(func.count()).select_from(ConfidenceChange).where(
                ConfidenceChange.created_by_task_id == stale.task_id,
                ConfidenceChange.cause_kind == "decay",
            )
        ) == 0

    request = ScheduleSlotDecayTaskRequest(
        team_id=context.team_id, schedule_slot="before-rebase"
    )
    with session_factory.begin() as session:
        replay = create_apply_decay_task(
            session,
            principal=_principal(context.team_id, "apply_decay"),
            request=request,
            snapshot_store=snapshot_store,
        )
    assert replay.outcome == "replayed"
    assert replay.task_id == stale.task_id
    assert replay.envelope == stale.envelope

    fresh_at = stale_at + timedelta(microseconds=2)
    fresh = _create_task(
        session_factory, context, snapshot_store, as_of=fresh_at, slot="after-rebase"
    )
    assert fresh.task_id is not None
    assert runtime.execute_apply_decay(fresh.task_id).status == "done"


@pytest.mark.parametrize(
    "phase",
    [
        "before_business_writes",
        "after_confidence_change_writes",
        "before_summary_event",
        "before_outcome_task_update",
    ],
)
def test_fault_injection_rolls_back_entire_decay_finalization(
    session_factory: sessionmaker[Session],
    snapshot_store: SnapshotStore,
    phase: str,
) -> None:
    context = _seed(session_factory, snapshot_store, confidence="high")
    _bootstrap(session_factory, context)
    as_of = context.anchor_at + timedelta(seconds=60)
    created = _create_task(
        session_factory, context, snapshot_store, as_of=as_of, slot=f"fault-{phase}"
    )
    assert created.task_id is not None
    runtime = TaskRuntime(session_factory, snapshot_store)
    with override_decay_execution_for_test(fault_phase=phase):
        with pytest.raises(DecayInjectedFailure):
            runtime.execute_apply_decay(created.task_id)
    with session_factory() as session:
        team = session.get(Team, context.team_id)
        epoch = _epoch(session, context.team_id)
        hypothesis = session.get(Hypothesis, context.hypothesis_ids[0])
        task = session.get(Task, created.task_id)
        assert team is not None and hypothesis is not None and task is not None
        assert team.world_memory_revision == 0
        assert epoch.last_clock_at == context.anchor_at
        assert hypothesis.confidence == "high"
        assert task.status == "running"
        assert session.scalar(
            select(func.count()).select_from(ConfidenceChange).where(
                ConfidenceChange.created_by_task_id == created.task_id,
                ConfidenceChange.cause_kind == "decay",
            )
        ) == 0
        assert session.scalar(
            select(func.count()).select_from(Event).where(
                Event.task_id == created.task_id,
                Event.type == "decay_applied",
            )
        ) == 0
        assert session.scalar(
            select(func.count()).select_from(Outcome).where(
                Outcome.recorded_by_task_id == created.task_id
            )
        ) == 0


def test_duration_limit_stops_task_without_retry_or_business_writes(
    session_factory: sessionmaker[Session],
    snapshot_store: SnapshotStore,
) -> None:
    context = _seed(session_factory, snapshot_store, confidence="high")
    _bootstrap(session_factory, context)
    as_of = context.anchor_at + timedelta(seconds=60)
    created = _create_task(
        session_factory, context, snapshot_store, as_of=as_of, slot="duration-cap"
    )
    assert created.task_id is not None
    with override_decay_execution_for_test(elapsed_ms=5001):
        result = TaskRuntime(session_factory, snapshot_store).execute_apply_decay(
            created.task_id
        )
    assert result.status == "stopped"
    with session_factory() as session:
        task = session.get(Task, created.task_id)
        stop_event = session.scalar(
            select(Event).where(
                Event.task_id == created.task_id,
                Event.type == "task_stopped",
            )
        )
        assert task is not None and stop_event is not None
        assert task.status == "stopped"
        assert stop_event.payload["stopped_reason"] == "decay_execution_limit_exceeded"
        assert session.scalar(
            select(func.count()).select_from(Event).where(
                Event.task_id == created.task_id,
                Event.type.in_(("task_attempt_failed", "task_retry_scheduled")),
            )
        ) == 0
        assert session.scalar(
            select(func.count()).select_from(ConfidenceChange).where(
                ConfidenceChange.created_by_task_id == created.task_id,
                ConfidenceChange.cause_kind == "decay",
            )
        ) == 0


def test_corrupt_confidence_projection_fails_whole_batch_without_partial_writes(
    session_factory: sessionmaker[Session],
    snapshot_store: SnapshotStore,
) -> None:
    context = _seed(session_factory, snapshot_store, confidence="high")
    _bootstrap(session_factory, context)
    as_of = context.anchor_at + timedelta(seconds=60)
    created = _create_task(
        session_factory, context, snapshot_store, as_of=as_of, slot="projection-corrupt"
    )
    assert created.task_id is not None
    with session_factory.begin() as session:
        session.execute(
            text("UPDATE public.hypotheses SET confidence = 'low' WHERE id = :id"),
            {"id": context.hypothesis_ids[0]},
        )
    result = TaskRuntime(session_factory, snapshot_store).execute_apply_decay(
        created.task_id
    )
    assert result.status == "failed"
    with session_factory() as session:
        team = session.get(Team, context.team_id)
        epoch = _epoch(session, context.team_id)
        hypothesis = session.get(Hypothesis, context.hypothesis_ids[0])
        assert team is not None and hypothesis is not None
        assert team.world_memory_revision == 0
        assert epoch.last_clock_at == context.anchor_at
        assert hypothesis.confidence == "low"
        assert session.scalar(
            select(func.count()).select_from(ConfidenceChange).where(
                ConfidenceChange.created_by_task_id == created.task_id,
                ConfidenceChange.cause_kind == "decay",
            )
        ) == 0


def test_concurrent_execute_calls_have_one_business_winner_and_replay(
    session_factory: sessionmaker[Session],
    snapshot_store: SnapshotStore,
) -> None:
    context = _seed(session_factory, snapshot_store, confidence="high")
    _bootstrap(session_factory, context)
    as_of = context.anchor_at + timedelta(seconds=60)
    created = _create_task(
        session_factory, context, snapshot_store, as_of=as_of, slot="same-task-race"
    )
    assert created.task_id is not None

    def invoke():
        return TaskRuntime(session_factory, snapshot_store).execute_apply_decay(
            created.task_id
        )

    with ThreadPoolExecutor(max_workers=2) as executor:
        futures = [executor.submit(invoke) for _ in range(2)]
        results = [future.result() for future in futures]
    assert all(result.status == "done" for result in results)
    state = _query_state(session_factory, context, created.task_id)
    assert len(state["changes"]) == 1
    assert len(state["summaries"]) == 1
    assert state["team_revision"] == 1


def test_stale_confidence_history_aborts_without_partial_decay(
    session_factory: sessionmaker[Session],
    snapshot_store: SnapshotStore,
) -> None:
    context = _seed(session_factory, snapshot_store, confidence="high")
    _bootstrap(session_factory, context)
    as_of = context.anchor_at + timedelta(seconds=60)
    created = _create_task(
        session_factory, context, snapshot_store, as_of=as_of, slot="stale-confidence"
    )
    assert created.task_id is not None
    accepted_at = as_of - timedelta(microseconds=1)
    link_id = _insert_evidence(
        session_factory,
        context,
        hypothesis_id=context.hypothesis_ids[0],
        accepted_at=accepted_at,
    )
    with session_factory.begin() as session:
        coordinator = CanonicalLockCoordinator(session)
        team = coordinator.lock_team(context.team_id)
        coordinator.lock_threads([context.thread_id])
        hypotheses = coordinator.lock_hypotheses([context.hypothesis_ids[0]])
        revision = coordinator.allocate_world_memory_revision(team.id)
        assert len(hypotheses) == 1
        session.add(
            ConfidenceChange(
                id=uuid4(),
                team_id=team.id,
                hypothesis_id=context.hypothesis_ids[0],
                from_confidence="high",
                to_confidence="moderate",
                cause_kind="evidence",
                evidence_link_id=link_id,
                created_by_task_id=context.source_task_id,
                idempotency_key="rw5-stale-confidence-change",
                team_revision=revision,
                epoch_id=_epoch(session, context.team_id).id,
                accepted_at=accepted_at,
                transition_ordinal=1,
                policy_version=None,
                algorithm_version=None,
                anchor_kind=None,
                anchor_id=None,
                window_ordinal=None,
                created_at=accepted_at,
            )
        )
        hypotheses[0].confidence = "moderate"
    result = TaskRuntime(session_factory, snapshot_store).execute_apply_decay(
        created.task_id
    )
    assert result.status == "failed"
    with session_factory() as session:
        task = session.get(Task, created.task_id)
        team = session.get(Team, context.team_id)
        assert task is not None and team is not None
        assert team.world_memory_revision == 2
        assert session.scalar(
            select(func.count()).select_from(ConfidenceChange).where(
                ConfidenceChange.created_by_task_id == created.task_id,
                ConfidenceChange.cause_kind == "decay",
            )
        ) == 0


@pytest.mark.parametrize(
    "corruption",
    ["terminal_task_without_outcome", "outcome_without_terminal_task"],
)
def test_terminal_recovery_checks_only_task_and_outcome_and_fails_closed(
    session_factory: sessionmaker[Session],
    snapshot_store: SnapshotStore,
    corruption: str,
) -> None:
    context = _seed(session_factory, snapshot_store, confidence="low")
    _bootstrap(session_factory, context)
    created = _create_task(
        session_factory,
        context,
        snapshot_store,
        as_of=context.anchor_at + timedelta(seconds=1),
        slot=f"recovery-state-{corruption}",
    )
    assert created.task_id is not None
    runtime = TaskRuntime(session_factory, snapshot_store)
    runtime.execute_apply_decay(created.task_id)
    runtime.recover_interrupted()
    with session_factory.begin() as session:
        if corruption == "terminal_task_without_outcome":
            session.execute(
                text("DELETE FROM public.outcomes WHERE recorded_by_task_id = :id"),
                {"id": created.task_id},
            )
            session.execute(
                text("UPDATE public.tasks SET status = 'stopped' WHERE id = :id"),
                {"id": created.task_id},
            )
        else:
            session.execute(
                text(
                    "UPDATE public.tasks SET status = 'running', completed_at = NULL "
                    "WHERE id = :id"
                ),
                {"id": created.task_id},
            )
    with pytest.raises(TaskNotFinalizable, match="recorded_terminal_outcome_corrupt"):
        runtime.recover_interrupted()


def test_exact_capacity_500_hypotheses_and_10000_history_rows_uses_index(
    session_factory: sessionmaker[Session],
    snapshot_store: SnapshotStore,
) -> None:
    context = _seed(
        session_factory,
        snapshot_store,
        hypothesis_count=500,
        confidence="low",
    )
    _bootstrap(session_factory, context)
    accepted_at = context.anchor_at + timedelta(microseconds=1)
    with session_factory.begin() as session:
        coordinator = CanonicalLockCoordinator(session)
        team = coordinator.lock_team(context.team_id)
        coordinator.lock_threads([context.thread_id])
        coordinator.lock_hypotheses(sorted(context.hypothesis_ids))
        revision = coordinator.allocate_world_memory_revision(team.id)
        session.add_all(
            [
                EvidenceLink(
                    id=uuid4(),
                    team_id=context.team_id,
                    subject_kind="hypothesis",
                    evaluation_id=None,
                    hypothesis_id=context.hypothesis_ids[index % 500],
                    originating_task_id=context.source_task_id,
                    source_kind="signal",
                    outcome_id=None,
                    signal_id=context.signal_id,
                    snapshot_ref=None,
                    snapshot_hash=None,
                    stance="supports",
                    quote_text=None,
                    quote_start=None,
                    quote_end=None,
                    reference_key=f"capacity-{index}",
                    created_at=accepted_at,
                    team_revision=revision,
                    epoch_id=_epoch(session, context.team_id).id,
                    accepted_at=accepted_at,
                )
                for index in range(9500)
            ]
        )
    with session_factory.begin() as session:
        session.execute(text("ANALYZE public.evidence_links"))
        plan_lines = session.execute(
            text(
                """
                EXPLAIN (COSTS OFF)
                SELECT id
                FROM public.evidence_links
                WHERE team_id = :team_id
                  AND epoch_id = :epoch_id
                  AND hypothesis_id = :hypothesis_id
                  AND team_revision > 0
                  AND stance IN ('supports', 'challenges')
                  AND subject_kind = 'hypothesis'
                """
            ),
            {
                "team_id": context.team_id,
                "epoch_id": _epoch(session, context.team_id).id,
                "hypothesis_id": context.hypothesis_ids[0],
            },
        ).scalars().all()
    assert any(
        "ix_evidence_links_team_epoch_hyp_rev" in line for line in plan_lines
    )
    as_of = context.anchor_at + timedelta(seconds=1)
    started = time.monotonic()
    created = _create_task(
        session_factory, context, snapshot_store, as_of=as_of, slot="capacity-10k"
    )
    assert created.outcome == "created"
    assert created.task_id is not None
    result = TaskRuntime(session_factory, snapshot_store).execute_apply_decay(
        created.task_id
    )
    assert result.status == "done"
    assert time.monotonic() - started < 5.0


def test_task_without_snapshot_store_cannot_be_admitted(
    session_factory: sessionmaker[Session],
    snapshot_store: SnapshotStore,
) -> None:
    context = _seed(session_factory, snapshot_store)
    _bootstrap(session_factory, context)
    created = _create_task(
        session_factory,
        context,
        snapshot_store,
        as_of=context.anchor_at + timedelta(seconds=1),
        slot="store-required",
    )
    assert created.task_id is not None
    with pytest.raises(TaskNotEligible, match="decay_snapshot_store_required"):
        TaskRuntime(session_factory).admit(created.task_id)
    with session_factory() as session:
        task = session.get(Task, created.task_id)
        assert task is not None and task.status == "pending"



def test_last_clock_advanced_by_later_task_stops_older_task_and_replays(
    session_factory: sessionmaker[Session],
    snapshot_store: SnapshotStore,
) -> None:
    context = _seed(session_factory, snapshot_store, confidence="high")
    _bootstrap(session_factory, context)
    first_at = context.anchor_at + timedelta(seconds=60)
    later_at = context.anchor_at + timedelta(seconds=120)
    older = _create_task(
        session_factory, context, snapshot_store, as_of=first_at, slot="older-task"
    )
    later = _create_task(
        session_factory, context, snapshot_store, as_of=later_at, slot="later-task"
    )
    assert older.task_id is not None and later.task_id is not None
    runtime = TaskRuntime(session_factory, snapshot_store)
    assert runtime.execute_apply_decay(later.task_id).status == "done"
    stopped = runtime.execute_apply_decay(older.task_id)
    assert stopped.status == "stopped"
    state = _query_state(session_factory, context, older.task_id)
    assert state["last_clock_at"] == later_at
    assert state["confidence"] == "low"
    assert state["team_revision"] == 1
    request = ScheduleSlotDecayTaskRequest(
        team_id=context.team_id, schedule_slot="older-task"
    )
    with session_factory.begin() as session:
        replay = create_apply_decay_task(
            session,
            principal=_principal(context.team_id, "apply_decay"),
            request=request,
            snapshot_store=snapshot_store,
        )
    assert replay.outcome == "replayed"
    assert replay.task_id == older.task_id
    assert replay.envelope == older.envelope
    fresh = _create_task(
        session_factory,
        context,
        snapshot_store,
        as_of=later_at + timedelta(microseconds=1),
        slot="fresh-after-high-water",
    )
    assert fresh.task_id is not None
    assert runtime.execute_apply_decay(fresh.task_id).status == "done"


def test_superseded_epoch_fails_task_without_old_epoch_business_writes(
    session_factory: sessionmaker[Session],
    snapshot_store: SnapshotStore,
) -> None:
    context = _seed(session_factory, snapshot_store, confidence="high")
    old_epoch_id = _bootstrap(session_factory, context)
    created = _create_task(
        session_factory,
        context,
        snapshot_store,
        as_of=context.anchor_at + timedelta(seconds=60),
        slot="superseded-epoch",
    )
    assert created.task_id is not None
    with session_factory.begin() as session:
        transitioned = transition_decay_epoch(
            session,
            principal=_principal(context.team_id, "transition_decay_epoch"),
            team_id=context.team_id,
            transition_kind="algorithm_change",
            algorithm_version="decay_v2",
        )
    assert transitioned.epoch_id != old_epoch_id
    result = TaskRuntime(session_factory, snapshot_store).execute_apply_decay(
        created.task_id
    )
    assert result.status == "failed"
    with session_factory() as session:
        task = session.get(Task, created.task_id)
        assert task is not None and task.status == "failed"
        assert session.scalar(
            select(func.count()).select_from(ConfidenceChange).where(
                ConfidenceChange.created_by_task_id == created.task_id,
                ConfidenceChange.cause_kind == "decay",
            )
        ) == 0
        assert session.scalar(
            select(func.count()).select_from(Event).where(
                Event.task_id == created.task_id,
                Event.type == "decay_applied",
            )
        ) == 0


def test_world_memory_evidence_and_decay_race_is_serialized_by_team_lock(
    session_factory: sessionmaker[Session],
    snapshot_store: SnapshotStore,
) -> None:
    context = _seed(
        session_factory,
        snapshot_store,
        hypothesis_count=2,
        confidence="high",
    )
    _bootstrap(session_factory, context)
    as_of = context.anchor_at + timedelta(seconds=60)
    created = _create_task(
        session_factory,
        context,
        snapshot_store,
        as_of=as_of,
        slot="evidence-first-race",
    )
    assert created.task_id is not None
    start_together = threading.Barrier(2)

    def world_memory_writer():
        start_together.wait(timeout=20)
        return _insert_evidence(
            session_factory,
            context,
            hypothesis_id=context.hypothesis_ids[0],
            accepted_at=as_of + timedelta(microseconds=1),
            stance="supports",
        )

    def decay_executor():
        start_together.wait(timeout=20)
        return TaskRuntime(session_factory, snapshot_store).execute_apply_decay(
            created.task_id
        )

    with ThreadPoolExecutor(max_workers=2) as executor:
        writer_future = executor.submit(world_memory_writer)
        decay_future = executor.submit(decay_executor)
        assert writer_future.result() is not None
        result = decay_future.result()
    assert result.status == "done"
    state = _query_state(session_factory, context, created.task_id)
    summary = state["summaries"][0].payload
    with session_factory() as session:
        second_hypothesis = session.get(Hypothesis, context.hypothesis_ids[1])
        assert second_hypothesis is not None
        second_confidence = second_hypothesis.confidence
    if state["confidence"] == "high":
        # Evidence won Team first; decay skips that member but decays the other.
        assert state["team_revision"] == 2
        assert second_confidence == "moderate"
        assert summary["skipped_hypotheses"] == [
            {
                "hypothesis_id": str(context.hypothesis_ids[0]),
                "reason": "newer_evidence_after_watermark",
            }
        ]
    else:
        # Decay won Team first; the later writer reads the lowered projection.
        assert state["confidence"] == "moderate"
        assert second_confidence == "moderate"
        assert state["team_revision"] == 2
        assert summary["skipped_hypotheses"] == []

def test_decay_committed_first_is_visible_to_later_triage_world_memory_writer(
    session_factory: sessionmaker[Session],
    snapshot_store: SnapshotStore,
) -> None:
    context = _seed(session_factory, snapshot_store, confidence="high")
    _bootstrap(session_factory, context)
    as_of = context.anchor_at + timedelta(seconds=60)
    created = _create_task(
        session_factory, context, snapshot_store, as_of=as_of, slot="decay-first-race"
    )
    assert created.task_id is not None
    decay_committed = threading.Event()

    def execute_decay():
        result = TaskRuntime(session_factory, snapshot_store).execute_apply_decay(
            created.task_id
        )
        decay_committed.set()
        return result

    def later_world_memory_writer():
        assert decay_committed.wait(timeout=20)
        with session_factory.begin() as session:
            coordinator = CanonicalLockCoordinator(session)
            team = coordinator.lock_team(context.team_id)
            coordinator.lock_threads([context.thread_id])
            hypotheses = coordinator.lock_hypotheses(
                [context.hypothesis_ids[0]]
            )
            observed_confidence = hypotheses[0].confidence
            revision = coordinator.allocate_world_memory_revision(team.id)
            epoch = _epoch(session, team.id)
            link_id = uuid4()
            accepted_at = as_of + timedelta(microseconds=1)
            session.add(
                EvidenceLink(
                    id=link_id,
                    team_id=team.id,
                    subject_kind="hypothesis",
                    evaluation_id=None,
                    hypothesis_id=context.hypothesis_ids[0],
                    originating_task_id=context.source_task_id,
                    source_kind="signal",
                    outcome_id=None,
                    signal_id=context.signal_id,
                    snapshot_ref=None,
                    snapshot_hash=None,
                    stance="supports",
                    quote_text=None,
                    quote_start=None,
                    quote_end=None,
                    reference_key=f"triage-after-decay-{link_id}",
                    created_at=accepted_at,
                    team_revision=revision,
                    epoch_id=epoch.id,
                    accepted_at=accepted_at,
                )
            )
            return observed_confidence

    with ThreadPoolExecutor(max_workers=2) as executor:
        decay_future = executor.submit(execute_decay)
        writer_future = executor.submit(later_world_memory_writer)
        assert decay_future.result().status == "done"
        assert writer_future.result() == "moderate"


def test_decay_commits_before_triage_and_triage_observes_lowered_confidence(
    session_factory: sessionmaker[Session],
    snapshot_store: SnapshotStore,
    prerequisites,
) -> None:
    import test_rw4_3_matcher_and_receipt as matcher

    triage_task_id, signal_id, thread_id, _ = matcher._base_case(
        session_factory, snapshot_store, prerequisites
    )
    assert thread_id is not None
    with session_factory.begin() as session:
        latest_policy = session.scalar(
            select(TeamPolicy)
            .where(TeamPolicy.team_id == prerequisites.team_id)
            .order_by(TeamPolicy.version.desc())
            .limit(1)
        )
        hypothesis = session.scalar(
            select(Hypothesis).where(
                Hypothesis.team_id == prerequisites.team_id,
                Hypothesis.thread_id == thread_id,
            )
        )
        assert latest_policy is not None and hypothesis is not None
        hypothesis.confidence = "high"
        session.add(
            Event(
                id=uuid4(),
                task_id=prerequisites.task_id,
                type="hypothesis_created",
                payload={
                    "team_id": str(prerequisites.team_id),
                    "hypothesis_id": str(hypothesis.id),
                    "thread_id": str(hypothesis.thread_id),
                    "confidence": "high",
                },
                created_at=datetime.now(timezone.utc),
            )
        )
        rules = dict(latest_policy.rules)
        rules["decay"] = {"decay_window_seconds": 60}
        decay_policy_row = TeamPolicy(
            id=uuid4(),
            team_id=prerequisites.team_id,
            version=latest_policy.version + 1,
            rules=rules,
        )
        session.add(decay_policy_row)
        session.flush()
        session.execute(
            delete(Event).where(
                Event.task_id == triage_task_id,
                Event.type == "triage_signal_requested",
            )
        )
        triage_task = session.get(Task, triage_task_id)
        assert triage_task is not None
        session.delete(triage_task)
    triage_task_id = matcher._create_triage_task(
        session_factory,
        team_id=prerequisites.team_id,
        signal_id=signal_id,
    )
    anchor_at = datetime.now(timezone.utc)
    context = Context(
        team_id=prerequisites.team_id,
        policy_id=decay_policy_row.id,
        thread_id=thread_id,
        source_task_id=prerequisites.task_id,
        signal_id=signal_id,
        hypothesis_ids=(hypothesis.id,),
        anchor_at=anchor_at,
    )
    with override_decay_clock_for_test(anchor_at):
        with session_factory.begin() as session:
            bootstrap_decay_epoch(
                session,
                principal=_principal(
                    context.team_id, "bootstrap_decay_epoch"
                ),
                team_id=context.team_id,
            )
    runtime = TaskRuntime(session_factory, snapshot_store)
    with session_factory.begin() as session:
        triage_task = session.get(Task, triage_task_id)
        assert triage_task is not None
        triage_task.status = "pending"
        triage_task.attempt_count = 0
        triage_task.completed_at = None
    runtime.admit(triage_task_id)

    decay_task = _create_task(
        session_factory,
        context,
        snapshot_store,
        as_of=anchor_at + timedelta(seconds=60),
        slot="decay-before-triage",
    )
    assert decay_task.task_id is not None
    assert runtime.execute_apply_decay(decay_task.task_id).status == "done"
    with session_factory() as session:
        hypothesis = session.get(Hypothesis, context.hypothesis_ids[0])
        assert hypothesis is not None and hypothesis.confidence == "moderate"

    triage_result = runtime.execute_triage_signal(
        triage_task_id,
        expected_embedding_space_key=matcher.SPACE_KEY,
    )
    assert triage_result.status == "done"
    with session_factory() as session:
        triage_task = session.get(Task, triage_task_id)
        disposition = session.scalar(
            select(SignalDisposition).where(
                SignalDisposition.decided_by_task_id == triage_task_id
            )
        )
        hypothesis = session.get(Hypothesis, context.hypothesis_ids[0])
        assert triage_task is not None and triage_task.status == "done"
        assert disposition is not None
        assert disposition.disposition == "matched"
        assert hypothesis is not None and hypothesis.confidence == "moderate"

def test_manual_decay_request_path_is_supported(
    session_factory: sessionmaker[Session],
    snapshot_store: SnapshotStore,
) -> None:
    context = _seed(session_factory, snapshot_store, confidence="high")
    _bootstrap(session_factory, context)
    request = ManualDecayTaskRequest(
        team_id=context.team_id,
        idempotency_token="manual-window-one",
    )
    as_of = context.anchor_at + timedelta(seconds=60)
    with override_decay_clock_for_test(as_of):
        with session_factory.begin() as session:
            created = create_apply_decay_task(
                session,
                principal=_principal(context.team_id, "apply_decay"),
                request=request,
                snapshot_store=snapshot_store,
            )
    assert created.task_id == canonical_decay_task_id(request)
    assert TaskRuntime(session_factory, snapshot_store).execute_apply_decay(
        created.task_id
    ).status == "done"
