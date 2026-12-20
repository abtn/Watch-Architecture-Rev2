"""PostgreSQL integration proofs for TaskDispatcher triage and decay dispatch."""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Mapping
from uuid import UUID, uuid4

import pytest
import test_rw4_3_matcher_and_receipt as matcher_helpers
import test_rw5_decay_execution_and_races as decay_helpers
from conftest import make_proposal
from sqlalchemy import func, select
from sqlalchemy.orm import Session, sessionmaker

from core.control_room import create_triage_signal_task
from core.decay import rebase_decay_epoch_clock
from core.decay_scheduler import DecayScheduleConfig, run_decay_schedule_tick
from core.dispatcher import TaskDispatcher, TaskNotDispatchable
from core.ingestion import (
    IngestionProposal,
    IngestionResult,
    IngestionService,
)
from core.models import (
    ConfidenceChange,
    Event,
    Hypothesis,
    Objective,
    Outcome,
    Plan,
    PlanAction,
    Signal,
    SignalDisposition,
    Task,
    Team,
    TeamPolicy,
)
from core.operator_application import (
    OperatorGrant,
    TrustedOperatorPrincipal,
)
from core.snapshot_store import SnapshotStore
from core.source_fetch import SourceFetchRequest, SourceFetchResult
from core.task_runtime import TaskNotFound
from core.triage_creation import TriageSignalTaskRequest

pytestmark = pytest.mark.isolated_db

_TASK_BUDGET = {
    "max_tool_calls": 0,
    "max_cost_usd": 0.0,
    "deadline_seconds": 60,
}
class NeverFetch:
    def __init__(self) -> None:
        self.calls = 0

    def fetch(self, request: SourceFetchRequest) -> SourceFetchResult:
        self.calls += 1
        raise AssertionError("non-ingest dispatch must not call Fetcher.fetch")


class NeverIngest(IngestionService):
    def __init__(self) -> None:
        self.calls = 0

    def ingest(self, proposal: IngestionProposal) -> IngestionResult:
        self.calls += 1
        raise AssertionError(
            "non-ingest dispatch must not call IngestionService.ingest"
        )


def _dispatcher(
    session_factory: sessionmaker[Session],
    snapshot_store: SnapshotStore,
    *,
    triage_expected_embedding_space_key: str | None = None,
    triage_explanation_builder: Callable[[Mapping[str, Any]], str] | None = None,
) -> tuple[TaskDispatcher, NeverFetch, NeverIngest]:
    fetcher = NeverFetch()
    ingestion = NeverIngest()
    dispatcher = TaskDispatcher(
        session_factory,
        snapshot_store,
        fetcher,
        ingestion=ingestion,
        triage_expected_embedding_space_key=(
            triage_expected_embedding_space_key
        ),
        triage_explanation_builder=triage_explanation_builder,
    )
    return dispatcher, fetcher, ingestion


def _triage_principal(team_id: UUID) -> TrustedOperatorPrincipal:
    return TrustedOperatorPrincipal(
        issuer="https://host.example/identity",
        subject="dispatcher-triage-test",
        grants=frozenset(
            {OperatorGrant(team_id=team_id, action="triage_signal")}
        ),
    )


def _create_triage_task(
    session_factory: sessionmaker[Session],
    snapshot_store: SnapshotStore,
    prerequisites: Any,
    *,
    content: bytes = b"dispatcher triage incoming signal",
) -> tuple[UUID, UUID]:
    ingestion = IngestionService(session_factory, snapshot_store).ingest(
        make_proposal(prerequisites, content=content)
    )
    with session_factory() as session:
        signal = session.get(Signal, ingestion.signal_id)
        assert signal is not None
    matcher_helpers._add_chunk(session_factory, signal, (1.0, 0.0))

    with session_factory.begin() as session:
        created = create_triage_signal_task(
            session,
            principal=_triage_principal(prerequisites.team_id),
            request=TriageSignalTaskRequest(signal_id=signal.id),
            matching_pins=matcher_helpers.PINS,
        )
    assert created.task_id is not None
    return created.task_id, signal.id


def _create_scheduled_decay_task(
    session_factory: sessionmaker[Session],
    snapshot_store: SnapshotStore,
    *,
    confidence: str = "high",
) -> tuple[decay_helpers.Context, UUID]:
    context = decay_helpers._seed(
        session_factory, snapshot_store, confidence=confidence
    )
    decay_helpers._bootstrap(session_factory, context)
    principal = decay_helpers._principal(context.team_id, "apply_decay")
    report = run_decay_schedule_tick(
        session_factory,
        snapshot_store,
        DecayScheduleConfig(),
        {context.team_id: principal},
    )
    team_result = next(
        item for item in report.team_results if item.team_id == context.team_id
    )
    assert team_result.outcome == "created"
    assert team_result.task_id is not None
    with session_factory() as session:
        task = session.get(Task, team_result.task_id)
        assert task is not None and task.status == "pending"
    return context, team_result.task_id


