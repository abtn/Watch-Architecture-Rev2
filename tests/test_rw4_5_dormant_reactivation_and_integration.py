"""D6 dormant Thread reactivation, replay, and RW-4/RW-5 integration proofs."""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from uuid import UUID, uuid4

import pytest
import test_rw4_3_matcher_and_receipt as matcher_helpers
import test_rw4_3_triage_execution_and_replay as triage_runtime_helpers
from alembic import command
from alembic.config import Config
from sqlalchemy import func, select, text
from sqlalchemy.engine import Engine
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session, sessionmaker

import core.triage_finalizer as triage_finalizer
from core.context_assembly import TaskContextAssembler
from core.control_room import create_apply_decay_task
from core.database_locking import CanonicalLockCoordinator
from core.decay import bootstrap_decay_epoch, override_decay_clock_for_test
from core.decay_identity import ScheduleSlotDecayTaskRequest, format_decay_timestamp
from core.models import (
    Event,
    Hypothesis,
    Objective,
    Outcome,
    SignalDisposition,
    Task,
    Team,
    TeamPolicy,
    Thread,
)
from core.operator_application import OperatorGrant, TrustedOperatorPrincipal
from core.operator_approval import canonical_operator_identity
from core.snapshot_store import SnapshotStore
from core.task_runtime import TaskNotFinalizable, TaskRuntime
from core.triage_receipt import (
    _lock_signals,
    _select_result,
    record_triage_assessment_receipt,
)
from core.world_memory import (
    ResolveThreadRequest,
    WorldMemoryCommitService,
    build_request_event_payload,
    task_id_for_request,
)

pytestmark = pytest.mark.isolated_db

BASE_REVISION = "0026_rw5_decay_schema"
HEAD_REVISION = "0027_rw4_5_thread_reactivated_event"
REACTIVATION_EVENT_TYPE = "thread_reactivated"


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


def _revision(engine: Engine) -> str:
    with engine.connect() as connection:
        value = connection.scalar(
            text("SELECT version_num FROM public.alembic_version")
        )
    assert isinstance(value, str)
    return value


def _insert_event(
    connection,
    *,
    event_id: UUID,
    task_id: UUID,
    event_type: str,
    payload: dict[str, object],
    created_at: datetime,
) -> None:
    connection.execute(
        text(
            "INSERT INTO public.events (id, task_id, type, payload, created_at) "
            "VALUES (:id, :task_id, :type, CAST(:payload AS jsonb), :created_at)"
        ),
        {
            "id": event_id,
            "task_id": task_id,
            "type": event_type,
            "payload": json.dumps(payload),
            "created_at": created_at,
        },
    )


def test_0027_migration_round_trip_preflight_index_and_immutability(
    database_engine: Engine,
    prerequisites,
) -> None:
    task_id = prerequisites.task_id
    _migrate(database_engine, "downgrade", BASE_REVISION)
    assert _revision(database_engine) == BASE_REVISION

    now = datetime.now(timezone.utc)
    duplicate_ids = (uuid4(), uuid4())
    with database_engine.begin() as connection:
        connection.exec_driver_sql("SET LOCAL ROLE watch_owner")
        for event_id in duplicate_ids:
            _insert_event(
                connection,
                event_id=event_id,
                task_id=task_id,
                event_type=REACTIVATION_EVENT_TYPE,
                payload={"schema_version": 1},
                created_at=now,
            )

    with pytest.raises(RuntimeError, match="multiple thread_reactivated Events"):
        _migrate(database_engine, "upgrade", HEAD_REVISION)
    assert _revision(database_engine) == BASE_REVISION

    with database_engine.begin() as connection:
        connection.exec_driver_sql("SET LOCAL ROLE watch_owner")
        connection.execute(
            text("DELETE FROM public.events WHERE id IN (:first_id, :second_id)"),
            {"first_id": duplicate_ids[0], "second_id": duplicate_ids[1]},
        )
    _migrate(database_engine, "upgrade", HEAD_REVISION)
    assert _revision(database_engine) == HEAD_REVISION

    reactivation_id = uuid4()
    with database_engine.begin() as connection:
        connection.exec_driver_sql("SET LOCAL ROLE watch_owner")
        _insert_event(
            connection,
            event_id=reactivation_id,
            task_id=task_id,
            event_type=REACTIVATION_EVENT_TYPE,
            payload={"schema_version": 1},
            created_at=now,
        )

    with pytest.raises(DBAPIError) as duplicate_error:
        with database_engine.begin() as connection:
            connection.exec_driver_sql("SET LOCAL ROLE watch_owner")
            _insert_event(
                connection,
                event_id=uuid4(),
                task_id=task_id,
                event_type=REACTIVATION_EVENT_TYPE,
                payload={"schema_version": 1},
                created_at=now,
            )
    assert _sqlstate(duplicate_error.value) == "23505"

    with pytest.raises(DBAPIError) as update_error:
        with database_engine.begin() as connection:
            connection.exec_driver_sql("SET LOCAL ROLE watch_owner")
            connection.execute(
                text("UPDATE public.events SET payload = '{}'::jsonb WHERE id = :id"),
                {"id": reactivation_id},
            )
    assert _sqlstate(update_error.value) == "55000"

    with pytest.raises(DBAPIError) as delete_error:
        with database_engine.begin() as connection:
            connection.exec_driver_sql("SET LOCAL ROLE watch_owner")
            connection.execute(
                text("DELETE FROM public.events WHERE id = :id"),
                {"id": reactivation_id},
            )
    assert _sqlstate(delete_error.value) == "55000"

    ordinary_event_id = uuid4()
    with database_engine.begin() as connection:
        connection.exec_driver_sql("SET LOCAL ROLE watch_owner")
        _insert_event(
            connection,
            event_id=ordinary_event_id,
            task_id=task_id,
            event_type="ordinary_rw4_5_test_event",
            payload={"ordinary": True},
            created_at=now,
        )
        connection.execute(
            text("DELETE FROM public.events WHERE id = :id"),
            {"id": ordinary_event_id},
        )

    _migrate(database_engine, "downgrade", BASE_REVISION)
    assert _revision(database_engine) == BASE_REVISION
    _migrate(database_engine, "upgrade", HEAD_REVISION)
    assert _revision(database_engine) == HEAD_REVISION


