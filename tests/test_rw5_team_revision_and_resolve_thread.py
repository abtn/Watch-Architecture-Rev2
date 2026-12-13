"""RW-5 resolve_thread mode proofs on the existing operator_update Task."""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Iterator
from uuid import UUID, uuid4

import pytest
from pydantic import ValidationError
from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session, sessionmaker

from core.models import (
    Event,
    Outcome,
    Signal,
    SignalDisposition,
    Task,
    Team,
    TeamPolicy,
    Thread,
)
from core.operator_application import (
    OperatorApplicationAdapter,
    OperatorApplicationError,
    OperatorGrant,
    OperatorNotAuthorized,
    OperatorTaskRequestConflict,
    TrustedOperatorPrincipal,
)
from core.operator_approval import canonical_operator_identity
from core.snapshot_store import SnapshotStore
from core.task_runtime import TaskRuntime
from core.world_memory import (
    ALLOWED_WRITES,
    TASK_BUDGET,
    HypothesisCreateProposal,
    OperatorUpdateRequest,
    ResolveThreadRequest,
    WorldMemoryCommitService,
    build_request_event_payload,
    task_id_for_request,
)

pytestmark = pytest.mark.isolated_db


@dataclass(frozen=True)
class ResolveThreadContext:
    team_id: UUID
    other_team_id: UUID
    policy_id: UUID
    other_policy_id: UUID
    active_thread_id: UUID
    dormant_thread_id: UUID
    alternate_thread_id: UUID
    other_team_thread_id: UUID


@pytest.fixture
def resolve_thread_context(
    session_factory: sessionmaker[Session],
) -> Iterator[ResolveThreadContext]:
    team_id, other_team_id = uuid4(), uuid4()
    policy_id, other_policy_id = uuid4(), uuid4()
    active_thread_id, dormant_thread_id = uuid4(), uuid4()
    alternate_thread_id, other_team_thread_id = uuid4(), uuid4()
    context = ResolveThreadContext(
        team_id=team_id,
        other_team_id=other_team_id,
        policy_id=policy_id,
        other_policy_id=other_policy_id,
        active_thread_id=active_thread_id,
        dormant_thread_id=dormant_thread_id,
        alternate_thread_id=alternate_thread_id,
        other_team_thread_id=other_team_thread_id,
    )
    with session_factory.begin() as session:
        session.add_all(
            [
                Team(id=team_id, domain="rw5_resolve_thread", status="active"),
                Team(
                    id=other_team_id,
                    domain="rw5_resolve_thread_other",
                    status="active",
                ),
            ]
        )
        session.flush()
        session.add_all(
            [
                TeamPolicy(
                    id=policy_id,
                    team_id=team_id,
                    version=1,
                    rules={},
                ),
                TeamPolicy(
                    id=other_policy_id,
                    team_id=other_team_id,
                    version=1,
                    rules={},
                ),
                Thread(
                    id=active_thread_id,
                    team_id=team_id,
                    domain="rw5_resolve_thread",
                    title="Active resolution target",
                    status="active",
                ),
                Thread(
                    id=dormant_thread_id,
                    team_id=team_id,
                    domain="rw5_resolve_thread",
                    title="Dormant resolution target",
                    status="dormant",
                ),
                Thread(
                    id=alternate_thread_id,
                    team_id=team_id,
                    domain="rw5_resolve_thread",
                    title="Alternate resolution target",
                    status="active",
                ),
                Thread(
                    id=other_team_thread_id,
                    team_id=other_team_id,
                    domain="rw5_resolve_thread_other",
                    title="Other Team target",
                    status="active",
                ),
            ]
        )

    try:
        yield context
    finally:
        team_ids = (team_id, other_team_id)
        with session_factory.begin() as session:
            immutable_disposition_id = session.scalar(
                select(SignalDisposition.id)
                .where(SignalDisposition.team_id.in_(team_ids))
                .limit(1)
            )
            if immutable_disposition_id is None:
                task_ids = select(Task.id).where(Task.team_id.in_(team_ids))
                session.execute(delete(Event).where(Event.task_id.in_(task_ids)))
                session.execute(
                    delete(Outcome).where(
                        Outcome.recorded_by_task_id.in_(task_ids)
                    )
                )
                session.execute(delete(Task).where(Task.team_id.in_(team_ids)))
                session.execute(
                    delete(Signal).where(
                        Signal.domain.in_(
                            ("rw5_resolve_thread", "rw5_resolve_thread_other")
                        )
                    )
                )
                session.execute(delete(Thread).where(Thread.team_id.in_(team_ids)))
                session.execute(
                    delete(TeamPolicy).where(TeamPolicy.team_id.in_(team_ids))
                )
                session.execute(delete(Team).where(Team.id.in_(team_ids)))
            # A matched SignalDisposition is immutable history. Its parent rows
            # remain in this per-test isolated database and are discarded with it.