def _insert_ingest_task(
    session_factory: sessionmaker[Session],
) -> tuple[UUID, UUID]:
    team_id, policy_id, objective_id, owner_id, plan_id, action_id, task_id = (
        uuid4() for _ in range(7)
    )
    origin_url = f"https://news.example.test/dispatcher/{uuid4()}"
    source_type = "rss"
    owner_event_id = uuid4()
    now = datetime.now(timezone.utc)
    with session_factory.begin() as session:
        session.add(
            Team(id=team_id, domain=f"dispatcher-ingest-{team_id}", status="active")
        )
        session.flush()
        session.add(
            TeamPolicy(
                id=policy_id,
                team_id=team_id,
                version=1,
                rules={
                    "sources": [
                        {"origin_url": origin_url, "source_type": source_type}
                    ]
                },
            )
        )
        session.add(
            Objective(
                id=objective_id,
                team_id=team_id,
                statement="Dispatch configured source",
                status="active",
            )
        )
        session.flush()
        session.add(
            Task(
                id=owner_id,
                team_id=team_id,
                objective_id=objective_id,
                task_type="create_plan",
                status="running",
                policy_version=1,
                allowed_writes=["Plan"],
                budget=dict(_TASK_BUDGET),
            )
        )
        session.flush()
        session.add(
            Event(
                id=owner_event_id,
                task_id=owner_id,
                type="plan_created",
                payload={},
                created_at=now,
            )
        )
        session.flush()
        session.add(
            Plan(
                id=plan_id,
                team_id=team_id,
                objective_id=objective_id,
                created_by_task_id=owner_id,
                accepted_event_id=owner_event_id,
                proposal_hash="dispatcher-test",
                assessment_basis={},
                assessment_created_at="dispatcher-test",
                budget={},
                completion_condition="configured_source_ingested",
            )
        )
        session.flush()
        session.add(
            PlanAction(
                plan_id=plan_id,
                action_id=action_id,
                action={
                    "id": str(action_id),
                    "purpose": "poll a configured source",
                    "prerequisites": [],
                    "task_type": "ingest_source",
                    "origin_url": origin_url,
                    "source_type": source_type,
                    "tools": [],
                },
            )
        )
        session.flush()
        session.add(
            Task(
                id=task_id,
                team_id=team_id,
                objective_id=objective_id,
                plan_id=plan_id,
                plan_action_id=action_id,
                task_type="ingest_source",
                status="pending",
                policy_version=1,
                allowed_writes=["Signal"],
                budget=dict(_TASK_BUDGET),
                max_attempts=3,
            )
        )
    return team_id, task_id


def _deactivate_team_for_task(
    session_factory: sessionmaker[Session],
    team_id: UUID,
) -> None:
    with session_factory.begin() as session:
        team = session.get(Team, team_id)
        assert team is not None
        team.status = "inactive"


def _insert_unsupported_task(
    session_factory: sessionmaker[Session], team_id: UUID
) -> UUID:
    task_id = uuid4()
    with session_factory.begin() as session:
        session.add(
            Task(
                id=task_id,
                team_id=team_id,
                task_type="propose_strategy",
                status="pending",
                attempt_count=0,
                policy_version=1,
                objective_id=None,
                plan_id=None,
                plan_action_id=None,
                allowed_writes=[],
                budget=dict(_TASK_BUDGET),
                completed_at=None,
                max_attempts=3,
                created_at=datetime.now(timezone.utc) - timedelta(days=2),
            )
        )
    return task_id


def _task(
    session_factory: sessionmaker[Session], task_id: UUID
) -> Task:
    with session_factory() as session:
        value = session.get(Task, task_id)
        assert value is not None
        return value


def _task_counts(
    session_factory: sessionmaker[Session], task_id: UUID
) -> tuple[int, int, int]:
    with session_factory() as session:
        event_count = session.scalar(
            select(func.count()).select_from(Event).where(Event.task_id == task_id)
        )
        confidence_count = session.scalar(
            select(func.count())
            .select_from(ConfidenceChange)
            .where(ConfidenceChange.created_by_task_id == task_id)
        )
        disposition_count = session.scalar(
            select(func.count())
            .select_from(SignalDisposition)
            .where(SignalDisposition.decided_by_task_id == task_id)
        )
    return int(event_count or 0), int(confidence_count or 0), int(
        disposition_count or 0
    )