def test_d6_selection_matrix_accepts_dormant_winner_and_preserves_thresholds() -> None:
    active_id = uuid4()
    dormant_id = uuid4()
    active = SimpleNamespace(id=active_id, status="active")
    dormant = SimpleNamespace(id=dormant_id, status="dormant")

    dormant_winner = _select_result(
        [dormant],
        [{"thread_id": str(dormant_id), "score": "0.950000"}],
    )
    assert dormant_winner == {
        "disposition": "matched",
        "thread_id": str(dormant_id),
        "duplicate_of_signal_id": None,
        "reason_code": None,
    }

    active_beats_dormant = _select_result(
        [dormant, active],
        [
            {"thread_id": str(active_id), "score": "0.960000"},
            {"thread_id": str(dormant_id), "score": "0.840000"},
        ],
    )
    assert active_beats_dormant["disposition"] == "matched"
    assert active_beats_dormant["thread_id"] == str(active_id)

    tied = _select_result(
        [dormant, active],
        [
            {"thread_id": str(active_id), "score": "0.950000"},
            {"thread_id": str(dormant_id), "score": "0.950000"},
        ],
    )
    assert tied["disposition"] == "deferred"
    assert tied["reason_code"] == "ambiguous_thread_match"

    within_margin = _select_result(
        [dormant, active],
        [
            {"thread_id": str(active_id), "score": "0.950000"},
            {"thread_id": str(dormant_id), "score": "0.910000"},
        ],
    )
    assert within_margin["disposition"] == "deferred"
    assert within_margin["reason_code"] == "ambiguous_thread_match"

    below_threshold = _select_result(
        [dormant],
        [{"thread_id": str(dormant_id), "score": "0.810000"}],
    )
    assert below_threshold["disposition"] == "deferred"
    assert below_threshold["reason_code"] == "insufficient_evidence"


def _dormant_case(
    session_factory,
    snapshot_store,
    prerequisites,
    *,
    decay_enabled: bool = False,
):
    if decay_enabled:
        with session_factory.begin() as session:
            policy = session.scalar(
                select(TeamPolicy).where(
                    TeamPolicy.team_id == prerequisites.team_id,
                    TeamPolicy.version == 1,
                )
            )
            assert policy is not None
            policy.rules = {
                **policy.rules,
                "decay": {"decay_window_seconds": 60},
            }
    task_id, signal_id, thread_id, evidence_signal_id = matcher_helpers._base_case(
        session_factory,
        snapshot_store,
        prerequisites,
        thread_status="dormant",
    )
    assert thread_id is not None
    assert evidence_signal_id is not None
    runtime = triage_runtime_helpers._prepare_runtime(
        session_factory, snapshot_store, task_id
    )
    return task_id, signal_id, thread_id, evidence_signal_id, runtime