def _principal(
    team_id: UUID,
    *,
    subject: str = "operator-rw5-resolve",
    actions: tuple[str, ...] = ("resolve_thread",),
) -> TrustedOperatorPrincipal:
    return TrustedOperatorPrincipal(
        issuer="https://host.example/identity",
        subject=subject,
        grants=frozenset(
            OperatorGrant(team_id=team_id, action=action) for action in actions
        ),
    )


def _operator_id(subject: str = "operator-rw5-resolve") -> str:
    return canonical_operator_identity(
        "https://host.example/identity",
        subject,
    )


def _resolve_request(
    thread_id: UUID,
    *,
    idempotency_key: UUID | None = None,
    reason: str = "The discussion is complete.",
) -> ResolveThreadRequest:
    return ResolveThreadRequest(
        thread_id=thread_id,
        idempotency_key=idempotency_key or uuid4(),
        reason=reason,
    )


def _team_revision(session_factory: sessionmaker[Session], team_id: UUID) -> int:
    with session_factory() as session:
        revision = session.scalar(
            select(Team.world_memory_revision).where(Team.id == team_id)
        )
    assert revision is not None
    return revision


def _create_running_resolve_task(
    session_factory: sessionmaker[Session],
    context: ResolveThreadContext,
    request: ResolveThreadRequest,
    *,
    subject: str = "operator-rw5-resolve",
    started_at: datetime | None = None,
) -> tuple[UUID, str]:
    operator_id = _operator_id(subject)
    task_id = task_id_for_request(context.team_id, request.idempotency_key)
    request_payload = build_request_event_payload(
        task_id=task_id,
        team_id=context.team_id,
        policy_version=1,
        operator_id=operator_id,
        request=request,
    )
    created_at = started_at or datetime.now(timezone.utc)
    with session_factory.begin() as session:
        session.add(
            Task(
                id=task_id,
                team_id=context.team_id,
                task_type="operator_update",
                status="running",
                attempt_count=1,
                policy_version=1,
                objective_id=None,
                plan_id=None,
                plan_action_id=None,
                allowed_writes=[],
                budget=dict(TASK_BUDGET),
                completed_at=None,
                max_attempts=3,
            )
        )
        session.flush()
        session.add_all(
            [
                Event(
                    id=uuid4(),
                    task_id=task_id,
                    type="operator_update_requested",
                    payload=request_payload,
                    created_at=created_at,
                ),
                Event(
                    id=uuid4(),
                    task_id=task_id,
                    type="task_started",
                    payload={
                        "from_status": "pending",
                        "to_status": "running",
                        "attempt_count": 1,
                    },
                    created_at=created_at,
                ),
            ]
        )
    return task_id, operator_id


def _create_ordinary_operator_update_task(
    session_factory: sessionmaker[Session],
    context: ResolveThreadContext,
    *,
    thread_id: UUID,
) -> tuple[UUID, str]:
    operator_id = _operator_id()
    request = OperatorUpdateRequest(
        thread_id=thread_id,
        idempotency_key=uuid4(),
        proposals=[
            HypothesisCreateProposal(
                kind="hypothesis_create",
                key="create-after-resolution",
                hypothesis_id=uuid4(),
                statement="This proposal must not commit to a resolved Thread.",
                confidence="low",
            )
        ],
    )
    task_id = task_id_for_request(context.team_id, request.idempotency_key)
    payload = build_request_event_payload(
        task_id=task_id,
        team_id=context.team_id,
        policy_version=1,
        operator_id=operator_id,
        request=request,
    )
    with session_factory.begin() as session:
        session.add(
            Task(
                id=task_id,
                team_id=context.team_id,
                task_type="operator_update",
                status="running",
                attempt_count=1,
                policy_version=1,
                objective_id=None,
                plan_id=None,
                plan_action_id=None,
                allowed_writes=list(ALLOWED_WRITES),
                budget=dict(TASK_BUDGET),
                completed_at=None,
                max_attempts=3,
            )
        )
        session.flush()
        session.add(
            Event(
                id=uuid4(),
                task_id=task_id,
                type="operator_update_requested",
                payload=payload,
                created_at=datetime.now(timezone.utc),
            )
        )
    return task_id, operator_id