def test_find_eligible_task_orders_supported_types_and_skips_inactive_team(
    session_factory: sessionmaker[Session],
    snapshot_store: SnapshotStore,
    prerequisites: Any,
) -> None:
    inactive_context, inactive_task_id = _create_scheduled_decay_task(
        session_factory, snapshot_store
    )
    _deactivate_team_for_task(session_factory, inactive_context.team_id)
    ingest_team_id, ingest_task_id = _insert_ingest_task(session_factory)
    _insert_unsupported_task(session_factory, ingest_team_id)
    triage_task_id, _ = _create_triage_task(
        session_factory, snapshot_store, prerequisites
    )
    decay_context, decay_task_id = _create_scheduled_decay_task(
        session_factory, snapshot_store
    )

    dispatcher, _, _ = _dispatcher(session_factory, snapshot_store)
    assert dispatcher.find_eligible_task() == ingest_task_id

    dispatcher.runtime.admit(ingest_task_id)
    assert dispatcher.find_eligible_task() == triage_task_id

    dispatcher.runtime.admit(triage_task_id)
    assert dispatcher.find_eligible_task() == decay_task_id

    dispatcher.runtime.admit(decay_task_id)
    assert dispatcher.find_eligible_task() is None
    assert _task(session_factory, decay_task_id).status == "running"
    assert decay_context.team_id != ingest_team_id
    assert _task(session_factory, inactive_task_id).status == "pending"


def test_rw5p_scheduled_apply_decay_dispatches_and_replays_without_duplicates(
    session_factory: sessionmaker[Session],
    snapshot_store: SnapshotStore,
) -> None:
    context, task_id = _create_scheduled_decay_task(
        session_factory, snapshot_store, confidence="high"
    )
    dispatcher, fetcher, ingestion = _dispatcher(
        session_factory, snapshot_store
    )
    assert dispatcher.find_eligible_task() == task_id

    result = dispatcher.dispatch(task_id)
    assert result.status == "done"
    assert result.result_category == "success_decay_applied"
    assert result.signal_id is None
    assert result.outcome_id is not None
    assert result.attempt == 1
    assert fetcher.calls == 0
    assert ingestion.calls == 0

    with session_factory() as session:
        hypothesis = session.get(Hypothesis, context.hypothesis_ids[0])
        outcome = session.scalar(
            select(Outcome).where(
                Outcome.recorded_by_task_id == task_id,
                Outcome.outcome_type == "task_execution",
            )
        )
        assert hypothesis is not None and hypothesis.confidence != "high"
        assert outcome is not None and outcome.id == result.outcome_id
    counts_before = _task_counts(session_factory, task_id)
    assert counts_before[1] > 0

    replay = dispatcher.dispatch(task_id)
    assert replay.status == "done"
    assert replay.result_category == "success_decay_applied"
    assert replay.outcome_id == result.outcome_id
    assert _task_counts(session_factory, task_id) == counts_before
    assert fetcher.calls == 0
    assert ingestion.calls == 0


def test_apply_decay_terminal_stop_maps_to_stopped_dispatch_result(
    session_factory: sessionmaker[Session],
    snapshot_store: SnapshotStore,
) -> None:
    context, task_id = _create_scheduled_decay_task(
        session_factory, snapshot_store, confidence="high"
    )
    with session_factory.begin() as session:
        rebase_decay_epoch_clock(
            session,
            principal=decay_helpers._principal(
                context.team_id, "rebase_decay_epoch_clock"
            ),
            team_id=context.team_id,
            reason="dispatcher stop-path test",
        )

    dispatcher, fetcher, ingestion = _dispatcher(
        session_factory, snapshot_store
    )
    result = dispatcher.dispatch(task_id)
    assert result.status == "stopped"
    assert result.result_category == "terminal_stopped"
    assert result.signal_id is None
    assert result.outcome_id is not None
    assert fetcher.calls == 0
    assert ingestion.calls == 0