def _active_case(session_factory, snapshot_store, prerequisites):
    task_id, signal_id, thread_id, evidence_signal_id = matcher_helpers._base_case(
        session_factory,
        snapshot_store,
        prerequisites,
        thread_status="active",
    )
    assert thread_id is not None
    assert evidence_signal_id is not None
    runtime = triage_runtime_helpers._prepare_runtime(
        session_factory, snapshot_store, task_id
    )
    return task_id, signal_id, thread_id, evidence_signal_id, runtime


def _read_triage_state(
    session_factory: sessionmaker[Session],
    task_id: UUID,
    thread_id: UUID,
) -> dict[str, object]:
    with session_factory() as session:
        task = session.get(Task, task_id)
        thread = session.get(Thread, thread_id)
        assert task is not None and thread is not None
        team = session.get(Team, task.team_id)
        hypothesis = session.scalar(
            select(Hypothesis).where(Hypothesis.thread_id == thread_id)
        )
        assert team is not None and hypothesis is not None
        reactivation = session.scalar(
            select(Event).where(
                Event.task_id == task_id,
                Event.type == REACTIVATION_EVENT_TYPE,
            )
        )
        disposition = session.scalar(
            select(SignalDisposition).where(
                SignalDisposition.decided_by_task_id == task_id
            )
        )
        outcome = session.scalar(
            select(Outcome).where(
                Outcome.recorded_by_task_id == task_id,
                Outcome.outcome_type == "task_execution",
            )
        )
        completed = session.scalar(
            select(Event).where(
                Event.task_id == task_id, Event.type == "task_completed"
            )
        )
        return {
            "task": task,
            "thread": thread,
            "team_revision": team.world_memory_revision,
            "hypothesis": hypothesis,
            "reactivation": reactivation,
            "disposition": disposition,
            "outcome": outcome,
            "completed": completed,
        }


def test_dormant_match_reactivates_atomically(
    session_factory,
    snapshot_store,
    prerequisites,
) -> None:
    task_id, signal_id, thread_id, _, runtime = _dormant_case(
        session_factory, snapshot_store, prerequisites
    )
    before = _read_triage_state(session_factory, task_id, thread_id)
    prior_revision = before["team_revision"]
    prior_updated_at = before["thread"].last_updated_at

    result = runtime.execute_triage_signal(
        task_id, expected_embedding_space_key=matcher_helpers.SPACE_KEY
    )
    assert result.status == "done"
    after = _read_triage_state(session_factory, task_id, thread_id)
    assert after["thread"].status == "active"
    assert after["thread"].last_updated_at == prior_updated_at
    assert after["team_revision"] == prior_revision + 1
    assert after["disposition"] is not None
    assert after["disposition"].disposition == "matched"
    assert after["disposition"].thread_id == thread_id
    assert after["outcome"] is not None
    assert after["completed"] is not None
    assert after["task"].status == "done"
    assert after["reactivation"] is not None
    with session_factory() as session:
        receipt_event_id = session.scalar(
            select(Event.id).where(
                Event.task_id == task_id,
                Event.type == "triage_signal_assessed",
            )
        )
    assert after["reactivation"].payload == {
        "schema_version": 1,
        "task_id": str(task_id),
        "team_id": str(prerequisites.team_id),
        "thread_id": str(thread_id),
        "signal_id": str(signal_id),
        "from_status": "dormant",
        "to_status": "active",
        "team_revision": prior_revision + 1,
        "assessment_receipt_event_id": str(receipt_event_id),
    }
    with session_factory() as session:
        assert session.scalar(
            select(func.count(Event.id)).where(
                Event.task_id == task_id,
                Event.type == REACTIVATION_EVENT_TYPE,
            )
        ) == 1
        assert session.scalar(
            select(func.count(SignalDisposition.id)).where(
                SignalDisposition.decided_by_task_id == task_id
            )
        ) == 1
        assert session.scalar(
            select(func.count(Outcome.id)).where(Outcome.recorded_by_task_id == task_id)
        ) == 1
        assert session.scalar(
            select(func.count(Event.id)).where(
                Event.task_id == task_id, Event.type == "task_completed"
            )
        ) == 1