def test_resolve_thread_request_validation_preserves_verbatim_reason() -> None:
    request_values = {
        "thread_id": uuid4(),
        "idempotency_key": uuid4(),
    }
    for invalid_reason in ("", " \t\n  "):
        with pytest.raises(ValidationError):
            ResolveThreadRequest(**request_values, reason=invalid_reason)

    with pytest.raises(ValidationError):
        ResolveThreadRequest(**request_values, reason="x" * 2001)

    exact_reason = "  \tThe exact reason is retained.\n "
    request = ResolveThreadRequest(**request_values, reason=exact_reason)
    assert request.reason == exact_reason
    assert len(ResolveThreadRequest.model_fields) == 3
    assert set(ResolveThreadRequest.model_fields) == {
        "thread_id",
        "idempotency_key",
        "reason",
    }

    maximum_reason = "🙂" * 2000
    assert len(maximum_reason) == 2000
    assert ResolveThreadRequest(**request_values, reason=maximum_reason).reason == (
        maximum_reason
    )

    with pytest.raises(ValidationError):
        ResolveThreadRequest.model_validate(
            {**request_values, "reason": "valid", "team_id": str(uuid4())}
        )


@pytest.mark.parametrize("initial_status", ("active", "dormant"))
def test_resolve_thread_commits_one_event_revision_and_typed_outcome(
    session_factory: sessionmaker[Session],
    snapshot_store: SnapshotStore,
    resolve_thread_context: ResolveThreadContext,
    initial_status: str,
) -> None:
    thread_id = (
        resolve_thread_context.active_thread_id
        if initial_status == "active"
        else resolve_thread_context.dormant_thread_id
    )
    request = _resolve_request(thread_id, reason="  Resolved verbatim.  ")
    with session_factory() as session:
        before = session.get(Thread, thread_id)
        assert before is not None
        original_domain = before.domain
        original_updated_at = before.last_updated_at

    result = OperatorApplicationAdapter(
        session_factory, snapshot_store
    ).operator_update(
        _principal(resolve_thread_context.team_id),
        request,
    )

    assert result.operation == "resolve_thread"
    assert result.task_status == "done"
    assert result.committed_count == 0
    assert result.rejected_count == 0
    assert result.from_status == initial_status
    assert result.to_status == "resolved"
    assert result.reason == request.reason
    assert result.resolved_event_id is not None
    assert _team_revision(session_factory, resolve_thread_context.team_id) == 1

    with session_factory() as session:
        task = session.get(Task, result.task_id)
        thread = session.get(Thread, thread_id)
        assert task is not None and thread is not None
        assert task.task_type == "operator_update"
        assert task.allowed_writes == []
        assert task.status == "done"
        assert thread.status == "resolved"
        assert thread.domain == original_domain
        assert thread.last_updated_at == original_updated_at

        resolved_events = list(
            session.scalars(
                select(Event).where(
                    Event.task_id == result.task_id,
                    Event.type == "thread_resolved",
                )
            )
        )
        assert len(resolved_events) == 1
        resolved_event = resolved_events[0]
        assert resolved_event.id == result.resolved_event_id
        assert set(resolved_event.payload) == {
            "task_id",
            "team_id",
            "thread_id",
            "operator_id",
            "from_status",
            "to_status",
            "reason",
        }
        assert resolved_event.payload == {
            "task_id": str(result.task_id),
            "team_id": str(resolve_thread_context.team_id),
            "thread_id": str(thread_id),
            "operator_id": result.operator_id,
            "from_status": initial_status,
            "to_status": "resolved",
            "reason": request.reason,
        }

        request_event = session.scalar(
            select(Event).where(
                Event.task_id == result.task_id,
                Event.type == "operator_update_requested",
            )
        )
        marker = session.scalar(
            select(Event).where(
                Event.task_id == result.task_id,
                Event.type == "operator_update_committed",
            )
        )
        outcome = session.scalar(
            select(Outcome).where(
                Outcome.recorded_by_task_id == result.task_id,
                Outcome.outcome_type == "task_execution",
            )
        )
        assert request_event is not None
        assert request_event.payload["operation"] == "resolve_thread"
        assert request_event.payload["reason"] == request.reason
        assert marker is not None
        assert marker.payload["operation"] == "resolve_thread"
        assert marker.payload["request_fingerprint"] == request_event.payload[
            "request_fingerprint"
        ]
        assert marker.payload["resolved_event_id"] == str(resolved_event.id)
        assert outcome is not None
        assert outcome.subject_kind == "task"
        assert outcome.subject_id == result.task_id
        assert outcome.observation_snapshot_ref is not None

    snapshot = json.loads(snapshot_store.read(outcome.observation_snapshot_ref))
    assert snapshot["result_category"] == "success_operator_update_committed"
    assert snapshot["resolution"] == {
        "operation": "resolve_thread",
        "thread_id": str(thread_id),
        "from_status": initial_status,
        "to_status": "resolved",
        "reason": request.reason,
        "resolved_event_id": str(result.resolved_event_id),
    }


