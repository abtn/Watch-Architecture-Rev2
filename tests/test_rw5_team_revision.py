"""RW-5 Team revision allocator and writer-compatibility proofs."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from queue import Queue
from threading import Thread as PyThread
from time import monotonic, sleep
from types import SimpleNamespace
from typing import Iterator, Literal
from uuid import UUID, uuid4

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import delete, select, text
from sqlalchemy import event as sqlalchemy_event
from sqlalchemy.engine import Engine
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session, sessionmaker

import core.world_memory as world_memory_module
from core.database_locking import CanonicalLockCoordinator, LockOrderViolation
from core.models import Event, Hypothesis, Outcome, Task, Team, TeamPolicy, Thread
from core.operator_approval import canonical_operator_identity
from core.snapshot_store import SnapshotStore
from core.task_runtime import TaskRuntime
from core.world_memory import (
    HypothesisCreateProposal,
    ModelUpdateThreadEnvelope,
    OperatorUpdateRequest,
    WorldMemoryCommitService,
    build_request_event_payload,
    task_id_for_request,
)


def _alembic_config(connection) -> Config:
    config = Config(str(Path(__file__).resolve().parents[1] / "alembic.ini"))
    config.attributes["connection"] = connection
    return config


def _migrate(engine: Engine, operation: str, revision: str) -> None:
    with engine.begin() as connection:
        connection.exec_driver_sql("SET LOCAL ROLE watch_owner")
        config = _alembic_config(connection)
        if operation == "upgrade":
            command.upgrade(config, revision)
        elif operation == "downgrade":
            command.downgrade(config, revision)
        else:
            raise ValueError("unsupported_alembic_operation")


def _sqlstate(error: DBAPIError) -> str | None:
    return getattr(error.orig, "sqlstate", None) or getattr(
        error.orig, "pgcode", None
    )


def _has_team_revision_column(engine: Engine) -> bool:
    with engine.connect() as connection:
        return bool(
            connection.scalar(
                text(
                    "SELECT EXISTS ("
                    "SELECT 1 FROM information_schema.columns "
                    "WHERE table_schema = 'public' AND table_name = 'teams' "
                    "AND column_name = 'world_memory_revision')"
                )
            )
        )


def _current_alembic_revision(engine: Engine) -> str:
    with engine.connect() as connection:
        revision = connection.scalar(
            text("SELECT version_num FROM public.alembic_version")
        )
    assert revision is not None
    return revision


@pytest.mark.isolated_db
def test_0024_team_revision_upgrade_downgrade_and_nonnegative_check(
    database_engine: Engine,
) -> None:
    _migrate(database_engine, "downgrade", "0023_rw4_knowledge_chunk_signal_guard")
    assert not _has_team_revision_column(database_engine)

    _migrate(database_engine, "upgrade", "0024_rw5_team_revision")
    assert _has_team_revision_column(database_engine)

    with pytest.raises(DBAPIError) as error:
        with database_engine.begin() as connection:
            connection.execute(
                text(
                    "INSERT INTO public.teams "
                    "(id, domain, status, world_memory_revision) "
                    "VALUES (:id, :domain, :status, -1)"
                ),
                {
                    "id": uuid4(),
                    "domain": "rw5_revision_constraint",
                    "status": "active",
                },
            )
    assert _sqlstate(error.value) == "23514"

    _migrate(database_engine, "downgrade", "0023_rw4_knowledge_chunk_signal_guard")
    assert not _has_team_revision_column(database_engine)


@pytest.mark.isolated_db
@pytest.mark.parametrize(
    ("operation", "starting_revision", "target_revision", "column_remains"),
    [
        (
            "upgrade",
            "0023_rw4_knowledge_chunk_signal_guard",
            "0024_rw5_team_revision",
            False,
        ),
        (
            "downgrade",
            "0024_rw5_team_revision",
            "0023_rw4_knowledge_chunk_signal_guard",
            True,
        ),
    ],
)
def test_0024_team_revision_nowait_lock_conflict(
    database_engine: Engine,
    operation: str,
    starting_revision: str,
    target_revision: str,
    column_remains: bool,
) -> None:
    # Isolated databases are cloned from the current migration head, not
    # from the historical revision this test case is intended to exercise.
    # Move to that exact starting point before acquiring the deliberate lock.
    _migrate(database_engine, "downgrade", starting_revision)
    assert _current_alembic_revision(database_engine) == starting_revision
    assert _has_team_revision_column(database_engine) is column_remains

    blocker = database_engine.connect()
    transaction = blocker.begin()
    try:
        blocker.execute(text("LOCK TABLE public.teams IN ACCESS SHARE MODE"))
        with pytest.raises(DBAPIError) as error:
            _migrate(database_engine, operation, target_revision)
        assert _sqlstate(error.value) == "55P03"
        assert _has_team_revision_column(database_engine) is column_remains
    finally:
        if transaction.is_active:
            transaction.rollback()
        blocker.close()


@dataclass(frozen=True)
class RW5TeamContext:
    team_id: UUID
    policy_id: UUID
    thread_id: UUID


@pytest.fixture
def rw5_team(
    session_factory: sessionmaker[Session],
) -> Iterator[RW5TeamContext]:
    team_id, policy_id, thread_id = (uuid4() for _ in range(3))
    context = RW5TeamContext(team_id, policy_id, thread_id)
    with session_factory.begin() as session:
        session.add(
            Team(
                id=team_id,
                domain="rw5_revision_test",
                status="active",
            )
        )
        session.flush()
        session.add(
            TeamPolicy(
                id=policy_id,
                team_id=team_id,
                version=1,
                rules={},
            )
        )
        session.add(
            Thread(
                id=thread_id,
                team_id=team_id,
                domain="rw5_revision_test",
                title="Revision target",
                status="active",
            )
        )
    try:
        yield context
    finally:
        with session_factory.begin() as session:
            task_ids = select(Task.id).where(Task.team_id == team_id)
            session.execute(delete(Event).where(Event.task_id.in_(task_ids)))
            session.execute(
                delete(Outcome).where(Outcome.recorded_by_task_id.in_(task_ids))
            )
            session.execute(
                delete(Hypothesis).where(Hypothesis.team_id == team_id)
            )
            session.execute(delete(Thread).where(Thread.team_id == team_id))
            session.execute(delete(Task).where(Task.team_id == team_id))
            session.execute(
                delete(TeamPolicy).where(TeamPolicy.team_id == team_id)
            )
            session.execute(delete(Team).where(Team.id == team_id))


def _create_operator_task(
    session_factory: sessionmaker[Session],
    context: RW5TeamContext,
    *,
    confidence: Literal["low", "moderate", "high"] = "low",
    status: str = "running",
    attempt_count: int = 1,
    proposal_count: int = 1,
) -> tuple[UUID, OperatorUpdateRequest, str]:
    operator_id = canonical_operator_identity(
        "https://host.example/identity",
        "operator-rw5-revision",
    )
    request = OperatorUpdateRequest(
        thread_id=context.thread_id,
        idempotency_key=uuid4(),
        proposals=[
            HypothesisCreateProposal(
                kind="hypothesis_create",
                key=f"create-revision-hypothesis-{index}",
                hypothesis_id=uuid4(),
                statement=(
                    "A committed proposal advances the Team revision "
                    f"(proposal {index})."
                ),
                confidence=confidence,
            )
            for index in range(proposal_count)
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
                status=status,
                attempt_count=attempt_count,
                policy_version=1,
                objective_id=None,
                plan_id=None,
                plan_action_id=None,
                allowed_writes=[
                    "EvidenceLink",
                    "Hypothesis",
                    "ConfidenceChange",
                ],
                budget={"max_tool_calls": 0, "max_cost_usd": 0.0},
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
    return task_id, request, operator_id


def _team_revision(
    session_factory: sessionmaker[Session],
    team_id: UUID,
) -> int:
    with session_factory() as session:
        value = session.scalar(
            select(Team.world_memory_revision).where(Team.id == team_id)
        )
    assert value is not None
    return value


def test_revision_allocator_requires_locked_team_and_allocates_once(
    session_factory: sessionmaker[Session],
    rw5_team: RW5TeamContext,
) -> None:
    with session_factory.begin() as session:
        coordinator = CanonicalLockCoordinator(session)
        with pytest.raises(LockOrderViolation):
            coordinator.allocate_world_memory_revision(rw5_team.team_id)

        coordinator.lock_team(rw5_team.team_id)
        assert coordinator.allocate_world_memory_revision(rw5_team.team_id) == 1
        with pytest.raises(LockOrderViolation):
            coordinator.allocate_world_memory_revision(rw5_team.team_id)

    assert _team_revision(session_factory, rw5_team.team_id) == 1


def test_operator_update_commit_allocates_once_and_replay_does_not_increment(
    session_factory: sessionmaker[Session],
    snapshot_store: SnapshotStore,
    rw5_team: RW5TeamContext,
) -> None:
    task_id, _, operator_id = _create_operator_task(
        session_factory, rw5_team, proposal_count=2
    )
    service = WorldMemoryCommitService(session_factory, snapshot_store)

    result = service.commit(task_id, 1, operator_id)
    replay = service.commit(task_id, 1, operator_id)

    assert result.status == "committed"
    assert result.committed_count == 2
    assert replay.replayed
    assert _team_revision(session_factory, rw5_team.team_id) == 1


def test_all_rejected_operator_update_does_not_allocate_revision(
    session_factory: sessionmaker[Session],
    snapshot_store: SnapshotStore,
    rw5_team: RW5TeamContext,
) -> None:
    task_id, _, operator_id = _create_operator_task(
        session_factory,
        rw5_team,
        confidence="moderate",
    )
    result = WorldMemoryCommitService(
        session_factory, snapshot_store
    ).commit(task_id, 1, operator_id)

    assert result.status == "rejected"
    assert result.committed_count == 0
    assert _team_revision(session_factory, rw5_team.team_id) == 0


def test_operator_update_rollback_does_not_persist_revision(
    session_factory: sessionmaker[Session],
    snapshot_store: SnapshotStore,
    rw5_team: RW5TeamContext,
) -> None:
    task_id, _, operator_id = _create_operator_task(session_factory, rw5_team)

    def fail_revision_flush(session, flush_context, instances) -> None:
        if any(
            isinstance(item, Team) and item.world_memory_revision == 1
            for item in session.dirty
        ):
            raise RuntimeError("injected_revision_flush_failure")

    sqlalchemy_event.listen(Session, "before_flush", fail_revision_flush)
    try:
        with pytest.raises(RuntimeError, match="injected_revision_flush_failure"):
            WorldMemoryCommitService(
                session_factory, snapshot_store
            ).commit(task_id, 1, operator_id)
    finally:
        sqlalchemy_event.remove(Session, "before_flush", fail_revision_flush)

    assert _team_revision(session_factory, rw5_team.team_id) == 0
    with session_factory() as session:
        assert session.scalar(
            select(Hypothesis.id).where(
                Hypothesis.team_id == rw5_team.team_id
            )
        ) is None


def test_operator_update_recovery_does_not_repeat_revision_allocation(
    session_factory: sessionmaker[Session],
    snapshot_store: SnapshotStore,
    rw5_team: RW5TeamContext,
) -> None:
    task_id, _, operator_id = _create_operator_task(
        session_factory,
        rw5_team,
        status="pending",
        attempt_count=0,
    )
    runtime = TaskRuntime(session_factory, snapshot_store)
    admission = runtime.admit(task_id)
    commit = WorldMemoryCommitService(
        session_factory, snapshot_store
    ).commit(task_id, admission.attempt_count, operator_id)

    with session_factory() as session:
        started_at = session.scalar(
            select(Event.created_at).where(
                Event.task_id == task_id,
                Event.type == "task_started",
            )
        )
    assert started_at is not None
    recovered = runtime._recover_candidate(
        SimpleNamespace(task_id=task_id, attempt=admission.attempt_count),
        started_at + timedelta(seconds=61),
    )

    assert commit.status == "committed"
    assert recovered == "completed"
    assert _team_revision(session_factory, rw5_team.team_id) == 1
    with session_factory() as session:
        assert len(
            list(
                session.scalars(
                    select(Hypothesis).where(
                        Hypothesis.team_id == rw5_team.team_id
                    )
                )
            )
        ) == 1


def test_update_thread_model_commit_allocates_one_team_revision(
    session_factory: sessionmaker[Session],
    snapshot_store: SnapshotStore,
    rw5_team: RW5TeamContext,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    task_id = uuid4()
    proposal = HypothesisCreateProposal(
        kind="hypothesis_create",
        key="model-create",
        hypothesis_id=uuid4(),
        statement="A model-worker mutation advances the Team revision.",
    )
    envelope = ModelUpdateThreadEnvelope(
        task_id=task_id,
        team_id=rw5_team.team_id,
        thread_id=rw5_team.thread_id,
        attempt=1,
        policy_version=1,
        request_event_id=uuid4(),
        receipt_event_id=uuid4(),
        proposal_event_id=uuid4(),
        charge_id=uuid4(),
        context_event_id=uuid4(),
        context_snapshot_ref="snap://rw5/model-context",
        context_content_hash="sha256:" + "a" * 64,
        proposal_fingerprint="sha256:" + "b" * 64,
        proposals=(proposal,),
    )
    commit_context = world_memory_module._ProposalCommitContext(
        thread_id=rw5_team.thread_id,
        proposals=(proposal,),
        request_fingerprint=envelope.proposal_fingerprint,
        model_envelope=envelope,
    )
    monkeypatch.setattr(
        world_memory_module,
        "validate_model_update_thread_envelope",
        lambda *_args, **_kwargs: commit_context,
    )
    with session_factory.begin() as session:
        session.add(
            Task(
                id=task_id,
                team_id=rw5_team.team_id,
                task_type="update_thread",
                status="running",
                attempt_count=1,
                policy_version=1,
                objective_id=None,
                plan_id=None,
                plan_action_id=None,
                allowed_writes=[
                    "EvidenceLink",
                    "Hypothesis",
                    "ConfidenceChange",
                ],
                budget={"max_tool_calls": 0, "max_cost_usd": 0.0},
                completed_at=None,
                max_attempts=3,
            )
        )
        session.flush()
        locked_task = CanonicalLockCoordinator(session).lock_task(task_id)
        result = WorldMemoryCommitService(
            session_factory, snapshot_store
        ).commit_model_in_session(session, locked_task, 1, envelope)

    assert result.status == "committed"
    assert result.committed_count == 1
    assert _team_revision(session_factory, rw5_team.team_id) == 1


def test_team_revision_allocations_serialize_under_read_committed(
    session_factory: sessionmaker[Session],
    rw5_team: RW5TeamContext,
) -> None:
    started: Queue[int] = Queue()
    results: Queue[object] = Queue()

    def allocate_second() -> None:
        try:
            with session_factory.begin() as session:
                assert session.scalar(text("SHOW transaction_isolation")) == (
                    "read committed"
                )
                pid = session.scalar(text("SELECT pg_backend_pid()"))
                assert pid is not None
                started.put(pid)
                coordinator = CanonicalLockCoordinator(session)
                coordinator.lock_team(rw5_team.team_id)
                results.put(
                    coordinator.allocate_world_memory_revision(rw5_team.team_id)
                )
        except BaseException as error:
            results.put(error)

    with session_factory() as first:
        first_transaction = first.begin()
        worker = PyThread(target=allocate_second, daemon=True)
        try:
            assert first.scalar(text("SHOW transaction_isolation")) == "read committed"
            blocker_pid = first.scalar(text("SELECT pg_backend_pid()"))
            assert blocker_pid is not None
            coordinator = CanonicalLockCoordinator(first)
            coordinator.lock_team(rw5_team.team_id)
            assert coordinator.allocate_world_memory_revision(rw5_team.team_id) == 1

            worker.start()
            waiter_pid = started.get(timeout=5)
            deadline = monotonic() + 8
            blocking_pids: list[int] = []
            while monotonic() < deadline:
                with session_factory() as monitor:
                    blocking_pids = list(
                        monitor.scalar(
                            text("SELECT pg_blocking_pids(:pid)"),
                            {"pid": waiter_pid},
                        )
                        or []
                    )
                if blocker_pid in blocking_pids:
                    break
                sleep(0.01)
            assert blocker_pid in blocking_pids
            first_transaction.commit()
            worker.join(timeout=10)
            assert not worker.is_alive()
            second_result = results.get(timeout=3)
            if isinstance(second_result, BaseException):
                raise second_result
            assert second_result == 2
        finally:
            if first_transaction.is_active:
                first_transaction.rollback()
            if worker.is_alive():
                worker.join(timeout=10)

    assert _team_revision(session_factory, rw5_team.team_id) == 2


@pytest.mark.isolated_db
def test_watch_test_app_can_allocate_revision_but_not_update_protected_team_fields(
    session_factory: sessionmaker[Session],
    application_session_factory: sessionmaker[Session],
    snapshot_store: SnapshotStore,
    rw5_team: RW5TeamContext,
) -> None:
    task_id, _, operator_id = _create_operator_task(session_factory, rw5_team)
    result = WorldMemoryCommitService(
        application_session_factory, snapshot_store
    ).commit(task_id, 1, operator_id)

    assert result.status == "committed"
    assert _team_revision(session_factory, rw5_team.team_id) == 1

    denied_updates = (
        (
            "UPDATE public.teams SET domain = 'forbidden' WHERE id = :team_id",
            {"team_id": rw5_team.team_id},
        ),
        (
            "UPDATE public.teams SET status = 'inactive' WHERE id = :team_id",
            {"team_id": rw5_team.team_id},
        ),
        (
            "UPDATE public.threads SET domain = 'forbidden' WHERE id = :thread_id",
            {"thread_id": rw5_team.thread_id},
        ),
    )
    for statement, params in denied_updates:
        with pytest.raises(DBAPIError):
            with application_session_factory.begin() as session:
                session.execute(text(statement), params)