def test_reactivation_fault_after_staging_rolls_back_entire_finalization(
    session_factory,
    snapshot_store,
    prerequisites,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    task_id, _, thread_id, _, runtime = _dormant_case(
        session_factory, snapshot_store, prerequisites
    )
    receipt = triage_runtime_helpers._receipt(session_factory, task_id)
    observation = triage_runtime_helpers._observation_from_receipt(task_id, receipt)
    before = _read_triage_state(session_factory, task_id, thread_id)
    revision_before = before["team_revision"]
    updated_at_before = before["thread"].last_updated_at
    original = triage_finalizer.finalize_triage_in_session

    def stage_then_fail(*args, **kwargs):
        original(*args, **kwargs)
        raise RuntimeError("injected_failure_after_reactivation_staging")

    monkeypatch.setattr(triage_finalizer, "finalize_triage_in_session", stage_then_fail)
    with pytest.raises(
        RuntimeError, match="injected_failure_after_reactivation_staging"
    ):
        runtime.finalize(observation)

    after = _read_triage_state(session_factory, task_id, thread_id)
    assert after["thread"].status == "dormant"
    assert after["thread"].last_updated_at == updated_at_before
    assert after["team_revision"] == revision_before
    assert after["reactivation"] is None
    assert after["disposition"] is None
    assert after["outcome"] is None
    assert after["completed"] is None
    assert after["task"].status == "running"
    with session_factory() as session:
        assert session.scalar(
            select(func.count(Event.id)).where(
                Event.task_id == task_id,
                Event.type == "triage_signal_assessed",
            )
        ) == 1


def test_active_candidate_outscores_dormant_without_reactivation(
    session_factory,
    snapshot_store,
    prerequisites,
) -> None:
    active_ingest_task_id = uuid4()
    with session_factory.begin() as session:
        session.add(
            Task(
                id=active_ingest_task_id,
                team_id=prerequisites.team_id,
                task_type="ingest_source",
                status="running",
                policy_version=1,
                allowed_writes=["Signal"],
                budget={
                    "max_tool_calls": 0,
                    "max_cost_usd": 0.0,
                    "deadline_seconds": 60,
                },
            )
        )
    active_evidence = matcher_helpers._seed_attested_signal(
        snapshot_store,
        session_factory,
        team_id=prerequisites.team_id,
        ingest_task_id=active_ingest_task_id,
        content=b"RW4-5 stronger active evidence",
        origin_url=f"https://example.test/rw4-5-active/{uuid4()}",
    )
    matcher_helpers._add_chunk(session_factory, active_evidence, (1.0, 0.0))
    active_thread_id, _, _ = matcher_helpers._add_profile(
        session_factory,
        team_id=prerequisites.team_id,
        ingest_task_id=prerequisites.task_id,
        evidence_signal=active_evidence,
        status="active",
    )
    task_id, _, dormant_thread_id, _, _ = matcher_helpers._base_case(
        session_factory,
        snapshot_store,
        prerequisites,
        thread_status="dormant",
        evidence_vector=(0.9, 0.435),
    )
    runtime = triage_runtime_helpers._prepare_runtime(
        session_factory, snapshot_store, task_id
    )
    before = _read_triage_state(session_factory, task_id, dormant_thread_id)
    revision_before = before["team_revision"]
    result = runtime.execute_triage_signal(
        task_id, expected_embedding_space_key=matcher_helpers.SPACE_KEY
    )
    assert result.status == "done"
    after = _read_triage_state(session_factory, task_id, dormant_thread_id)
    assert after["thread"].status == "dormant"
    assert after["team_revision"] == revision_before
    assert after["reactivation"] is None
    assert after["disposition"] is not None
    assert after["disposition"].thread_id == active_thread_id


def _principal(team_id: UUID, *actions: str) -> TrustedOperatorPrincipal:
    return TrustedOperatorPrincipal(
        issuer="https://host.example/identity",
        subject="rw4-5-integration-test",
        grants=frozenset(
            OperatorGrant(team_id=team_id, action=action) for action in actions
        ),
    )


def _bootstrap_epoch(
    session_factory: sessionmaker[Session],
    prerequisites,
    *,
    anchor_at: datetime | None = None,
) -> datetime:
    with session_factory.begin() as session:
        team = session.get(Team, prerequisites.team_id)
        policy = session.scalar(
            select(TeamPolicy).where(
                TeamPolicy.team_id == prerequisites.team_id,
                TeamPolicy.version == 1,
            )
        )
        hypothesis = session.scalar(select(Hypothesis).where(
            Hypothesis.team_id == prerequisites.team_id
        ))
        assert team is not None and policy is not None and hypothesis is not None
        assert policy.rules.get("decay") == {"decay_window_seconds": 60}
        created_at = hypothesis.created_at
        session.add(
            Event(
                id=uuid4(),
                task_id=prerequisites.task_id,
                type="hypothesis_created",
                payload={
                    "task_id": str(prerequisites.task_id),
                    "team_id": str(prerequisites.team_id),
                    "thread_id": str(hypothesis.thread_id),
                    "hypothesis_id": str(hypothesis.id),
                    "confidence": hypothesis.confidence,
                    "accepted_at": format_decay_timestamp(created_at),
                },
                created_at=created_at,
            )
        )
    if anchor_at is None:
        with session_factory() as session:
            anchor = session.scalar(select(func.clock_timestamp()))
        assert isinstance(anchor, datetime)
    else:
        anchor = anchor_at
    with override_decay_clock_for_test(anchor):
        with session_factory.begin() as session:
            bootstrap_decay_epoch(
                session,
                principal=_principal(prerequisites.team_id, "bootstrap_decay_epoch"),
                team_id=prerequisites.team_id,
            )
    return anchor


def _create_and_execute_decay(
    session_factory: sessionmaker[Session],
    snapshot_store: SnapshotStore,
    team_id: UUID,
    anchor_at: datetime,
) -> UUID:
    as_of = anchor_at + timedelta(seconds=60)
    request = ScheduleSlotDecayTaskRequest(
        team_id=team_id,
        schedule_slot="rw4-5-decay-window",
    )
    with override_decay_clock_for_test(as_of):
        with session_factory.begin() as session:
            created = create_apply_decay_task(
                session,
                principal=_principal(team_id, "apply_decay"),
                request=request,
                snapshot_store=snapshot_store,
            )
    assert created.task_id is not None
    with override_decay_clock_for_test(as_of):
        result = TaskRuntime(session_factory, snapshot_store).execute_apply_decay(
            created.task_id
        )
    assert result.status == "done"
    return created.task_id


def _create_resolve_thread_task(
    session_factory: sessionmaker[Session],
    snapshot_store: SnapshotStore,
    *,
    team_id: UUID,
    thread_id: UUID,
) -> None:
    request = ResolveThreadRequest(
        thread_id=thread_id,
        idempotency_key=uuid4(),
        reason="Resolve the dormant Thread in a competing Operator transaction.",
    )
    operator_id = canonical_operator_identity(
        "https://host.example/identity", "rw4-5-resolve-operator"
    )
    task_id = task_id_for_request(team_id, request.idempotency_key)
    payload = build_request_event_payload(
        task_id=task_id,
        team_id=team_id,
        policy_version=1,
        operator_id=operator_id,
        request=request,
    )
    now = datetime.now(timezone.utc)
    with session_factory.begin() as session:
        session.add(
            Task(
                id=task_id,
                team_id=team_id,
                task_type="operator_update",
                status="running",
                attempt_count=1,
                policy_version=1,
                objective_id=None,
                plan_id=None,
                plan_action_id=None,
                allowed_writes=[],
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
                created_at=now,
            )
        )
    result = WorldMemoryCommitService(session_factory, snapshot_store).commit(
        task_id, 1, operator_id
    )
    assert result.status == "committed"


def _reactivate_in_competing_transaction(
    session_factory: sessionmaker[Session],
    *,
    prerequisites,
    triage_task_id: UUID,
    thread_id: UUID,
    receipt: dict[str, object],
) -> None:
    receipt_result = record_triage_assessment_receipt(
        session_factory,
        task_id=triage_task_id,
        attempt=1,
        expected_embedding_space_key=matcher_helpers.SPACE_KEY,
    )
    assert receipt_result.event_id is not None
    competitor_task_id = uuid4()
    with session_factory.begin() as session:
        session.add(
            Task(
                id=competitor_task_id,
                team_id=prerequisites.team_id,
                task_type="operator_update",
                status="running",
                attempt_count=1,
                policy_version=1,
                objective_id=None,
                plan_id=None,
                plan_action_id=None,
                allowed_writes=[],
                budget={"max_tool_calls": 0, "max_cost_usd": 0.0},
                completed_at=None,
                max_attempts=3,
            )
        )
        session.flush()
        coordinator = CanonicalLockCoordinator(session)
        task = coordinator.lock_task(competitor_task_id)
        team = coordinator.lock_team(task.team_id)
        (thread,) = coordinator.lock_threads([thread_id])
        hypothesis_ids = list(
            session.scalars(
                select(Hypothesis.id)
                .where(Hypothesis.thread_id == thread_id)
                .order_by(Hypothesis.id)
            )
        )
        coordinator.lock_hypotheses(hypothesis_ids)
        consulted_ids = receipt.get("consulted_signal_ids")
        assert isinstance(consulted_ids, list)
        signal_ids = [UUID(str(value)) for value in consulted_ids]
        if UUID(str(receipt["signal_id"])) not in signal_ids:
            signal_ids.append(UUID(str(receipt["signal_id"])))
        _lock_signals(session, signal_ids)
        thread.status = "active"
        revision = coordinator.allocate_world_memory_revision(team.id)
        now = session.scalar(select(func.clock_timestamp()))
        assert isinstance(now, datetime)
        session.add(
            Event(
                id=uuid4(),
                task_id=competitor_task_id,
                type=REACTIVATION_EVENT_TYPE,
                payload={
                    "schema_version": 1,
                    "task_id": str(competitor_task_id),
                    "team_id": str(team.id),
                    "thread_id": str(thread.id),
                    "signal_id": str(receipt["signal_id"]),
                    "from_status": "dormant",
                    "to_status": "active",
                    "team_revision": revision,
                    "assessment_receipt_event_id": str(receipt_result.event_id),
                },
                created_at=now,
            )
        )


@pytest.mark.parametrize("status_race", ["resolved", "reactivated"])
def test_dormant_status_change_after_receipt_fails_closed(
    status_race: str,
    session_factory,
    snapshot_store,
    prerequisites,
) -> None:
    task_id, _, thread_id, _, runtime = _dormant_case(
        session_factory,
        snapshot_store,
        prerequisites,
        decay_enabled=True,
    )
    _bootstrap_epoch(session_factory, prerequisites)
    receipt = triage_runtime_helpers._receipt(session_factory, task_id)

    if status_race == "resolved":
        _create_resolve_thread_task(
            session_factory,
            snapshot_store,
            team_id=prerequisites.team_id,
            thread_id=thread_id,
        )
    else:
        _reactivate_in_competing_transaction(
            session_factory,
            prerequisites=prerequisites,
            triage_task_id=task_id,
            thread_id=thread_id,
            receipt=receipt,
        )

    result = runtime.execute_triage_signal(
        task_id, expected_embedding_space_key=matcher_helpers.SPACE_KEY
    )
    assert result.status == "failed"
    with session_factory() as session:
        task = session.get(Task, task_id)
        assert task is not None
        failure = session.scalar(
            select(Event).where(
                Event.task_id == task_id, Event.type == "task_failed"
            )
        )
        assert failure is not None
        assert failure.payload["failure_reason"] == "assessment_receipt_stale"
        assert session.scalar(
            select(func.count(SignalDisposition.id)).where(
                SignalDisposition.decided_by_task_id == task_id
            )
        ) == 0
        assert session.scalar(
            select(func.count(Event.id)).where(
                Event.task_id == task_id, Event.type == REACTIVATION_EVENT_TYPE
            )
        ) == 0
        assert session.get(Thread, thread_id).status == (
            "resolved" if status_race == "resolved" else "active"
        )



def test_decay_first_then_triage_preserves_decay_and_reactivates(
    session_factory,
    snapshot_store,
    prerequisites,
) -> None:
    task_id, _, thread_id, _, runtime = _dormant_case(
        session_factory,
        snapshot_store,
        prerequisites,
        decay_enabled=True,
    )
    anchor = _bootstrap_epoch(session_factory, prerequisites)
    before = _read_triage_state(session_factory, task_id, thread_id)
    updated_at = before["thread"].last_updated_at
    assert before["team_revision"] == 0
    triage_runtime_helpers._receipt(session_factory, task_id)

    decay_task_id = _create_and_execute_decay(
        session_factory, snapshot_store, prerequisites.team_id, anchor
    )
    decayed = _read_triage_state(session_factory, task_id, thread_id)
    assert decayed["team_revision"] == 1
    assert decayed["hypothesis"].confidence == "moderate"

    triaged = runtime.execute_triage_signal(
        task_id, expected_embedding_space_key=matcher_helpers.SPACE_KEY
    )
    assert triaged.status == "done"
    after = _read_triage_state(session_factory, task_id, thread_id)
    assert after["team_revision"] == 2
    assert after["thread"].status == "active"
    assert after["thread"].last_updated_at == updated_at
    assert after["hypothesis"].confidence == "moderate"
    assert after["reactivation"] is not None
    assert after["reactivation"].payload["team_revision"] == 2
    with session_factory() as session:
        decay_task = session.get(Task, decay_task_id)
        assert decay_task is not None and decay_task.status == "done"


def test_triage_first_then_decay_preserves_revision_order(
    session_factory,
    snapshot_store,
    prerequisites,
) -> None:
    task_id, _, thread_id, _, runtime = _dormant_case(
        session_factory,
        snapshot_store,
        prerequisites,
        decay_enabled=True,
    )
    anchor = _bootstrap_epoch(session_factory, prerequisites)
    before = _read_triage_state(session_factory, task_id, thread_id)
    updated_at = before["thread"].last_updated_at

    triaged = runtime.execute_triage_signal(
        task_id, expected_embedding_space_key=matcher_helpers.SPACE_KEY
    )
    assert triaged.status == "done"
    after_triage = _read_triage_state(session_factory, task_id, thread_id)
    assert after_triage["team_revision"] == 1
    assert after_triage["reactivation"].payload["team_revision"] == 1

    decay_task_id = _create_and_execute_decay(
        session_factory, snapshot_store, prerequisites.team_id, anchor
    )
    final = _read_triage_state(session_factory, task_id, thread_id)
    assert final["team_revision"] == 2
    assert final["thread"].status == "active"
    assert final["thread"].last_updated_at == updated_at
    assert final["hypothesis"].confidence == "moderate"
    with session_factory() as session:
        decay_task = session.get(Task, decay_task_id)
        assert decay_task is not None and decay_task.status == "done"


def test_committed_dormant_replay_succeeds_after_thread_is_resolved(
    session_factory,
    snapshot_store,
    prerequisites,
) -> None:
    task_id, _, thread_id, _, runtime = _dormant_case(
        session_factory,
        snapshot_store,
        prerequisites,
        decay_enabled=True,
    )
    _bootstrap_epoch(session_factory, prerequisites)
    result = runtime.execute_triage_signal(
        task_id, expected_embedding_space_key=matcher_helpers.SPACE_KEY
    )
    assert result.status == "done"
    first = _read_triage_state(session_factory, task_id, thread_id)
    assert first["thread"].status == "active"
    _create_resolve_thread_task(
        session_factory,
        snapshot_store,
        team_id=prerequisites.team_id,
        thread_id=thread_id,
    )
    with session_factory() as session:
        current = session.get(Thread, thread_id)
        assert current is not None and current.status == "resolved"

    replay = runtime.execute_triage_signal(task_id)
    assert replay.replayed is True
    assert replay.outcome_id == result.outcome_id
    with session_factory() as session:
        assert session.scalar(
            select(func.count(Event.id)).where(
                Event.task_id == task_id, Event.type == REACTIVATION_EVENT_TYPE
            )
        ) == 1


@pytest.mark.parametrize(
    ("mode", "thread_status", "expected_reason"),
    [
        ("missing", "dormant", "recorded_triage_reactivation_corrupt"),
        ("mismatch", "dormant", "recorded_triage_reactivation_mismatch"),
        ("duplicate", "dormant", "recorded_triage_reactivation_corrupt"),
        ("unexpected_active", "active", "recorded_triage_reactivation_corrupt"),
    ],
)
def test_reactivation_replay_corruption_fails_closed(
    mode: str,
    thread_status: str,
    expected_reason: str,
    session_factory,
    snapshot_store,
    prerequisites,
    database_engine: Engine,
) -> None:
    if thread_status == "dormant":
        task_id, _, thread_id, _, runtime = _dormant_case(
            session_factory, snapshot_store, prerequisites
        )
    else:
        task_id, _, thread_id, _, runtime = _active_case(
            session_factory, snapshot_store, prerequisites
        )
    result = runtime.execute_triage_signal(
        task_id, expected_embedding_space_key=matcher_helpers.SPACE_KEY
    )
    assert result.status == "done"
    with session_factory() as session:
        event = session.scalar(
            select(Event).where(
                Event.task_id == task_id, Event.type == REACTIVATION_EVENT_TYPE
            )
        )
    now = datetime.now(timezone.utc)
    if mode == "missing":
        assert event is not None
        with database_engine.begin() as connection:
            connection.exec_driver_sql("SET LOCAL ROLE watch_owner")
            connection.exec_driver_sql(
                "ALTER TABLE public.events "
                "DISABLE TRIGGER trg_events_rw4_thread_reactivated_immutable"
            )
            connection.execute(
                text("DELETE FROM public.events WHERE id = :id"),
                {"id": event.id},
            )
            connection.exec_driver_sql(
                "ALTER TABLE public.events "
                "ENABLE TRIGGER trg_events_rw4_thread_reactivated_immutable"
            )
    elif mode == "mismatch":
        assert event is not None
        with database_engine.begin() as connection:
            connection.exec_driver_sql("SET LOCAL ROLE watch_owner")
            connection.exec_driver_sql(
                "ALTER TABLE public.events "
                "DISABLE TRIGGER trg_events_rw4_thread_reactivated_immutable"
            )
            connection.execute(
                text(
                    "UPDATE public.events SET payload = "
                    "jsonb_set(payload, '{to_status}', '\"resolved\"'::jsonb) "
                    "WHERE id = :id"
                ),
                {"id": event.id},
            )
            connection.exec_driver_sql(
                "ALTER TABLE public.events "
                "ENABLE TRIGGER trg_events_rw4_thread_reactivated_immutable"
            )
    elif mode == "duplicate":
        assert event is not None
        with database_engine.begin() as connection:
            connection.exec_driver_sql("SET LOCAL ROLE watch_owner")
            connection.exec_driver_sql(
                "DROP INDEX public.uq_events_thread_reactivated_task"
            )
            _insert_event(
                connection,
                event_id=uuid4(),
                task_id=task_id,
                event_type=REACTIVATION_EVENT_TYPE,
                payload=dict(event.payload),
                created_at=now,
            )
    else:
        assert event is None
        with database_engine.begin() as connection:
            connection.exec_driver_sql("SET LOCAL ROLE watch_owner")
            _insert_event(
                connection,
                event_id=uuid4(),
                task_id=task_id,
                event_type=REACTIVATION_EVENT_TYPE,
                payload={"unexpected": True},
                created_at=now,
            )

    with pytest.raises(TaskNotFinalizable, match=expected_reason):
        runtime.execute_triage_signal(task_id)


def _add_strategy_task(
    session_factory: sessionmaker[Session], team_id: UUID, statement: str
) -> UUID:
    objective_id, task_id = uuid4(), uuid4()
    with session_factory.begin() as session:
        session.add(
            Objective(
                id=objective_id,
                team_id=team_id,
                statement=statement,
                status="active",
            )
        )
        session.flush()
        session.add(
            Task(
                id=task_id,
                team_id=team_id,
                task_type="propose_strategy",
                status="running",
                attempt_count=1,
                policy_version=1,
                objective_id=objective_id,
                allowed_writes=[],
                budget={
                    "max_tool_calls": 0,
                    "max_cost_usd": 0.05,
                    "deadline_seconds": 60,
                },
            )
        )
    return task_id


def test_integrated_rw4_rw5_reactivation_decay_and_world_memory_context(
    session_factory,
    snapshot_store,
    prerequisites,
) -> None:
    task_id, _, thread_id, _, runtime = _dormant_case(
        session_factory,
        snapshot_store,
        prerequisites,
        decay_enabled=True,
    )
    anchor = _bootstrap_epoch(session_factory, prerequisites)
    updated_at = _read_triage_state(session_factory, task_id, thread_id)[
        "thread"
    ].last_updated_at
    result = runtime.execute_triage_signal(
        task_id, expected_embedding_space_key=matcher_helpers.SPACE_KEY
    )
    assert result.status == "done"

    class EmptyRetriever:
        def retrieve(self, team_id: UUID, query: str) -> tuple[object, ...]:
            return ()

    assembler = TaskContextAssembler(
        session_factory, snapshot_store, EmptyRetriever()
    )
    before_task_id = _add_strategy_task(
        session_factory, prerequisites.team_id, "Use the reactivated evidence."
    )
    before = assembler.assemble(before_task_id)
    before_world = before.document["world_memory"]
    assert before_world["threads"][0]["status"] == "active"
    assert before_world["team_world_memory_revision"] == 1

    _create_and_execute_decay(
        session_factory, snapshot_store, prerequisites.team_id, anchor
    )
    replayed_before = assembler.assemble(before_task_id)
    assert replayed_before.replayed is True
    assert replayed_before.document == before.document
    assert replayed_before.content_hash == before.content_hash
    assert replayed_before.snapshot_ref == before.snapshot_ref

    fresh_task_id = _add_strategy_task(
        session_factory, prerequisites.team_id, "Use the decayed evidence."
    )
    fresh = assembler.assemble(fresh_task_id)
    world = fresh.document["world_memory"]
    assert world["team_world_memory_revision"] == 2
    assert world["threads"][0]["status"] == "active"
    hypothesis = world["threads"][0]["hypotheses"][0]
    assert hypothesis["confidence"] == "moderate"
    assert hypothesis["evidence_links"]
    assert hypothesis["evidence_links"][0]["snapshot_ref"]
    assert hypothesis["evidence_links"][0]["snapshot_hash"]
    with session_factory() as session:
        thread = session.get(Thread, thread_id)
        assert thread is not None
        assert thread.status == "active"
        assert thread.last_updated_at == updated_at