def test_resolve_thread_requires_exact_team_grant_and_rejects_cross_team(
    session_factory: sessionmaker[Session],
    snapshot_store: SnapshotStore,
    resolve_thread_context: ResolveThreadContext,
) -> None:
    request = _resolve_request(resolve_thread_context.active_thread_id)
    adapter = OperatorApplicationAdapter(session_factory, snapshot_store)

    with pytest.raises(OperatorNotAuthorized):
        adapter.operator_update(
            _principal(
                resolve_thread_context.team_id,
                actions=("operator_update",),
            ),
            request,
        )

    with pytest.raises(OperatorNotAuthorized):
        adapter.operator_update(
            _principal(
                resolve_thread_context.other_team_id,
                actions=("resolve_thread",),
            ),
            request,
        )

    with session_factory() as session:
        assert session.scalar(
            select(func.count(Task.id)).where(
                Task.team_id == resolve_thread_context.team_id,
                Task.task_type == "operator_update",
            )
        ) == 0

    accepted = adapter.operator_update(
        _principal(resolve_thread_context.team_id),
        request,
    )
    assert accepted.task_status == "done"
    assert accepted.operation == "resolve_thread"


def test_resolve_thread_rejects_already_resolved_thread_without_revision(
    session_factory: sessionmaker[Session],
    snapshot_store: SnapshotStore,
    resolve_thread_context: ResolveThreadContext,
) -> None:
    with session_factory.begin() as session:
        thread = session.get(Thread, resolve_thread_context.active_thread_id)
        assert thread is not None
        thread.status = "resolved"

    request = _resolve_request(resolve_thread_context.active_thread_id)
    with pytest.raises(OperatorApplicationError):
        OperatorApplicationAdapter(session_factory, snapshot_store).operator_update(
            _principal(resolve_thread_context.team_id),
            request,
        )

    assert _team_revision(session_factory, resolve_thread_context.team_id) == 0
    with session_factory() as session:
        assert session.scalar(
            select(func.count(Task.id)).where(
                Task.team_id == resolve_thread_context.team_id
            )
        ) == 0
        assert session.scalar(
            select(func.count(Event.id)).where(Event.type == "thread_resolved")
        ) == 0


def test_resolve_thread_business_commit_rejects_already_resolved_thread(
    session_factory: sessionmaker[Session],
    snapshot_store: SnapshotStore,
    resolve_thread_context: ResolveThreadContext,
) -> None:
    thread_id = resolve_thread_context.active_thread_id
    with session_factory.begin() as session:
        thread = session.get(Thread, thread_id)
        assert thread is not None
        thread.status = "resolved"

    request = _resolve_request(thread_id)
    task_id, operator_id = _create_running_resolve_task(
        session_factory,
        resolve_thread_context,
        request,
    )
    result = WorldMemoryCommitService(
        session_factory, snapshot_store
    ).commit(task_id, 1, operator_id)

    assert result.status == "rejected"
    assert result.failure_reason == "operator_update_thread_not_available"
    assert _team_revision(session_factory, resolve_thread_context.team_id) == 0
    with session_factory() as session:
        assert session.scalar(
            select(func.count(Event.id)).where(
                Event.task_id == task_id,
                Event.type == "thread_resolved",
            )
        ) == 0
        marker = session.scalar(
            select(Event).where(
                Event.task_id == task_id,
                Event.type == "operator_update_rejected",
            )
        )
        assert marker is not None
        assert marker.payload["operation"] == "resolve_thread"