def test_triage_signal_dispatch_uses_runtime_and_replays_without_duplicates(
    session_factory: sessionmaker[Session],
    snapshot_store: SnapshotStore,
    prerequisites: Any,
) -> None:
    task_id, signal_id = _create_triage_task(
        session_factory, snapshot_store, prerequisites
    )
    builder_payloads: list[Mapping[str, Any]] = []

    def explanation_builder(payload: Mapping[str, Any]) -> str:
        builder_payloads.append(payload)
        return "Dispatcher supplied explanation."

    dispatcher, fetcher, ingestion = _dispatcher(
        session_factory,
        snapshot_store,
        triage_expected_embedding_space_key=matcher_helpers.SPACE_KEY,
        triage_explanation_builder=explanation_builder,
    )
    result = dispatcher.dispatch(task_id)
    assert result.status == "done"
    assert result.result_category == "success_signal_triaged"
    assert result.signal_id == signal_id
    assert result.outcome_id is not None
    assert result.attempt == 1
    assert len(builder_payloads) == 1
    assert fetcher.calls == 0
    assert ingestion.calls == 0

    with session_factory() as session:
        outcome = session.scalar(
            select(Outcome).where(
                Outcome.recorded_by_task_id == task_id,
                Outcome.outcome_type == "task_execution",
            )
        )
        disposition = session.scalar(
            select(SignalDisposition).where(
                SignalDisposition.decided_by_task_id == task_id
            )
        )
        assert outcome is not None and disposition is not None
        assert outcome.id == result.outcome_id
        assert outcome.observation_snapshot_ref is not None
        snapshot = json.loads(
            snapshot_store.read(outcome.observation_snapshot_ref).decode("utf-8")
        )
    assert snapshot["signal_triage"]["explanation"] == (
        "Dispatcher supplied explanation."
    )
    counts_before = _task_counts(session_factory, task_id)
    assert counts_before[2] == 1

    replay = dispatcher.dispatch(task_id)
    assert replay.status == "done"
    assert replay.result_category == "success_signal_triaged"
    assert replay.signal_id == signal_id
    assert replay.outcome_id == result.outcome_id
    assert _task_counts(session_factory, task_id) == counts_before
    assert len(builder_payloads) == 1
    assert fetcher.calls == 0
    assert ingestion.calls == 0


@pytest.mark.parametrize(
    ("failure_mode", "expected_failure_reason"),
    [
        ("pins_superseded", "matching_pins_superseded"),
        ("receipt_stale", "assessment_receipt_stale"),
    ],
)
def test_triage_superseded_or_stale_failure_maps_to_terminal_dispatch_result(
    session_factory: sessionmaker[Session],
    snapshot_store: SnapshotStore,
    prerequisites: Any,
    failure_mode: str,
    expected_failure_reason: str,
) -> None:
    task_id, signal_id = _create_triage_task(
        session_factory, snapshot_store, prerequisites,
        content=f"dispatcher triage failure {failure_mode}".encode(),
    )

    def stale_builder(_payload: Mapping[str, Any]) -> str:
        with session_factory.begin() as session:
            current = session.scalar(
                select(TeamPolicy)
                .where(TeamPolicy.team_id == prerequisites.team_id)
                .order_by(TeamPolicy.version.desc())
                .limit(1)
            )
            assert current is not None
            session.add(
                TeamPolicy(
                    id=uuid4(),
                    team_id=prerequisites.team_id,
                    version=current.version + 1,
                    rules=dict(current.rules),
                )
            )
        return "This assessment must be rejected as stale."

    dispatcher, fetcher, ingestion = _dispatcher(
        session_factory,
        snapshot_store,
        triage_expected_embedding_space_key=(
            "intentionally-wrong-space"
            if failure_mode == "pins_superseded"
            else matcher_helpers.SPACE_KEY
        ),
        triage_explanation_builder=(
            stale_builder if failure_mode == "receipt_stale" else None
        ),
    )
    result = dispatcher.dispatch(task_id)
    assert result.status == "failed"
    assert result.result_category == "terminal_failure"
    assert result.failure_reason == expected_failure_reason
    assert result.signal_id == signal_id
    assert result.outcome_id is not None
    assert fetcher.calls == 0
    assert ingestion.calls == 0
    assert _task(session_factory, task_id).status == "failed"


def test_unsupported_dispatch_is_rejected_before_admission(
    session_factory: sessionmaker[Session],
    snapshot_store: SnapshotStore,
    prerequisites: Any,
) -> None:
    task_id = _insert_unsupported_task(session_factory, prerequisites.team_id)
    dispatcher, fetcher, ingestion = _dispatcher(
        session_factory, snapshot_store
    )
    with pytest.raises(TaskNotDispatchable, match="task_type_not_supported"):
        dispatcher.dispatch(task_id)
    assert _task(session_factory, task_id).attempt_count == 0
    assert fetcher.calls == 0
    assert ingestion.calls == 0

def test_dispatch_missing_task_raises_task_not_found(
    session_factory: sessionmaker[Session],
    snapshot_store: SnapshotStore,
) -> None:
    dispatcher, _, _ = _dispatcher(session_factory, snapshot_store)
    with pytest.raises(TaskNotFound, match="task_not_found"):
        dispatcher.dispatch(uuid4())