def test_ordinary_operator_update_is_rejected_on_resolved_thread(
    session_factory: sessionmaker[Session],
    snapshot_store: SnapshotStore,
    resolve_thread_context: ResolveThreadContext,
) -> None:
    with session_factory.begin() as session:
        thread = session.get(Thread, resolve_thread_context.active_thread_id)
        assert thread is not None
        thread.status = "resolved"
    task_id, operator_id = _create_ordinary_operator_update_task(
        session_factory,
        resolve_thread_context,
        thread_id=resolve_thread_context.active_thread_id,
    )

    result = WorldMemoryCommitService(
        session_factory, snapshot_store
    ).commit(task_id, 1, operator_id)

    assert result.status == "rejected"
    assert result.committed_count == 0
    assert _team_revision(session_factory, resolve_thread_context.team_id) == 0
    with session_factory() as session:
        assert session.scalar(
            select(func.count(Event.id)).where(
                Event.task_id == task_id,
                Event.type == "thread_resolved",
            )
        ) == 0


def test_resolve_thread_exact_replay_and_idempotency_conflicts(
    session_factory: sessionmaker[Session],
    snapshot_store: SnapshotStore,
    resolve_thread_context: ResolveThreadContext,
) -> None:
    key = uuid4()
    request = _resolve_request(
        resolve_thread_context.active_thread_id,
        idempotency_key=key,
        reason="Close this discussion.",
    )
    adapter = OperatorApplicationAdapter(session_factory, snapshot_store)
    principal = _principal(
        resolve_thread_context.team_id,
        actions=("resolve_thread", "operator_update"),
    )
    first = adapter.operator_update(principal, request)
    replay = adapter.operator_update(principal, request)

    assert replay.task_id == first.task_id
    assert replay.outcome_id == first.outcome_id
    assert replay.replayed
    assert _team_revision(session_factory, resolve_thread_context.team_id) == 1

    conflicts = (
        _resolve_request(
            resolve_thread_context.alternate_thread_id,
            idempotency_key=key,
            reason=request.reason,
        ),
        _resolve_request(
            resolve_thread_context.active_thread_id,
            idempotency_key=key,
            reason=request.reason + " ",
        ),
    )
    for conflicting_request in conflicts:
        with pytest.raises(OperatorTaskRequestConflict):
            adapter.operator_update(principal, conflicting_request)

    with pytest.raises(OperatorTaskRequestConflict):
        adapter.operator_update(
            _principal(
                resolve_thread_context.team_id,
                subject="different-operator",
                actions=("resolve_thread",),
            ),
            request,
        )

    ordinary_request = OperatorUpdateRequest(
        thread_id=resolve_thread_context.active_thread_id,
        idempotency_key=key,
        proposals=[
            HypothesisCreateProposal(
                kind="hypothesis_create",
                key="mode-conflict",
                hypothesis_id=uuid4(),
                statement="This is a conflicting operation mode.",
                confidence="low",
            )
        ],
    )
    with pytest.raises(OperatorTaskRequestConflict):
        adapter.operator_update(principal, ordinary_request)

    with session_factory() as session:
        assert session.scalar(
            select(func.count(Event.id)).where(
                Event.task_id == first.task_id,
                Event.type == "thread_resolved",
            )
        ) == 1
    assert _team_revision(session_factory, resolve_thread_context.team_id) == 1


def test_resolve_thread_recovery_after_commit_does_not_repeat_event_or_revision(
    session_factory: sessionmaker[Session],
    snapshot_store: SnapshotStore,
    resolve_thread_context: ResolveThreadContext,
) -> None:
    started_at = datetime.now(timezone.utc) - timedelta(minutes=3)
    request = _resolve_request(
        resolve_thread_context.active_thread_id,
        reason="Recover after the durable business commit.",
    )
    task_id, operator_id = _create_running_resolve_task(
        session_factory,
        resolve_thread_context,
        request,
        started_at=started_at,
    )

    committed = WorldMemoryCommitService(
        session_factory, snapshot_store
    ).commit(task_id, 1, operator_id)
    assert committed.status == "committed"
    assert committed.resolution is not None
    assert _team_revision(session_factory, resolve_thread_context.team_id) == 1
    with session_factory() as session:
        assert session.scalar(
            select(Task.status).where(Task.id == task_id)
        ) == "running"
        assert session.scalar(
            select(func.count(Event.id)).where(
                Event.task_id == task_id,
                Event.type == "thread_resolved",
            )
        ) == 1

    recovery = TaskRuntime(session_factory, snapshot_store).recover_interrupted(
        now=started_at + timedelta(seconds=61)
    )
    assert task_id in recovery.completed
    assert _team_revision(session_factory, resolve_thread_context.team_id) == 1
    with session_factory() as session:
        assert session.scalar(
            select(Task.status).where(Task.id == task_id)
        ) == "done"
        assert session.scalar(
            select(func.count(Event.id)).where(
                Event.task_id == task_id,
                Event.type == "thread_resolved",
            )
        ) == 1
        assert session.scalar(
            select(func.count(Outcome.id)).where(
                Outcome.recorded_by_task_id == task_id,
                Outcome.outcome_type == "task_execution",
            )
        ) == 1


def test_matched_signal_disposition_does_not_block_thread_resolution(
    session_factory: sessionmaker[Session],
    snapshot_store: SnapshotStore,
    resolve_thread_context: ResolveThreadContext,
) -> None:
    signal_id, triage_task_id = uuid4(), uuid4()
    thread_id = resolve_thread_context.active_thread_id
    with session_factory.begin() as session:
        session.add(
            Signal(
                id=signal_id,
                domain="rw5_resolve_thread",
                source_type="article",
                origin_url="https://example.test/matched-resolution",
                fetched_at=datetime.now(timezone.utc),
                content_hash="sha256:" + "a" * 64,
                snapshot_ref="snap://sha256/" + "a" * 64,
            )
        )
        session.add(
            Task(
                id=triage_task_id,
                team_id=resolve_thread_context.team_id,
                task_type="triage_signal",
                signal_id=signal_id,
                identity_version="triage_identity_v1",
                status="done",
                attempt_count=1,
                policy_version=1,
                objective_id=None,
                plan_id=None,
                plan_action_id=None,
                allowed_writes=[],
                budget=dict(TASK_BUDGET),
                completed_at=datetime.now(timezone.utc),
                max_attempts=3,
            )
        )
        session.flush()
        session.add(
            SignalDisposition(
                id=uuid4(),
                team_id=resolve_thread_context.team_id,
                signal_id=signal_id,
                disposition="matched",
                thread_id=thread_id,
                duplicate_of_signal_id=None,
                reason_code=None,
                decided_by_task_id=triage_task_id,
                identity_version="triage_identity_v1",
            )
        )

    result = OperatorApplicationAdapter(
        session_factory, snapshot_store
    ).operator_update(
        _principal(resolve_thread_context.team_id),
        _resolve_request(thread_id),
    )
    assert result.task_status == "done"
    assert _team_revision(session_factory, resolve_thread_context.team_id) == 1
    with session_factory() as session:
        assert session.scalar(
            select(Thread.status).where(Thread.id == thread_id)
        ) == "resolved"
        disposition = session.scalar(
            select(SignalDisposition).where(
                SignalDisposition.team_id == resolve_thread_context.team_id,
                SignalDisposition.signal_id == signal_id,
            )
        )
        assert disposition is not None
        assert disposition.disposition == "matched"
        assert disposition.thread_id == thread_id


def test_watch_test_app_can_resolve_thread_with_narrow_column_grants(
    application_session_factory: sessionmaker[Session],
    session_factory: sessionmaker[Session],
    snapshot_store: SnapshotStore,
    resolve_thread_context: ResolveThreadContext,
) -> None:
    result = OperatorApplicationAdapter(
        application_session_factory,
        snapshot_store,
    ).operator_update(
        _principal(resolve_thread_context.team_id),
        _resolve_request(resolve_thread_context.active_thread_id),
    )

    assert result.task_status == "done"
    assert result.resolved_event_id is not None
    assert _team_revision(session_factory, resolve_thread_context.team_id) == 1
    with session_factory() as session:
        thread = session.get(Thread, resolve_thread_context.active_thread_id)
        task = session.get(Task, result.task_id)
        assert thread is not None and thread.status == "resolved"
        assert task is not None and task.allowed_writes == []
        assert session.scalar(
            select(func.count(Event.id)).where(
                Event.task_id == result.task_id,
                Event.type == "thread_resolved",
            )
        ) == 1
