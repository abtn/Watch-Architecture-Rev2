"""RW-3.1 host Task creation and bounded Context proofs."""

from __future__ import annotations

import json
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, replace
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from threading import Barrier
from types import SimpleNamespace
from typing import Iterator
from uuid import UUID, uuid4

import pytest
from pydantic import ValidationError
from sqlalchemy import delete, select, update
from sqlalchemy.orm import Session, sessionmaker
from test_team_experience import FakeEmbeddingProvider, TeamExperienceEnv

import core.update_thread_worker as worker_module
from core.embeddings import EmbeddingSpace
from core.generation import (
    GenerationCostQuote,
    GenerationProviderError,
    GenerationResult,
    GenerationUsage,
)
from core.generation_cost import (
    AuthorizedUpdateThreadRateCard,
    GenerationCostReservation,
    TaskGenerationCostService,
)
from core.knowledge_index import TeamExperienceIndexer
from core.models import (
    ConfidenceChange,
    Event,
    EvidenceLink,
    Hypothesis,
    LearningChange,
    Outcome,
    Signal,
    SignalDisposition,
    Task,
    TaskGenerationCharge,
    Team,
    TeamExperienceChunk,
    TeamExperienceIndexState,
    TeamPolicy,
    Thread,
)
from core.operator_application import (
    InvalidOperatorPrincipal,
    OperatorApplicationAdapter,
    OperatorApplicationError,
    OperatorGrant,
    OperatorNotAuthorized,
    OperatorTaskRequestConflict,
    OperatorTaskRequestCorrupt,
    TrustedOperatorPrincipal,
)
from core.snapshot_store import SnapshotStore
from core.task_runtime import (
    AdmissionResult,
    FailureObservation,
    FailureResult,
    TaskNotEligible,
    TaskNotFinalizable,
    TaskRuntime,
    TerminalObservation,
)
from core.update_thread import (
    ALLOWED_WRITES,
    MAX_ATTEMPTS,
    REQUEST_EVENT_TYPE,
    TASK_BUDGET,
    UpdateThreadTaskError,
    UpdateThreadTaskRequest,
    build_request_event_payload,
    task_id_for_request,
    validate_update_thread_task_request,
)
from core.update_thread_context import (
    CONTEXT_EVENT_TYPE,
    V2_MAX_HYPOTHESES,
    AssembledUpdateThreadContext,
    UpdateThreadContextAssembler,
    UpdateThreadContextError,
)
from core.update_thread_worker import (
    OUTPUT_REJECTED_EVENT_TYPE,
    PROPOSALS_EVENT_TYPE,
    RECEIPT_EVENT_TYPE,
    UpdateThreadProposalPersistencePending,
    UpdateThreadWorker,
    UpdateThreadWorkerError,
)
from core.world_memory import HypothesisCreateProposal, OperatorUpdateRequest

_CONTENT = b"Market report: supply increased by 5 percent."
_QUOTE = "supply increased by 5 percent"

pytestmark = pytest.mark.isolated_db


@dataclass(frozen=True)
class Fixture:
    team_id: UUID
    source_task_id: UUID
    signal_id: UUID
    thread_id: UUID
    snapshot_ref: str
    snapshot_hash: str


@pytest.fixture
def rw3_fixture(
    session_factory: sessionmaker[Session],
    snapshot_store: SnapshotStore,
) -> Iterator[Fixture]:
    team_id, source_task_id, signal_id, thread_id = (
        uuid4() for _ in range(4)
    )
    policy_id = uuid4()
    snapshot_ref, snapshot_hash = snapshot_store.put(_CONTENT)
    now = datetime.now(timezone.utc)
    fixture = Fixture(
        team_id=team_id,
        source_task_id=source_task_id,
        signal_id=signal_id,
        thread_id=thread_id,
        snapshot_ref=snapshot_ref,
        snapshot_hash=snapshot_hash,
    )
    with session_factory.begin() as session:
        session.add(Team(id=team_id, domain="rw3_test", status="active"))
        session.flush()
        session.add(
            TeamPolicy(
                id=policy_id,
                team_id=team_id,
                version=1,
                schema_version=1,
                rules={},
            )
        )
        session.flush()
        session.add(
            Task(
                id=source_task_id,
                team_id=team_id,
                task_type="ingest_source",
                status="done",
                attempt_count=1,
                policy_version=1,
                allowed_writes=["Signal"],
                budget={
                    "max_tool_calls": 0,
                    "max_cost_usd": 0.0,
                    "deadline_seconds": 60,
                },
                completed_at=now,
            )
        )
        session.add(
            Signal(
                id=signal_id,
                domain="rw3_test",
                source_type="fixture",
                origin_url=f"https://example.test/{signal_id}",
                fetched_at=now,
                content_hash=snapshot_hash,
                snapshot_ref=snapshot_ref,
            )
        )
        session.add(
            Thread(
                id=thread_id,
                team_id=team_id,
                domain="rw3_test",
                title="Supply conditions",
                status="active",
            )
        )
        session.flush()

    try:
        yield fixture
    finally:
        with session_factory.begin() as session:
            immutable_disposition_id = session.scalar(
                select(SignalDisposition.id)
                .where(SignalDisposition.team_id == team_id)
                .limit(1)
            )
            immutable_learning_change_id = session.scalar(
                select(LearningChange.id)
                .where(LearningChange.team_id == team_id)
                .limit(1)
            )
            if (
                immutable_disposition_id is None
                and immutable_learning_change_id is None
            ):
                task_ids = select(Task.id).where(Task.team_id == team_id)
                session.execute(delete(Event).where(Event.task_id.in_(task_ids)))
                session.execute(
                    delete(Outcome).where(
                        Outcome.recorded_by_task_id.in_(task_ids)
                    )
                )
                session.execute(
                    delete(TaskGenerationCharge).where(
                        TaskGenerationCharge.task_id.in_(task_ids)
                    )
                )
                session.execute(
                    delete(ConfidenceChange).where(
                        ConfidenceChange.team_id == team_id
                    )
                )
                session.execute(
                    delete(EvidenceLink).where(EvidenceLink.team_id == team_id)
                )
                session.execute(
                    delete(Hypothesis).where(Hypothesis.team_id == team_id)
                )
                session.execute(delete(Thread).where(Thread.team_id == team_id))
                session.execute(delete(Signal).where(Signal.id == signal_id))
                session.execute(delete(Task).where(Task.team_id == team_id))
                session.execute(
                    delete(TeamPolicy).where(TeamPolicy.team_id == team_id)
                )
                session.execute(delete(Team).where(Team.id == team_id))
            # Immutable history remains until the isolated test database is dropped.


def _principal(
    team_id: UUID,
    *,
    subject: str = "rw3-operator",
    action: str = "request_update_thread",
) -> TrustedOperatorPrincipal:
    return TrustedOperatorPrincipal(
        issuer="https://host.example/identity",
        subject=subject,
        grants=frozenset({OperatorGrant(team_id, action)}),
    )


def _create_task(
    session_factory: sessionmaker[Session],
    fixture: Fixture,
    *,
    key: UUID | None = None,
    principal: TrustedOperatorPrincipal | None = None,
):
    request = UpdateThreadTaskRequest(
        thread_id=fixture.thread_id,
        idempotency_key=key or uuid4(),
    )
    result = OperatorApplicationAdapter(session_factory).create_update_thread_task(
        principal or _principal(fixture.team_id), request
    )
    return request, result


def _seed_hypothesis_and_link(
    session_factory: sessionmaker[Session],
    fixture: Fixture,
    *,
    hypothesis_id: UUID | None = None,
    evidence_id: UUID | None = None,
    created_at: datetime | None = None,
    confidence: str = "low",
    stance: str = "supports",
    signal_id: UUID | None = None,
    quote_start: int | None = None,
    quote_end: int | None = None,
) -> tuple[UUID, UUID]:
    hypothesis_id = hypothesis_id or uuid4()
    evidence_id = evidence_id or uuid4()
    now = created_at or datetime.now(timezone.utc)
    with session_factory.begin() as session:
        session.add(
            Hypothesis(
                id=hypothesis_id,
                team_id=fixture.team_id,
                thread_id=fixture.thread_id,
                statement="Supply is increasing.",
                status="active",
                confidence=confidence,
                created_at=now,
                last_touched_at=now,
            )
        )
        session.flush()
        session.add(
            EvidenceLink(
                id=evidence_id,
                team_id=fixture.team_id,
                subject_kind="hypothesis",
                evaluation_id=None,
                hypothesis_id=hypothesis_id,
                originating_task_id=fixture.source_task_id,
                source_kind="signal",
                outcome_id=None,
                signal_id=signal_id if signal_id is not None else fixture.signal_id,
                snapshot_ref=fixture.snapshot_ref,
                snapshot_hash=fixture.snapshot_hash,
                stance=stance,
                quote_text=_QUOTE,
                quote_start=(
                    quote_start
                    if quote_start is not None
                    else _CONTENT.decode("utf-8").index(_QUOTE)
                ),
                quote_end=(
                    quote_end
                    if quote_end is not None
                    else _CONTENT.decode("utf-8").index(_QUOTE) + len(_QUOTE)
                ),
                reference_key=f"rw3:{evidence_id}",
                created_at=now,
            )
        )
    return hypothesis_id, evidence_id


def _admit_fixture_task(
    session_factory: sessionmaker[Session], task_id: UUID
) -> None:
    admission = TaskRuntime(session_factory).admit(task_id)
    assert admission.task_id == task_id
    assert admission.attempt_count == 1


def test_host_creator_pins_policy_and_replays_without_execution(
    session_factory: sessionmaker[Session], rw3_fixture: Fixture
) -> None:
    with session_factory.begin() as session:
        session.add(
            TeamPolicy(
                id=uuid4(),
                team_id=rw3_fixture.team_id,
                version=2,
                schema_version=2,
                rules={},
            )
        )

    request, created = _create_task(session_factory, rw3_fixture)
    replayed = OperatorApplicationAdapter(session_factory).create_update_thread_task(
        _principal(rw3_fixture.team_id), request
    )

    assert created.status == "pending"
    assert created.replayed is False
    assert replayed.task_id == created.task_id
    assert replayed.status == "pending"
    assert replayed.replayed is True

    with session_factory() as session:
        task = session.get(Task, created.task_id)
        events = list(
            session.scalars(
                select(Event).where(
                    Event.task_id == created.task_id,
                    Event.type == REQUEST_EVENT_TYPE,
                )
            )
        )
        assert task is not None
        assert task.task_type == "update_thread"
        assert task.status == "pending"
        assert task.attempt_count == 0
        assert task.max_attempts == MAX_ATTEMPTS
        assert task.policy_version == 2
        assert task.objective_id is None
        assert task.plan_id is None
        assert task.plan_action_id is None
        assert task.allowed_writes == ALLOWED_WRITES
        assert task.budget == TASK_BUDGET
        assert len(events) == 1
        assert set(events[0].payload) == {
            "schema_version",
            "task_id",
            "team_id",
            "thread_id",
            "policy_version",
            "requested_by_operator_id",
            "idempotency_key_hash",
            "request_fingerprint",
        }
        assert str(request.idempotency_key) not in str(events[0].payload)


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("max_tool_calls", False),
        ("max_tool_calls", 0.0),
        ("deadline_seconds", True),
        ("deadline_seconds", 45.0),
    ],
)
def test_task_request_rejects_budget_integer_type_substitution(
    session_factory: sessionmaker[Session],
    rw3_fixture: Fixture,
    field: str,
    value: bool | float,
) -> None:
    _, created = _create_task(session_factory, rw3_fixture)
    tampered_budget = {**TASK_BUDGET, field: value}
    with session_factory.begin() as session:
        session.execute(
            update(Task)
            .where(Task.id == created.task_id)
            .values(budget=tampered_budget)
        )

    with session_factory() as session:
        task = session.get(Task, created.task_id)
        assert task is not None
        assert type(task.budget[field]) is type(value)
        with pytest.raises(
            UpdateThreadTaskError,
            match="update_thread_task_shape_invalid",
        ):
            validate_update_thread_task_request(session, task)


def test_creator_rejects_wrong_action_without_task_or_event(
    session_factory: sessionmaker[Session], rw3_fixture: Fixture
) -> None:
    request = UpdateThreadTaskRequest(rw3_fixture.thread_id, uuid4())
    with pytest.raises(OperatorNotAuthorized):
        OperatorApplicationAdapter(session_factory).create_update_thread_task(
            _principal(rw3_fixture.team_id, action="operator_update"), request
        )
    with session_factory() as session:
        task = session.scalar(
            select(Task).where(
                Task.team_id == rw3_fixture.team_id,
                Task.task_type == "update_thread",
            )
        )
        assert task is None


def test_same_key_replay_by_another_operator_conflicts(
    session_factory: sessionmaker[Session], rw3_fixture: Fixture
) -> None:
    request, created = _create_task(session_factory, rw3_fixture)
    with pytest.raises(OperatorTaskRequestConflict):
        OperatorApplicationAdapter(session_factory).create_update_thread_task(
            _principal(rw3_fixture.team_id, subject="different-operator"), request
        )
    with session_factory() as session:
        events = list(
            session.scalars(
                select(Event).where(
                    Event.task_id == created.task_id,
                    Event.type == REQUEST_EVENT_TYPE,
                )
            )
        )
        assert len(events) == 1


def test_context_is_deterministic_bounded_and_replayable(
    session_factory: sessionmaker[Session],
    snapshot_store: SnapshotStore,
    rw3_fixture: Fixture,
) -> None:
    _, created = _create_task(session_factory, rw3_fixture)
    _admit_fixture_task(session_factory, created.task_id)
    now = datetime.now(timezone.utc)
    first_hypothesis_id, first_evidence_id = _seed_hypothesis_and_link(
        session_factory, rw3_fixture, created_at=now
    )
    second_hypothesis_id, second_evidence_id = _seed_hypothesis_and_link(
        session_factory, rw3_fixture, created_at=now
    )

    assembler = UpdateThreadContextAssembler(session_factory, snapshot_store)
    first = assembler.assemble(created.task_id, 1)
    with session_factory.begin() as session:
        hypothesis = session.get(Hypothesis, first_hypothesis_id)
        assert hypothesis is not None
        hypothesis.statement = "Changed after Context assembly."

    second = assembler.assemble(created.task_id, 1)
    expected_hypothesis_ids = sorted(
        [first_hypothesis_id, second_hypothesis_id]
    )
    evidence_id_by_hypothesis = {
        first_hypothesis_id: first_evidence_id,
        second_hypothesis_id: second_evidence_id,
    }
    expected_evidence_ids = [
        str(evidence_id_by_hypothesis[hypothesis_id])
        for hypothesis_id in expected_hypothesis_ids
    ]
    assert first.snapshot_ref == second.snapshot_ref
    assert first.content_hash == second.content_hash
    assert second.replayed is True
    assert [item["id"] for item in first.document["hypotheses"]] == [
        str(item) for item in expected_hypothesis_ids
    ]
    assert [item["id"] for item in first.document["evidence_links"]] == (
        expected_evidence_ids
    )
    assert next(
        item["statement"]
        for item in first.document["hypotheses"]
        if item["id"] == str(first_hypothesis_id)
    ) == "Supply is increasing."
    assert len(first.document["source_snapshots"]) == 1
    assert first.manifest["evidence_characters"] == 2 * len(_QUOTE)
    assert first.document["source_snapshots"][0]["snapshot_ref"] == (
        rw3_fixture.snapshot_ref
    )
    assert first.document["source_snapshots"][0]["snapshot_hash"] == (
        rw3_fixture.snapshot_hash
    )

    with session_factory() as session:
        events = list(
            session.scalars(
                select(Event).where(
                    Event.task_id == created.task_id,
                    Event.type == CONTEXT_EVENT_TYPE,
                )
            )
        )
        assert len(events) == 1


@pytest.mark.parametrize(
    ("location", "field"),
    [
        ("event_manifest", "attempt"),
        ("event_manifest", "policy_version"),
        ("event_manifest", "evidence_characters"),
        ("snapshot_task", "attempt"),
        ("snapshot_task", "policy_version"),
        ("snapshot_policy", "version"),
    ],
)
def test_context_replay_rejects_boolean_substitution_for_integer_fields(
    session_factory: sessionmaker[Session],
    snapshot_store: SnapshotStore,
    rw3_fixture: Fixture,
    location: str,
    field: str,
) -> None:
    _, created = _create_task(session_factory, rw3_fixture)
    _admit_fixture_task(session_factory, created.task_id)
    assembler = UpdateThreadContextAssembler(session_factory, snapshot_store)
    assembled = assembler.assemble(created.task_id, 1)
    assert assembled.replayed is False

    with session_factory.begin() as session:
        event = session.scalar(
            select(Event).where(
                Event.task_id == created.task_id,
                Event.type == CONTEXT_EVENT_TYPE,
            )
        )
        assert event is not None
        payload = dict(event.payload)

        if location == "event_manifest":
            payload["manifest"] = {
                **payload["manifest"],
                field: True,
            }
        else:
            document = json.loads(snapshot_store.read(payload["snapshot_ref"]))
            document_key = "task" if location == "snapshot_task" else "policy"
            document[document_key][field] = True
            snapshot_bytes = json.dumps(
                document,
                sort_keys=True,
                ensure_ascii=False,
                separators=(",", ":"),
                allow_nan=False,
            ).encode("utf-8")
            snapshot_ref, content_hash = snapshot_store.put(snapshot_bytes)
            payload["snapshot_ref"] = snapshot_ref
            payload["content_hash"] = content_hash

        session.execute(
            update(Event)
            .where(Event.id == event.id)
            .values(payload=payload)
        )

    if location == "event_manifest":
        with session_factory() as session:
            persisted_event = session.scalar(
                select(Event).where(
                    Event.task_id == created.task_id,
                    Event.type == CONTEXT_EVENT_TYPE,
                )
            )
            assert persisted_event is not None
            assert persisted_event.payload["manifest"][field] is True

    with pytest.raises(
        UpdateThreadContextError,
        match="update_thread_context_manifest_corrupt",
    ):
        assembler.assemble(created.task_id, 1)


def test_context_fails_closed_when_active_hypothesis_bound_is_exceeded(
    session_factory: sessionmaker[Session],
    snapshot_store: SnapshotStore,
    rw3_fixture: Fixture,
) -> None:
    _, created = _create_task(session_factory, rw3_fixture)
    _admit_fixture_task(session_factory, created.task_id)
    now = datetime.now(timezone.utc)
    with session_factory.begin() as session:
        session.add_all(
            [
                Hypothesis(
                    id=uuid4(),
                    team_id=rw3_fixture.team_id,
                    thread_id=rw3_fixture.thread_id,
                    statement=f"Hypothesis {index}",
                    status="active",
                    confidence="low",
                    created_at=now + timedelta(microseconds=index),
                    last_touched_at=now,
                )
                for index in range(9)
            ]
        )

    with pytest.raises(
        UpdateThreadContextError,
        match="update_thread_hypothesis_bound_exceeded",
    ):
        UpdateThreadContextAssembler(session_factory, snapshot_store).assemble(
            created.task_id, 1
        )


def test_v2_context_gracefully_includes_seventeen_active_hypotheses(
    session_factory: sessionmaker[Session],
    snapshot_store: SnapshotStore,
    rw3_fixture: Fixture,
) -> None:
    _, created = _create_task(session_factory, rw3_fixture)
    _admit_fixture_task(session_factory, created.task_id)
    base = datetime(2026, 11, 1, tzinfo=timezone.utc)
    hypothesis_ids = [UUID(int=2_000_000 + index) for index in range(17)]
    with session_factory.begin() as session:
        session.add_all(
            [
                Hypothesis(
                    id=hypothesis_id,
                    team_id=rw3_fixture.team_id,
                    thread_id=rw3_fixture.thread_id,
                    statement=f"V2 hypothesis {index}",
                    status="active",
                    confidence="low",
                    created_at=base + timedelta(minutes=index),
                    last_touched_at=base + timedelta(minutes=index),
                )
                for index, hypothesis_id in enumerate(hypothesis_ids)
            ]
        )

    assembler = UpdateThreadContextAssembler(
        session_factory, snapshot_store, context_version="v2"
    )
    assembled = assembler.assemble(created.task_id, 1)
    expected_ids = [str(hypothesis_id) for hypothesis_id in hypothesis_ids]
    assert len(assembled.document["hypotheses"]) == 17
    assert [item["id"] for item in assembled.document["hypotheses"]] == expected_ids
    assert assembled.manifest["hypothesis_ids"] == expected_ids
    assert assembler.verify_context(assembled).replayed is True


def test_v2_context_windows_thirty_five_active_hypotheses_and_replays_exactly(
    session_factory: sessionmaker[Session],
    snapshot_store: SnapshotStore,
    rw3_fixture: Fixture,
) -> None:
    _, created = _create_task(session_factory, rw3_fixture)
    _admit_fixture_task(session_factory, created.task_id)
    base = datetime(2026, 11, 1, tzinfo=timezone.utc)
    hypotheses = [
        Hypothesis(
            id=UUID(int=3_000_000 + index),
            team_id=rw3_fixture.team_id,
            thread_id=rw3_fixture.thread_id,
            statement=f"V2 hypothesis {index}",
            status="active",
            confidence="low",
            created_at=base + timedelta(minutes=index),
            last_touched_at=(
                base - timedelta(days=1) + timedelta(seconds=index)
                if index < 3
                else base + timedelta(minutes=index // 2)
            ),
        )
        for index in range(35)
    ]
    excluded_hypothesis = hypotheses[0]
    excluded_evidence_id = uuid4()
    excluded_confidence_id = uuid4()
    evidence_created_at = base + timedelta(days=2)
    confidence_created_at = evidence_created_at + timedelta(seconds=1)
    with session_factory.begin() as session:
        session.add_all(hypotheses)
        session.flush()
        session.add(
            EvidenceLink(
                id=excluded_evidence_id,
                team_id=rw3_fixture.team_id,
                subject_kind="hypothesis",
                evaluation_id=None,
                hypothesis_id=excluded_hypothesis.id,
                originating_task_id=rw3_fixture.source_task_id,
                source_kind="signal",
                outcome_id=None,
                signal_id=rw3_fixture.signal_id,
                snapshot_ref=rw3_fixture.snapshot_ref,
                snapshot_hash=rw3_fixture.snapshot_hash,
                stance="supports",
                quote_text=None,
                quote_start=None,
                quote_end=None,
                reference_key=f"v2-hypothesis-window:{excluded_evidence_id}",
                created_at=evidence_created_at,
            )
        )
        session.flush()
        session.add(
            ConfidenceChange(
                id=excluded_confidence_id,
                team_id=rw3_fixture.team_id,
                hypothesis_id=excluded_hypothesis.id,
                from_confidence="low",
                to_confidence="moderate",
                cause_kind="evidence",
                evidence_link_id=excluded_evidence_id,
                created_by_task_id=rw3_fixture.source_task_id,
                idempotency_key=f"v2-hypothesis-window:{excluded_confidence_id}",
                team_revision=0,
                epoch_id=None,
                accepted_at=None,
                transition_ordinal=None,
                created_at=confidence_created_at,
            )
        )

    selected_by_recency = sorted(
        hypotheses,
        key=lambda item: (
            item.last_touched_at,
            item.created_at,
            item.id,
        ),
        reverse=True,
    )[:V2_MAX_HYPOTHESES]
    expected_hypotheses = sorted(
        selected_by_recency,
        key=lambda item: (item.created_at, item.id),
    )
    expected_ids = [str(item.id) for item in expected_hypotheses]
    excluded_ids = {str(item.id) for item in hypotheses[:3]}

    assembler = UpdateThreadContextAssembler(
        session_factory, snapshot_store, context_version="v2"
    )
    assembled = assembler.assemble(created.task_id, 1)
    actual_ids = [item["id"] for item in assembled.document["hypotheses"]]
    assert len(actual_ids) == V2_MAX_HYPOTHESES
    assert actual_ids == expected_ids
    assert excluded_ids.isdisjoint(actual_ids)
    assert assembled.manifest["hypothesis_ids"] == expected_ids

    evidence_documents = assembled.document["evidence_links"]
    confidence_documents = assembled.document["confidence_changes"]
    assert str(excluded_evidence_id) not in {
        item["id"] for item in evidence_documents
    }
    assert str(excluded_confidence_id) not in {
        item["id"] for item in confidence_documents
    }
    selected_id_set = set(actual_ids)
    assert all(
        item["hypothesis_id"] in selected_id_set for item in evidence_documents
    )
    assert all(
        item["hypothesis_id"] in selected_id_set for item in confidence_documents
    )
    assert assembled.manifest["total_evidence_link_count"] == len(evidence_documents)
    assert assembled.manifest["total_confidence_change_count"] == len(
        confidence_documents
    )

    assert assembler.verify_context(assembled).replayed is True
    with session_factory() as session:
        task = session.get(Task, created.task_id)
        assert task is not None
        verified_in_session = assembler.verify_context_in_session(
            session, task, assembled
        )
        assert verified_in_session.replayed is True

    replayed = assembler.assemble(created.task_id, 1)
    assert replayed.replayed is True
    assert replayed.snapshot_ref == assembled.snapshot_ref
    assert replayed.content_hash == assembled.content_hash
    assert snapshot_store.read(replayed.snapshot_ref) == snapshot_store.read(
        assembled.snapshot_ref
    )


def test_v2_context_selects_all_thirty_two_active_and_excludes_non_active_hypotheses(
    session_factory: sessionmaker[Session],
    snapshot_store: SnapshotStore,
    rw3_fixture: Fixture,
) -> None:
    _, created = _create_task(session_factory, rw3_fixture)
    _admit_fixture_task(session_factory, created.task_id)
    base = datetime(2026, 11, 1, tzinfo=timezone.utc)
    statuses = ["active"] * V2_MAX_HYPOTHESES + [
        "rejected",
        "superseded",
        "rejected",
    ]
    hypotheses = [
        Hypothesis(
            id=UUID(int=4_000_000 + index),
            team_id=rw3_fixture.team_id,
            thread_id=rw3_fixture.thread_id,
            statement=f"Lifecycle hypothesis {index}",
            status=status,
            confidence="low",
            created_at=base + timedelta(minutes=index),
            last_touched_at=(
                base + timedelta(days=1, minutes=index)
                if status != "active"
                else base + timedelta(minutes=index)
            ),
        )
        for index, status in enumerate(statuses)
    ]
    with session_factory.begin() as session:
        session.add_all(hypotheses)

    expected_ids = [
        str(item.id)
        for item in sorted(
            (item for item in hypotheses if item.status == "active"),
            key=lambda item: (item.created_at, item.id),
        )
    ]
    assembler = UpdateThreadContextAssembler(
        session_factory, snapshot_store, context_version="v2"
    )
    assembled = assembler.assemble(created.task_id, 1)
    actual_ids = [item["id"] for item in assembled.document["hypotheses"]]
    non_active_ids = {
        str(item.id) for item in hypotheses if item.status != "active"
    }
    assert len(actual_ids) == V2_MAX_HYPOTHESES
    assert actual_ids == expected_ids
    assert non_active_ids.isdisjoint(actual_ids)
    assert assembled.manifest["hypothesis_ids"] == expected_ids
    assert assembler.verify_context(assembled).replayed is True


def test_context_fails_closed_when_evidence_character_bound_is_exceeded(
    session_factory: sessionmaker[Session],
    snapshot_store: SnapshotStore,
    rw3_fixture: Fixture,
) -> None:
    _, created = _create_task(session_factory, rw3_fixture)
    _admit_fixture_task(session_factory, created.task_id)
    hypothesis_id = uuid4()
    large_text = "x" * 8_001
    large_content = large_text.encode("utf-8")
    large_ref, large_hash = snapshot_store.put(large_content)
    now = datetime.now(timezone.utc)
    with session_factory.begin() as session:
        signal = session.get(Signal, rw3_fixture.signal_id)
        assert signal is not None
        signal.snapshot_ref = large_ref
        signal.content_hash = large_hash
        session.add(
            Hypothesis(
                id=hypothesis_id,
                team_id=rw3_fixture.team_id,
                thread_id=rw3_fixture.thread_id,
                statement="Large evidence hypothesis.",
                status="active",
                confidence="low",
                created_at=now,
                last_touched_at=now,
            )
        )
        session.flush()
        session.add(
            EvidenceLink(
                id=uuid4(),
                team_id=rw3_fixture.team_id,
                subject_kind="hypothesis",
                evaluation_id=None,
                hypothesis_id=hypothesis_id,
                originating_task_id=rw3_fixture.source_task_id,
                source_kind="signal",
                outcome_id=None,
                signal_id=rw3_fixture.signal_id,
                snapshot_ref=large_ref,
                snapshot_hash=large_hash,
                stance="mentions",
                quote_text=large_text,
                quote_start=0,
                quote_end=len(large_text),
                reference_key=f"rw3:{uuid4()}",
                created_at=now,
            )
        )

    with pytest.raises(
        UpdateThreadContextError,
        match="update_thread_evidence_character_bound_exceeded",
    ):
        UpdateThreadContextAssembler(session_factory, snapshot_store).assemble(
            created.task_id, 1
        )




def test_request_identity_and_fingerprint_golden_vector() -> None:
    team_id = UUID("11111111-1111-4111-8111-111111111111")
    thread_id = UUID("33333333-3333-4333-8333-333333333333")
    idempotency_key = UUID("22222222-2222-4222-8222-222222222222")
    task_id = task_id_for_request(team_id, idempotency_key)
    assert str(task_id) == "446a9da6-8b5b-528b-a510-9a59388f10af"

    payload = build_request_event_payload(
        task_id=task_id,
        team_id=team_id,
        thread_id=thread_id,
        policy_version=2,
        requested_by_operator_id=(
            '{"iss":"https://host.example/identity","sub":"rw3-operator"}'
        ),
        idempotency_key=idempotency_key,
    )
    assert payload["idempotency_key_hash"] == (
        "sha256:b454f82c5857ebabf342b7258e5cf7def78b7cd975814119462973de9a38df10"
    )
    assert payload["request_fingerprint"] == (
        "sha256:53bde7957a90f3622b5773dd544f4e5e1033f3a41ec0093c4a8d930ca1c89529"
    )


def test_request_task_identity_is_stable_and_team_scoped(
    rw3_fixture: Fixture,
) -> None:
    key = uuid4()
    first = task_id_for_request(rw3_fixture.team_id, key)
    second = task_id_for_request(rw3_fixture.team_id, key)
    other_team = task_id_for_request(uuid4(), key)
    assert first == second
    assert first != other_team


def test_context_uses_task_pinned_policy_after_policy_advancement(
    session_factory: sessionmaker[Session],
    snapshot_store: SnapshotStore,
    rw3_fixture: Fixture,
) -> None:
    _, created = _create_task(session_factory, rw3_fixture)
    _admit_fixture_task(session_factory, created.task_id)
    hypothesis_id, evidence_id = _seed_hypothesis_and_link(
        session_factory, rw3_fixture
    )
    with session_factory.begin() as session:
        session.add(
            TeamPolicy(
                id=uuid4(),
                team_id=rw3_fixture.team_id,
                version=2,
                schema_version=2,
                rules={"policy_revision": "newer"},
            )
        )

    context = UpdateThreadContextAssembler(
        session_factory, snapshot_store
    ).assemble(created.task_id, 1)

    assert context.document["task"]["policy_version"] == 1
    assert context.document["policy"] == {
        "version": 1,
        "schema_version": 1,
        "rules": {},
    }
    assert context.manifest["policy_version"] == 1
    assert [item["id"] for item in context.document["hypotheses"]] == [
        str(hypothesis_id)
    ]
    assert [item["id"] for item in context.document["evidence_links"]] == [
        str(evidence_id)
    ]


def test_replay_keeps_original_policy_after_policy_advancement(
    session_factory: sessionmaker[Session], rw3_fixture: Fixture
) -> None:
    request, created = _create_task(session_factory, rw3_fixture)
    with session_factory.begin() as session:
        session.add(
            TeamPolicy(
                id=uuid4(),
                team_id=rw3_fixture.team_id,
                version=2,
                schema_version=2,
                rules={},
            )
        )
    replayed = OperatorApplicationAdapter(session_factory).create_update_thread_task(
        _principal(rw3_fixture.team_id), request
    )
    assert replayed.task_id == created.task_id
    assert replayed.replayed is True
    with session_factory() as session:
        task = session.get(Task, created.task_id)
        assert task is not None
        assert task.policy_version == 1


def test_same_key_for_another_thread_conflicts(
    session_factory: sessionmaker[Session], rw3_fixture: Fixture
) -> None:
    key = uuid4()
    request, _ = _create_task(session_factory, rw3_fixture, key=key)
    other_thread_id = uuid4()
    with session_factory.begin() as session:
        session.add(
            Thread(
                id=other_thread_id,
                team_id=rw3_fixture.team_id,
                domain="rw3_test",
                title="Different target",
                status="active",
            )
        )
    conflicting_request = UpdateThreadTaskRequest(other_thread_id, key)
    with pytest.raises(OperatorTaskRequestConflict):
        OperatorApplicationAdapter(session_factory).create_update_thread_task(
            _principal(rw3_fixture.team_id), conflicting_request
        )


def test_concurrent_same_key_creation_writes_one_request_event(
    session_factory: sessionmaker[Session], rw3_fixture: Fixture
) -> None:
    request = UpdateThreadTaskRequest(rw3_fixture.thread_id, uuid4())
    barrier = Barrier(2)

    def create():
        barrier.wait()
        return OperatorApplicationAdapter(session_factory).create_update_thread_task(
            _principal(rw3_fixture.team_id), request
        )

    with ThreadPoolExecutor(max_workers=2) as executor:
        results = list(executor.map(lambda _: create(), range(2)))

    assert results[0].task_id == results[1].task_id
    assert sorted(result.replayed for result in results) == [False, True]
    with session_factory() as session:
        events = list(
            session.scalars(
                select(Event).where(
                    Event.task_id == results[0].task_id,
                    Event.type == REQUEST_EVENT_TYPE,
                )
            )
        )
        assert len(events) == 1


def test_context_fails_closed_when_evidence_link_bound_is_exceeded(
    session_factory: sessionmaker[Session],
    snapshot_store: SnapshotStore,
    rw3_fixture: Fixture,
) -> None:
    _, created = _create_task(session_factory, rw3_fixture)
    _admit_fixture_task(session_factory, created.task_id)
    hypothesis_id = uuid4()
    now = datetime.now(timezone.utc)
    with session_factory.begin() as session:
        session.add(
            Hypothesis(
                id=hypothesis_id,
                team_id=rw3_fixture.team_id,
                thread_id=rw3_fixture.thread_id,
                statement="Evidence overflow hypothesis.",
                status="active",
                confidence="low",
                created_at=now,
                last_touched_at=now,
            )
        )
        session.flush()
        session.add_all(
            [
                EvidenceLink(
                    id=uuid4(),
                    team_id=rw3_fixture.team_id,
                    subject_kind="hypothesis",
                    evaluation_id=None,
                    hypothesis_id=hypothesis_id,
                    originating_task_id=rw3_fixture.source_task_id,
                    source_kind="signal",
                    outcome_id=None,
                    signal_id=rw3_fixture.signal_id,
                    snapshot_ref=rw3_fixture.snapshot_ref,
                    snapshot_hash=rw3_fixture.snapshot_hash,
                    stance="mentions",
                    quote_text=None,
                    quote_start=None,
                    quote_end=None,
                    reference_key=f"rw3:{uuid4()}",
                    created_at=now + timedelta(microseconds=index),
                )
                for index in range(9)
            ]
        )

    with pytest.raises(
        UpdateThreadContextError,
        match="update_thread_evidence_link_bound_exceeded",
    ):
        UpdateThreadContextAssembler(session_factory, snapshot_store).assemble(
            created.task_id, 1
        )
    with session_factory() as session:
        event = session.scalar(
            select(Event).where(
                Event.task_id == created.task_id,
                Event.type == CONTEXT_EVENT_TYPE,
            )
        )
        assert event is None


def test_creator_fails_closed_on_tampered_request_fingerprint(
    session_factory: sessionmaker[Session], rw3_fixture: Fixture
) -> None:
    request, created = _create_task(session_factory, rw3_fixture)
    with session_factory.begin() as session:
        event = session.scalar(
            select(Event).where(
                Event.task_id == created.task_id,
                Event.type == REQUEST_EVENT_TYPE,
            )
        )
        assert event is not None
        event.payload = {
            **event.payload,
            "request_fingerprint": "sha256:" + "0" * 64,
        }

    with pytest.raises(OperatorTaskRequestCorrupt):
        OperatorApplicationAdapter(session_factory).create_update_thread_task(
            _principal(rw3_fixture.team_id), request
        )


def test_context_rejects_quote_offsets_outside_source_snapshot(
    session_factory: sessionmaker[Session],
    snapshot_store: SnapshotStore,
    rw3_fixture: Fixture,
) -> None:
    _, created = _create_task(session_factory, rw3_fixture)
    _admit_fixture_task(session_factory, created.task_id)
    invalid_quote_start = len(_CONTENT) + 10
    _seed_hypothesis_and_link(
        session_factory,
        rw3_fixture,
        quote_start=invalid_quote_start,
        quote_end=invalid_quote_start + len(_QUOTE),
    )

    with pytest.raises(
        UpdateThreadContextError,
        match="update_thread_evidence_quote_mismatch",
    ):
        UpdateThreadContextAssembler(session_factory, snapshot_store).assemble(
            created.task_id, 1
        )
    with session_factory() as session:
        event = session.scalar(
            select(Event).where(
                Event.task_id == created.task_id,
                Event.type == CONTEXT_EVENT_TYPE,
            )
        )
        assert event is None


def test_context_is_reloaded_from_its_verified_snapshot_before_provider_use(
    session_factory: sessionmaker[Session],
    snapshot_store: SnapshotStore,
    rw3_fixture: Fixture,
) -> None:
    _, created = _create_task(session_factory, rw3_fixture)
    _admit_fixture_task(session_factory, created.task_id)
    assembler = UpdateThreadContextAssembler(session_factory, snapshot_store)
    assembled = assembler.assemble(created.task_id, 1)

    # The dataclass is frozen, but its nested dictionaries are not. A caller
    # must not be able to mutate the provider input after Context verification.
    assembled.document["thread"]["title"] = "Forged in-memory title"
    verified = assembler.verify_context(assembled)

    assert verified.event_id == assembled.event_id
    assert verified.snapshot_ref == assembled.snapshot_ref
    assert verified.content_hash == assembled.content_hash
    assert verified.document["thread"]["title"] == "Supply conditions"
    assert verified.replayed is True


def test_task_runtime_admission_rejects_tampered_update_thread_request(
    session_factory: sessionmaker[Session],
    rw3_fixture: Fixture,
) -> None:
    _, created = _create_task(session_factory, rw3_fixture)
    with session_factory.begin() as session:
        event = session.scalar(
            select(Event).where(
                Event.task_id == created.task_id,
                Event.type == REQUEST_EVENT_TYPE,
            )
        )
        assert event is not None
        payload = dict(event.payload)
        payload["thread_id"] = str(uuid4())
        session.execute(
            update(Event).where(Event.id == event.id).values(payload=payload)
        )
        task = session.get(Task, created.task_id)
        assert task is not None
        task.status = "pending"
        task.attempt_count = 0

    with pytest.raises(
        TaskNotEligible,
        match="update_thread_request_fingerprint_invalid",
    ):
        TaskRuntime(session_factory).admit(created.task_id)

    with session_factory() as session:
        task = session.get(Task, created.task_id)
        starts = list(
            session.scalars(
                select(Event).where(
                    Event.task_id == created.task_id,
                    Event.type == "task_started",
                )
            )
        )
        assert task is not None
        assert task.status == "pending"
        assert task.attempt_count == 0
        assert starts == []


class _FixedAdmissionRuntime(TaskRuntime):
    def __init__(
        self,
        session_factory: sessionmaker[Session],
        snapshot_store: SnapshotStore,
        admitted_monotonic: float,
    ) -> None:
        super().__init__(session_factory, snapshot_store)
        self._admitted_monotonic = admitted_monotonic

    def admit(self, task_id: UUID) -> AdmissionResult:
        admission = super().admit(task_id)
        return replace(
            admission,
            admitted_monotonic=self._admitted_monotonic,
        )


def test_retryable_provider_interruption_schedules_task_retry(
    session_factory: sessionmaker[Session],
    snapshot_store: SnapshotStore,
    rw3_fixture: Fixture,
) -> None:
    class _InterruptedProvider(_FakeUpdateThreadProvider):
        def generate_raw(
            self,
            *,
            system_prompt: str,
            user_prompt: str,
            temperature: float = 0.1,
            timeout_seconds: float | None = None,
            deadline_monotonic: float | None = None,
        ) -> GenerationResult:
            self.calls += 1
            raise GenerationProviderError(
                "cloudflare_connection_or_timeout",
                retryable=True,
            )

    _, created = _create_task(session_factory, rw3_fixture)
    provider = _InterruptedProvider('{"proposals":[]}')

    with pytest.raises(
        UpdateThreadWorkerError,
        match="cloudflare_connection_or_timeout",
    ):
        UpdateThreadWorker(
            session_factory,
            snapshot_store,
            provider,
        ).run(created.task_id)

    assert provider.calls == 1
    with session_factory() as session:
        task = session.get(Task, created.task_id)
        charge = session.scalar(
            select(TaskGenerationCharge).where(
                TaskGenerationCharge.task_id == created.task_id
            )
        )
        retry_events = set(
            session.scalars(
                select(Event.type).where(
                    Event.task_id == created.task_id,
                    Event.type.in_(
                        ["task_attempt_failed", "task_retry_scheduled"]
                    ),
                )
            )
        )
        assert task is not None
        assert task.status == "pending"
        assert task.attempt_count == 1
        assert charge is not None and charge.status == "unknown"
        assert retry_events == {
            "task_attempt_failed",
            "task_retry_scheduled",
        }


class _FakeUpdateThreadProvider:
    provider_name = "watch_test_fake"
    model = "watch-rw3-update-thread-fake"

    def __init__(
        self,
        raw_completion: str,
        *,
        finish_reason: str | None = None,
    ) -> None:
        self.raw_completion = raw_completion
        self.finish_reason = finish_reason
        self.calls = 0
        self.timeout_seconds: float | None = None
        self.deadline_monotonic: float | None = None

    def maximum_request_cost(
        self, *, system_prompt: str, user_prompt: str
    ) -> GenerationCostQuote:
        input_tokens = (
            len(system_prompt.encode("utf-8"))
            + len(user_prompt.encode("utf-8"))
            + 128
        )
        return GenerationCostQuote(
            provider=self.provider_name,
            model=self.model,
            maximum_input_tokens=input_tokens,
            maximum_output_tokens=128,
            input_usd_per_million_tokens=Decimal("0.152"),
            output_usd_per_million_tokens=Decimal("0.287"),
            pricing_revision="watch-rw3-update-thread-fake-v1",
        )

    def generate_raw(
        self,
        *,
        system_prompt: str,
        user_prompt: str,
        temperature: float = 0.1,
        timeout_seconds: float | None = None,
        deadline_monotonic: float | None = None,
    ) -> GenerationResult:
        self.calls += 1
        self.timeout_seconds = timeout_seconds
        self.deadline_monotonic = deadline_monotonic
        return GenerationResult(
            content={},
            model=self.model,
            usage=GenerationUsage(
                input_tokens=100,
                output_tokens=20,
                estimated_cost_usd=Decimal("0"),
            ),
            elapsed_seconds=0.001,
            request_id="rw3-fake-request",
            raw_content=self.raw_completion,
            finish_reason=self.finish_reason,
        )


def test_update_thread_finish_reason_stop_commits_and_replays_cleanly(
    session_factory: sessionmaker[Session],
    snapshot_store: SnapshotStore,
    rw3_fixture: Fixture,
) -> None:
    _, created = _create_task(session_factory, rw3_fixture)
    hypothesis_id = uuid4()
    raw_completion = json.dumps(
        {
            "proposals": [
                {
                    "kind": "hypothesis_create",
                    "key": "finish-reason-stop",
                    "hypothesis_id": str(hypothesis_id),
                    "statement": "A normally completed generation is committed.",
                    "confidence": "low",
                }
            ]
        },
        separators=(",", ":"),
    )
    provider = _FakeUpdateThreadProvider(
        raw_completion,
        finish_reason="stop",
    )

    result = UpdateThreadWorker(
        session_factory, snapshot_store, provider
    ).run(created.task_id)

    assert result.proposals
    assert provider.calls == 1
    from core.world_memory import (
        load_model_update_thread_envelope,
        validate_model_update_thread_marker,
    )

    with session_factory() as session:
        task = session.get(Task, created.task_id)
        receipt = session.get(Event, result.receipt_event_id)
        marker = session.scalar(
            select(Event).where(
                Event.task_id == created.task_id,
                Event.type == "update_thread_committed",
            )
        )
        assert task is not None and task.status == "done"
        assert receipt is not None
        assert receipt.payload["finish_reason"] == "stop"
        assert marker is not None
        envelope = load_model_update_thread_envelope(
            session, task, result.attempt, snapshot_store
        )
        replayed = validate_model_update_thread_marker(
            session, task, envelope, marker, snapshot_store
        )
        assert replayed.replayed is True
        assert session.get(Hypothesis, hypothesis_id) is not None


@pytest.mark.parametrize(
    ("finish_reason", "expected_category", "expected_detail"),
    [
        ("length", "generation_truncated_length", "finish_reason=length"),
        ("content_filter", "generation_incomplete", "finish_reason=content_filter"),
    ],
)
def test_update_thread_incomplete_finish_reason_fails_without_world_memory_writes(
    session_factory: sessionmaker[Session],
    snapshot_store: SnapshotStore,
    rw3_fixture: Fixture,
    finish_reason: str,
    expected_category: str,
    expected_detail: str,
) -> None:
    _, created = _create_task(session_factory, rw3_fixture)
    hypothesis_id = uuid4()
    raw_completion = json.dumps(
        {
            "proposals": [
                {
                    "kind": "hypothesis_create",
                    "key": "must-not-commit-truncated-output",
                    "hypothesis_id": str(hypothesis_id),
                    "statement": (
                        "This JSON is valid but its generation was incomplete."
                    ),
                    "confidence": "low",
                }
            ]
        },
        separators=(",", ":"),
    )
    provider = _FakeUpdateThreadProvider(
        raw_completion,
        finish_reason=finish_reason,
    )

    with pytest.raises(UpdateThreadWorkerError) as caught:
        UpdateThreadWorker(
            session_factory, snapshot_store, provider
        ).run(created.task_id)

    assert caught.value.reason == "update_thread_model_output_invalid"
    assert caught.value.retryable is False
    assert caught.value.diagnostic == {
        "category": expected_category,
        "proposal_index": None,
        "proposal_key": None,
        "detail": expected_detail,
    }
    with session_factory() as session:
        task = session.get(Task, created.task_id)
        receipt = session.scalar(
            select(Event).where(
                Event.task_id == created.task_id,
                Event.type == RECEIPT_EVENT_TYPE,
            )
        )
        diagnostic = session.scalar(
            select(Event).where(
                Event.task_id == created.task_id,
                Event.type == OUTPUT_REJECTED_EVENT_TYPE,
            )
        )
        charge = session.scalar(
            select(TaskGenerationCharge).where(
                TaskGenerationCharge.task_id == created.task_id
            )
        )
        assert task is not None and task.status == "failed"
        assert receipt is not None
        assert receipt.payload["finish_reason"] == finish_reason
        assert receipt.payload["raw_completion_text"] == raw_completion
        assert diagnostic is not None
        assert diagnostic.payload["category"] == expected_category
        assert diagnostic.payload["detail"] == expected_detail
        assert raw_completion not in json.dumps(diagnostic.payload)
        assert charge is not None and charge.status == "reconciled"
        assert session.scalar(
            select(Event.id).where(
                Event.task_id == created.task_id,
                Event.type == PROPOSALS_EVENT_TYPE,
            )
        ) is None
        assert session.get(Hypothesis, hypothesis_id) is None
        assert session.scalar(
            select(EvidenceLink.id).where(
                EvidenceLink.originating_task_id == created.task_id
            )
        ) is None
        assert session.scalar(
            select(ConfidenceChange.id).where(
                ConfidenceChange.created_by_task_id == created.task_id
            )
        ) is None
        assert session.scalar(
            select(Event.id).where(
                Event.task_id == created.task_id,
                Event.type.in_(
                    (
                        "update_thread_committed",
                        "update_thread_rejected",
                        "update_thread_proposal_accepted",
                        "update_thread_proposal_rejected",
                    )
                ),
            )
        ) is None


def test_update_thread_rejects_non_uuid_confidence_change_evidence_reference(
    session_factory: sessionmaker[Session],
    snapshot_store: SnapshotStore,
    rw3_fixture: Fixture,
) -> None:
    hypothesis_id, evidence_id = _seed_hypothesis_and_link(
        session_factory, rw3_fixture
    )
    _, created = _create_task(session_factory, rw3_fixture)
    raw_completion = json.dumps(
        {
            "proposals": [
                {
                    "kind": "confidence_change",
                    "key": "invalid-evidence-link-id",
                    "hypothesis_id": str(hypothesis_id),
                    "evidence_link_id": "not-a-uuid",
                    "to_confidence": "moderate",
                }
            ]
        },
        separators=(",", ":"),
    )
    provider = _FakeUpdateThreadProvider(raw_completion)

    with pytest.raises(UpdateThreadWorkerError) as caught:
        UpdateThreadWorker(
            session_factory, snapshot_store, provider
        ).run(created.task_id)

    assert caught.value.reason == "update_thread_model_output_invalid"
    assert caught.value.diagnostic is not None
    assert caught.value.diagnostic["category"] == "pydantic_validation_error"
    with session_factory() as session:
        task = session.get(Task, created.task_id)
        hypothesis = session.get(Hypothesis, hypothesis_id)
        evidence = session.get(EvidenceLink, evidence_id)
        revision = session.scalar(
            select(Team.world_memory_revision).where(
                Team.id == rw3_fixture.team_id
            )
        )
        assert task is not None and task.status == "failed"
        assert hypothesis is not None and hypothesis.confidence == "low"
        assert evidence is not None
        assert evidence.originating_task_id == rw3_fixture.source_task_id
        assert revision == 0
        assert session.scalar(
            select(Event.id).where(
                Event.task_id == created.task_id,
                Event.type == PROPOSALS_EVENT_TYPE,
            )
        ) is None
        assert session.scalar(
            select(EvidenceLink.id).where(
                EvidenceLink.originating_task_id == created.task_id
            )
        ) is None
        assert session.scalar(
            select(ConfidenceChange.id).where(
                ConfidenceChange.created_by_task_id == created.task_id
            )
        ) is None


def test_update_thread_rejects_dangling_uuid_confidence_change_evidence_reference(
    session_factory: sessionmaker[Session],
    snapshot_store: SnapshotStore,
    rw3_fixture: Fixture,
) -> None:
    hypothesis_id, existing_evidence_id = _seed_hypothesis_and_link(
        session_factory, rw3_fixture
    )
    dangling_evidence_id = uuid4()
    assert dangling_evidence_id != existing_evidence_id
    _, created = _create_task(session_factory, rw3_fixture)
    raw_completion = json.dumps(
        {
            "proposals": [
                {
                    "kind": "confidence_change",
                    "key": "dangling-evidence-link-id",
                    "hypothesis_id": str(hypothesis_id),
                    "evidence_link_id": str(dangling_evidence_id),
                    "to_confidence": "moderate",
                }
            ]
        },
        separators=(",", ":"),
    )
    provider = _FakeUpdateThreadProvider(raw_completion)
    with session_factory() as session:
        before = session.get(Hypothesis, hypothesis_id)
        assert before is not None
        before_confidence = before.confidence
        before_touched = before.last_touched_at
        revision_before = session.scalar(
            select(Team.world_memory_revision).where(
                Team.id == rw3_fixture.team_id
            )
        )
        assert session.get(EvidenceLink, dangling_evidence_id) is None

    UpdateThreadWorker(session_factory, snapshot_store, provider).run(
        created.task_id
    )

    assert provider.calls == 1
    with session_factory() as session:
        task = session.get(Task, created.task_id)
        hypothesis = session.get(Hypothesis, hypothesis_id)
        rejection = session.scalar(
            select(Event).where(
                Event.task_id == created.task_id,
                Event.type == "update_thread_proposal_rejected",
            )
        )
        assert task is not None and task.status == "failed"
        assert hypothesis is not None
        assert hypothesis.confidence == before_confidence
        assert hypothesis.last_touched_at == before_touched
        assert rejection is not None
        assert rejection.payload["reason"] == (
            "confidence_evidence_not_for_hypothesis"
        )
        assert session.scalar(
            select(EvidenceLink.id).where(
                EvidenceLink.originating_task_id == created.task_id
            )
        ) is None
        assert session.scalar(
            select(ConfidenceChange.id).where(
                ConfidenceChange.created_by_task_id == created.task_id
            )
        ) is None
        assert session.scalar(
            select(Team.world_memory_revision).where(
                Team.id == rw3_fixture.team_id
            )
        ) == revision_before


def test_update_thread_snapshot_reference_mismatch_fails_closed_without_writes(
    session_factory: sessionmaker[Session],
    snapshot_store: SnapshotStore,
    rw3_fixture: Fixture,
) -> None:
    hypothesis_id, _ = _seed_hypothesis_and_link(
        session_factory, rw3_fixture
    )
    _, created = _create_task(session_factory, rw3_fixture)
    raw_completion = json.dumps(
        {
            "proposals": [
                {
                    "kind": "evidence_link_add",
                    "key": "snapshot-reference-mismatch",
                    "hypothesis_id": str(hypothesis_id),
                    "source_kind": "signal",
                    "signal_id": str(rw3_fixture.signal_id),
                    "stance": "supports",
                    "quote_text": _QUOTE,
                    "snapshot_ref": "foreign-snapshot-reference",
                    "snapshot_hash": "sha256:" + ("0" * 64),
                }
            ]
        },
        separators=(",", ":"),
    )
    provider = _FakeUpdateThreadProvider(raw_completion)

    with pytest.raises(UpdateThreadWorkerError) as caught:
        UpdateThreadWorker(
            session_factory, snapshot_store, provider
        ).run(created.task_id)

    assert caught.value.reason == "update_thread_model_output_invalid"
    assert caught.value.retryable is False
    assert caught.value.diagnostic == {
        "category": "update_thread_snapshot_reference_invalid",
        "proposal_index": 0,
        "proposal_key": "snapshot-reference-mismatch",
        "detail": "snapshot_reference_mismatch",
    }
    with session_factory() as session:
        task = session.get(Task, created.task_id)
        diagnostic = session.scalar(
            select(Event).where(
                Event.task_id == created.task_id,
                Event.type == OUTPUT_REJECTED_EVENT_TYPE,
            )
        )
        assert task is not None and task.status == "failed"
        assert diagnostic is not None
        assert diagnostic.payload["category"] == (
            "update_thread_snapshot_reference_invalid"
        )
        assert diagnostic.payload["detail"] == "snapshot_reference_mismatch"
        assert raw_completion not in json.dumps(diagnostic.payload)
        assert session.scalar(
            select(Event.id).where(
                Event.task_id == created.task_id,
                Event.type == PROPOSALS_EVENT_TYPE,
            )
        ) is None
        assert session.scalar(
            select(EvidenceLink.id).where(
                EvidenceLink.originating_task_id == created.task_id
            )
        ) is None
        assert session.scalar(
            select(ConfidenceChange.id).where(
                ConfidenceChange.created_by_task_id == created.task_id
            )
        ) is None
        assert session.scalar(
            select(Team.world_memory_revision).where(
                Team.id == rw3_fixture.team_id
            )
        ) == 0


def test_provider_timeout_at_task_deadline_is_terminal_and_keeps_charge_unknown(
    session_factory: sessionmaker[Session],
    snapshot_store: SnapshotStore,
    rw3_fixture: Fixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    clock = {"now": 100.0}
    monkeypatch.setattr(
        worker_module, "time", SimpleNamespace(monotonic=lambda: clock["now"])
    )

    class _DeadlineTimeoutProvider(_FakeUpdateThreadProvider):
        def generate_raw(
            self,
            *,
            system_prompt: str,
            user_prompt: str,
            temperature: float = 0.1,
            timeout_seconds: float | None = None,
            deadline_monotonic: float | None = None,
        ) -> GenerationResult:
            self.calls += 1
            self.timeout_seconds = timeout_seconds
            self.deadline_monotonic = deadline_monotonic
            assert deadline_monotonic is not None
            clock["now"] = deadline_monotonic
            raise GenerationProviderError(
                "cloudflare_connection_or_timeout",
                retryable=True,
            )

    _, created = _create_task(session_factory, rw3_fixture)
    provider = _DeadlineTimeoutProvider('{"proposals":[]}')

    with pytest.raises(
        UpdateThreadWorkerError,
        match="update_thread_deadline_exceeded",
    ):
        UpdateThreadWorker(
            session_factory,
            snapshot_store,
            provider,
            runtime=_FixedAdmissionRuntime(session_factory, snapshot_store, 100.0),
        ).run(created.task_id)

    assert provider.calls == 1
    assert provider.timeout_seconds == 30.0
    assert provider.deadline_monotonic == 145.0
    with session_factory() as session:
        task = session.get(Task, created.task_id)
        charge = session.scalar(
            select(TaskGenerationCharge).where(
                TaskGenerationCharge.task_id == created.task_id
            )
        )
        failed = session.scalar(
            select(Event).where(
                Event.task_id == created.task_id,
                Event.type == "task_failed",
            )
        )
        terminal_attempt_failed = session.scalar(
            select(Event).where(
                Event.task_id == created.task_id,
                Event.type == "task_attempt_failed",
            )
        )
        retry_events = list(
            session.scalars(
                select(Event).where(
                    Event.task_id == created.task_id,
                    Event.type == "task_retry_scheduled",
                )
            )
        )
        durable_generation_events = list(
            session.scalars(
                select(Event).where(
                    Event.task_id == created.task_id,
                    Event.type.in_(
                        [
                            RECEIPT_EVENT_TYPE,
                            PROPOSALS_EVENT_TYPE,
                            "update_thread_committed",
                            "update_thread_rejected",
                        ]
                    ),
                )
            )
        )
        assert task is not None and task.status == "failed"
        assert task.attempt_count == 1
        assert charge is not None and charge.status == "unknown"
        assert failed is not None
        assert failed.payload["failure_reason"] == "update_thread_deadline_exceeded"
        assert terminal_attempt_failed is not None
        assert retry_events == []
        assert durable_generation_events == []


def test_update_thread_worker_caps_provider_timeout_at_thirty_seconds(
    session_factory: sessionmaker[Session],
    snapshot_store: SnapshotStore,
    rw3_fixture: Fixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    clock = {"now": 100.0}
    monkeypatch.setattr(
        worker_module, "time", SimpleNamespace(monotonic=lambda: clock["now"])
    )
    _, created = _create_task(session_factory, rw3_fixture)
    provider = _FakeUpdateThreadProvider('{"proposals":[]}')

    UpdateThreadWorker(
        session_factory,
        snapshot_store,
        provider,
        runtime=_FixedAdmissionRuntime(session_factory, snapshot_store, 100.0),
    ).run(created.task_id)

    assert provider.calls == 1
    assert provider.timeout_seconds == 30.0
    assert provider.deadline_monotonic == 145.0


def test_update_thread_worker_passes_live_provider_timeout_up_to_600_seconds(
    session_factory: sessionmaker[Session],
    snapshot_store: SnapshotStore,
    rw3_fixture: Fixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    clock = {"now": 100.0}
    monkeypatch.setattr(
        worker_module, "time", SimpleNamespace(monotonic=lambda: clock["now"])
    )
    _, created = _create_task(session_factory, rw3_fixture)
    with session_factory.begin() as session:
        task = session.get(Task, created.task_id)
        assert task is not None
        task.budget = {
            "max_tool_calls": 0,
            "max_cost_usd": 0.05,
            "deadline_seconds": 600,
        }

    provider = _FakeUpdateThreadProvider('{"proposals":[]}')
    UpdateThreadWorker(
        session_factory,
        snapshot_store,
        provider,
        runtime=_FixedAdmissionRuntime(session_factory, snapshot_store, 100.0),
    ).run(created.task_id)

    assert provider.calls == 1
    assert provider.timeout_seconds == 600.0
    assert provider.deadline_monotonic == 700.0
    assert TASK_BUDGET == {
        "max_tool_calls": 0,
        "max_cost_usd": 0.02,
        "deadline_seconds": 45,
    }


def test_update_thread_worker_provider_timeout_is_capped_by_remaining_deadline(
    session_factory: sessionmaker[Session],
    snapshot_store: SnapshotStore,
    rw3_fixture: Fixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    clock = {"now": 100.0}
    monkeypatch.setattr(
        worker_module, "time", SimpleNamespace(monotonic=lambda: clock["now"])
    )
    _, created = _create_task(session_factory, rw3_fixture)

    class _AdvancingCostService(TaskGenerationCostService):
        def reserve(
            self,
            task_id: UUID,
            quote: GenerationCostQuote,
            *,
            operation: str = "propose_strategy",
        ) -> GenerationCostReservation:
            reservation = super().reserve(
                task_id, quote, operation=operation
            )
            clock["now"] = 137.0
            return reservation

    provider = _FakeUpdateThreadProvider('{"proposals":[]}')
    worker = UpdateThreadWorker(
        session_factory,
        snapshot_store,
        provider,
        runtime=_FixedAdmissionRuntime(session_factory, snapshot_store, 100.0),
        cost_service=_AdvancingCostService(session_factory),
    )

    worker.run(created.task_id)

    assert provider.calls == 1
    assert provider.timeout_seconds == 8.0


def test_update_thread_worker_does_not_invoke_provider_after_deadline(
    session_factory: sessionmaker[Session],
    snapshot_store: SnapshotStore,
    rw3_fixture: Fixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    clock = {"now": 100.0}
    monkeypatch.setattr(
        worker_module, "time", SimpleNamespace(monotonic=lambda: clock["now"])
    )
    _, created = _create_task(session_factory, rw3_fixture)

    class _ExpiredCostService(TaskGenerationCostService):
        def reserve(
            self,
            task_id: UUID,
            quote: GenerationCostQuote,
            *,
            operation: str = "propose_strategy",
        ) -> GenerationCostReservation:
            reservation = super().reserve(
                task_id, quote, operation=operation
            )
            clock["now"] = 146.0
            return reservation

    provider = _FakeUpdateThreadProvider('{"proposals":[]}')
    worker = UpdateThreadWorker(
        session_factory,
        snapshot_store,
        provider,
        runtime=_FixedAdmissionRuntime(session_factory, snapshot_store, 100.0),
        cost_service=_ExpiredCostService(session_factory),
    )

    with pytest.raises(
        UpdateThreadWorkerError, match="update_thread_deadline_exceeded"
    ):
        worker.run(created.task_id)

    assert provider.calls == 0
    with session_factory() as session:
        task = session.get(Task, created.task_id)
        charge = session.scalar(
            select(TaskGenerationCharge).where(
                TaskGenerationCharge.task_id == created.task_id
            )
        )
        assert task is not None and task.status == "failed"
        assert charge is not None and charge.status == "unknown"


def test_update_thread_worker_discards_provider_result_returned_after_deadline(
    session_factory: sessionmaker[Session],
    snapshot_store: SnapshotStore,
    rw3_fixture: Fixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    clock = {"now": 100.0}
    monkeypatch.setattr(
        worker_module, "time", SimpleNamespace(monotonic=lambda: clock["now"])
    )

    class _LateProvider(_FakeUpdateThreadProvider):
        def generate_raw(
            self,
            *,
            system_prompt: str,
            user_prompt: str,
            temperature: float = 0.1,
            timeout_seconds: float | None = None,
            deadline_monotonic: float | None = None,
        ) -> GenerationResult:
            result = super().generate_raw(
                system_prompt=system_prompt,
                user_prompt=user_prompt,
                temperature=temperature,
                timeout_seconds=timeout_seconds,
            )
            clock["now"] = 146.0
            return result

    _, created = _create_task(session_factory, rw3_fixture)
    provider = _LateProvider('{"proposals":[]}')
    with pytest.raises(
        UpdateThreadWorkerError, match="update_thread_deadline_exceeded"
    ):
        UpdateThreadWorker(
            session_factory,
            snapshot_store,
            provider,
            runtime=_FixedAdmissionRuntime(session_factory, snapshot_store, 100.0),
        ).run(created.task_id)

    assert provider.calls == 1
    with session_factory() as session:
        task = session.get(Task, created.task_id)
        receipt = session.scalar(
            select(Event).where(
                Event.task_id == created.task_id,
                Event.type == RECEIPT_EVENT_TYPE,
            )
        )
        proposals = session.scalar(
            select(Event).where(
                Event.task_id == created.task_id,
                Event.type == PROPOSALS_EVENT_TYPE,
            )
        )
        marker = session.scalar(
            select(Event).where(
                Event.task_id == created.task_id,
                Event.type == "update_thread_committed",
            )
        )
        charge = session.scalar(
            select(TaskGenerationCharge).where(
                TaskGenerationCharge.task_id == created.task_id
            )
        )
        assert task is not None and task.status == "failed"
        assert receipt is None
        assert proposals is None
        assert marker is None
        assert charge is not None and charge.status == "unknown"


def test_update_thread_worker_checks_deadline_after_parsing(
    session_factory: sessionmaker[Session],
    snapshot_store: SnapshotStore,
    rw3_fixture: Fixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    clock = {"now": 100.0}
    monkeypatch.setattr(
        worker_module, "time", SimpleNamespace(monotonic=lambda: clock["now"])
    )

    original_parser = worker_module._parse_model_response

    def late_parser(raw_completion: str):
        parsed = original_parser(raw_completion)
        clock["now"] = 146.0
        return parsed

    monkeypatch.setattr(worker_module, "_parse_model_response", late_parser)
    _, created = _create_task(session_factory, rw3_fixture)
    provider = _FakeUpdateThreadProvider('{"proposals":[]}')

    with pytest.raises(
        UpdateThreadWorkerError, match="update_thread_deadline_exceeded"
    ):
        UpdateThreadWorker(
            session_factory,
            snapshot_store,
            provider,
            runtime=_FixedAdmissionRuntime(session_factory, snapshot_store, 100.0),
        ).run(created.task_id)

    assert provider.calls == 1
    with session_factory() as session:
        task = session.get(Task, created.task_id)
        proposals = session.scalar(
            select(Event).where(
                Event.task_id == created.task_id,
                Event.type == PROPOSALS_EVENT_TYPE,
            )
        )
        assert task is not None and task.status == "failed"
        assert proposals is None


def test_update_thread_worker_rechecks_deadline_after_commit_lock(
    session_factory: sessionmaker[Session],
    snapshot_store: SnapshotStore,
    rw3_fixture: Fixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    clock = {"now": 100.0}
    monkeypatch.setattr(
        worker_module, "time", SimpleNamespace(monotonic=lambda: clock["now"])
    )
    _, created = _create_task(session_factory, rw3_fixture)
    provider = _FakeUpdateThreadProvider('{"proposals":[]}')
    worker = UpdateThreadWorker(
        session_factory,
        snapshot_store,
        provider,
        runtime=_FixedAdmissionRuntime(session_factory, snapshot_store, 100.0),
    )
    original_check = worker._check_deadline
    checks = {"count": 0}

    def expire_at_commit_gate(deadline: float) -> None:
        checks["count"] += 1
        if checks["count"] == 12:
            clock["now"] = 146.0
        original_check(deadline)

    monkeypatch.setattr(worker, "_check_deadline", expire_at_commit_gate)

    with pytest.raises(
        UpdateThreadProposalPersistencePending,
        match="update_thread_deadline_commit_recovery_pending",
    ):
        worker.run(created.task_id)

    assert provider.calls == 1
    assert checks["count"] == 12
    with session_factory() as session:
        task = session.get(Task, created.task_id)
        proposals = session.scalar(
            select(Event).where(
                Event.task_id == created.task_id,
                Event.type == PROPOSALS_EVENT_TYPE,
            )
        )
        marker = session.scalar(
            select(Event).where(
                Event.task_id == created.task_id,
                Event.type == "update_thread_committed",
            )
        )
        assert task is not None and task.status == "running"
        assert proposals is not None
        assert marker is None


def test_update_thread_worker_leaves_persisted_proposals_for_recovery_after_deadline(
    session_factory: sessionmaker[Session],
    snapshot_store: SnapshotStore,
    rw3_fixture: Fixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    clock = {"now": 100.0}
    monkeypatch.setattr(
        worker_module, "time", SimpleNamespace(monotonic=lambda: clock["now"])
    )
    _, created = _create_task(session_factory, rw3_fixture)
    provider = _FakeUpdateThreadProvider('{"proposals":[]}')

    worker = UpdateThreadWorker(
        session_factory,
        snapshot_store,
        provider,
        runtime=_FixedAdmissionRuntime(session_factory, snapshot_store, 100.0),
    )
    record_proposals = worker._record_proposals

    def record_then_expire(*args: object, **kwargs: object):
        result = record_proposals(*args, **kwargs)
        clock["now"] = 146.0
        return result

    monkeypatch.setattr(worker, "_record_proposals", record_then_expire)

    with pytest.raises(
        UpdateThreadProposalPersistencePending,
        match="update_thread_deadline_commit_recovery_pending",
    ):
        worker.run(created.task_id)

    assert provider.calls == 1
    with session_factory() as session:
        task = session.get(Task, created.task_id)
        proposals = session.scalar(
            select(Event).where(
                Event.task_id == created.task_id,
                Event.type == PROPOSALS_EVENT_TYPE,
            )
        )
        marker = session.scalar(
            select(Event).where(
                Event.task_id == created.task_id,
                Event.type == "update_thread_committed",
            )
        )
        assert task is not None and task.status == "running"
        assert proposals is not None
        assert marker is None


@pytest.mark.parametrize(
    "deadline_check",
    [7, 8, 10],
)
def test_update_thread_worker_rechecks_deadline_during_proposal_persistence(
    session_factory: sessionmaker[Session],
    snapshot_store: SnapshotStore,
    rw3_fixture: Fixture,
    monkeypatch: pytest.MonkeyPatch,
    deadline_check: int,
) -> None:
    clock = {"now": 100.0}
    monkeypatch.setattr(
        worker_module, "time", SimpleNamespace(monotonic=lambda: clock["now"])
    )
    _, created = _create_task(session_factory, rw3_fixture)
    provider = _FakeUpdateThreadProvider('{"proposals":[]}')
    worker = UpdateThreadWorker(
        session_factory,
        snapshot_store,
        provider,
        runtime=_FixedAdmissionRuntime(session_factory, snapshot_store, 100.0),
    )
    original_check = worker._check_deadline
    checks = {"count": 0}

    def expire_during_proposal_persistence(deadline: float) -> None:
        checks["count"] += 1
        if checks["count"] == deadline_check:
            clock["now"] = 146.0
        original_check(deadline)

    monkeypatch.setattr(
        worker, "_check_deadline", expire_during_proposal_persistence
    )

    with pytest.raises(
        UpdateThreadWorkerError, match="update_thread_deadline_exceeded"
    ):
        worker.run(created.task_id)

    assert checks["count"] == deadline_check
    assert provider.calls == 1
    with session_factory() as session:
        task = session.get(Task, created.task_id)
        receipt = session.scalar(
            select(Event).where(
                Event.task_id == created.task_id,
                Event.type == RECEIPT_EVENT_TYPE,
            )
        )
        proposals = session.scalar(
            select(Event).where(
                Event.task_id == created.task_id,
                Event.type == PROPOSALS_EVENT_TYPE,
            )
        )
        charge = session.scalar(
            select(TaskGenerationCharge).where(
                TaskGenerationCharge.task_id == created.task_id
            )
        )
        assert task is not None and task.status == "failed"
        assert receipt is not None
        assert proposals is None
        assert charge is not None and charge.status == "reconciled"


@pytest.mark.parametrize("proposal_seconds", [45, 46])
def test_update_thread_recovery_rejects_proposal_event_persisted_at_or_after_deadline(
    session_factory: sessionmaker[Session],
    snapshot_store: SnapshotStore,
    rw3_fixture: Fixture,
    monkeypatch: pytest.MonkeyPatch,
    proposal_seconds: int,
) -> None:
    clock = {"now": 100.0}
    monkeypatch.setattr(
        worker_module, "time", SimpleNamespace(monotonic=lambda: clock["now"])
    )
    _, created = _create_task(session_factory, rw3_fixture)
    proposal_values = [
        {
            "kind": "hypothesis_create",
            "key": "late",
            "hypothesis_id": str(uuid4()),
            "statement": "A proposal persisted after the Task deadline.",
            "confidence": "low",
        }
    ]
    provider = _FakeUpdateThreadProvider(
        json.dumps({"proposals": proposal_values}, separators=(",", ":"))
    )
    worker = UpdateThreadWorker(
        session_factory,
        snapshot_store,
        provider,
        runtime=_FixedAdmissionRuntime(session_factory, snapshot_store, 100.0),
    )
    record_proposals = worker._record_proposals

    def record_then_expire(*args: object, **kwargs: object):
        result = record_proposals(*args, **kwargs)
        clock["now"] = 146.0
        return result

    monkeypatch.setattr(worker, "_record_proposals", record_then_expire)
    with pytest.raises(
        UpdateThreadProposalPersistencePending,
        match="update_thread_deadline_commit_recovery_pending",
    ):
        worker.run(created.task_id)

    with session_factory.begin() as session:
        started = session.scalar(
            select(Event.created_at).where(
                Event.task_id == created.task_id,
                Event.type == "task_started",
            )
        )
        proposal_event = session.scalar(
            select(Event).where(
                Event.task_id == created.task_id,
                Event.type == PROPOSALS_EVENT_TYPE,
            )
        )
        assert started is not None
        assert proposal_event is not None
        proposal_event.created_at = started + timedelta(seconds=proposal_seconds)

    recovered = TaskRuntime(
        session_factory, snapshot_store
    ).recover_interrupted(now=started + timedelta(seconds=61))

    assert recovered.failed == (created.task_id,)
    assert provider.calls == 1
    with session_factory() as session:
        task = session.get(Task, created.task_id)
        assert task is not None and task.status == "failed"
        assert session.scalar(
            select(Hypothesis.id).where(
                Hypothesis.team_id == rw3_fixture.team_id
            )
        ) is None
        assert session.scalar(
            select(Event).where(
                Event.task_id == created.task_id,
                Event.type == "update_thread_committed",
            )
        ) is None
        assert session.scalar(
            select(Event).where(
                Event.task_id == created.task_id,
                Event.type.in_(
                    (
                        "update_thread_proposal_accepted",
                        "update_thread_proposal_rejected",
                        "update_thread_committed",
                        "update_thread_rejected",
                    )
                ),
            )
        ) is None


@pytest.mark.parametrize(
    "tamper",
    [
        "attempt_zero",
        "attempt_negative",
        "attempt_boolean",
        "duplicate",
        "malformed",
        "future",
        "finish_reason_boolean",
        "finish_reason_integer",
        "finish_reason_empty",
        "finish_reason_whitespace",
        "unknown_key",
    ],
)
def test_update_thread_receipt_history_validation_rejects_invalid_history(
    session_factory: sessionmaker[Session],
    snapshot_store: SnapshotStore,
    rw3_fixture: Fixture,
    tamper: str,
) -> None:
    from core.world_memory import (
        WorldMemoryError,
        _validate_update_thread_receipt_history,
    )

    _, created = _create_task(session_factory, rw3_fixture)
    UpdateThreadWorker(
        session_factory, snapshot_store, _FakeUpdateThreadProvider('{"proposals":[]}')
    ).run(created.task_id)

    with session_factory.begin() as session:
        task = session.get(Task, created.task_id)
        assert task is not None
        receipt = session.scalar(
            select(Event).where(
                Event.task_id == created.task_id,
                Event.type == RECEIPT_EVENT_TYPE,
            )
        )
        assert receipt is not None
        payload = dict(receipt.payload)
        if tamper == "attempt_zero":
            payload["attempt"] = 0
        elif tamper == "attempt_negative":
            payload["attempt"] = -1
        elif tamper == "attempt_boolean":
            payload["attempt"] = True
        elif tamper == "malformed":
            payload.pop("raw_completion_text")
        elif tamper == "future":
            payload["attempt"] = task.attempt_count + 1
        elif tamper == "finish_reason_boolean":
            payload["finish_reason"] = True
        elif tamper == "finish_reason_integer":
            payload["finish_reason"] = 1
        elif tamper == "finish_reason_empty":
            payload["finish_reason"] = ""
        elif tamper == "finish_reason_whitespace":
            payload["finish_reason"] = "  \n "
        elif tamper == "unknown_key":
            payload["unexpected"] = "must be rejected"
        elif tamper == "duplicate":
            session.add(
                Event(
                    id=uuid4(),
                    task_id=created.task_id,
                    type=RECEIPT_EVENT_TYPE,
                    payload=payload,
                    created_at=datetime.now(timezone.utc),
                )
            )
        if tamper != "duplicate":
            session.execute(
                update(Event).where(Event.id == receipt.id).values(payload=payload)
            )

        with pytest.raises(WorldMemoryError):
            _validate_update_thread_receipt_history(session, task)


def test_update_thread_legacy_receipt_without_finish_reason_replays_cleanly(
    session_factory: sessionmaker[Session],
    snapshot_store: SnapshotStore,
    rw3_fixture: Fixture,
) -> None:
    from core.world_memory import (
        load_model_update_thread_envelope,
        validate_model_update_thread_marker,
    )

    _, created = _create_task(session_factory, rw3_fixture)
    hypothesis_id = uuid4()
    raw_completion = json.dumps(
        {
            "proposals": [
                {
                    "kind": "hypothesis_create",
                    "key": "legacy-receipt-replay",
                    "hypothesis_id": str(hypothesis_id),
                    "statement": "Historical receipts remain replayable.",
                    "confidence": "low",
                }
            ]
        },
        separators=(",", ":"),
    )
    result = UpdateThreadWorker(
        session_factory,
        snapshot_store,
        _FakeUpdateThreadProvider(raw_completion),
    ).run(created.task_id)

    with session_factory.begin() as session:
        receipt = session.get(Event, result.receipt_event_id)
        assert receipt is not None
        payload = dict(receipt.payload)
        payload.pop("finish_reason")
        session.execute(
            update(Event).where(Event.id == receipt.id).values(payload=payload)
        )

    with session_factory() as session:
        task = session.get(Task, created.task_id)
        marker = session.scalar(
            select(Event).where(
                Event.task_id == created.task_id,
                Event.type == "update_thread_committed",
            )
        )
        assert task is not None
        assert marker is not None
        envelope = load_model_update_thread_envelope(
            session, task, result.attempt, snapshot_store
        )
        replayed = validate_model_update_thread_marker(
            session, task, envelope, marker, snapshot_store
        )
        assert replayed.replayed is True
        assert session.get(Hypothesis, hypothesis_id) is not None


def test_update_thread_task_contract_keeps_two_cent_budget_and_three_starts() -> None:
    assert TASK_BUDGET["max_cost_usd"] == 0.02
    assert MAX_ATTEMPTS == 3


def test_update_thread_worker_counts_reconciled_and_unknown_charges_before_next_call(
    session_factory: sessionmaker[Session],
    snapshot_store: SnapshotStore,
    rw3_fixture: Fixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # The production contract's $0.02 ceiling is intentionally non-binding
    # under the three-start maximum quote. A smaller test-only ceiling makes
    # the cumulative-exhaustion branch reachable without changing production
    # policy or the accepted Task shape.
    test_budget = {
        **TASK_BUDGET,
        "max_cost_usd": 0.0099,
    }
    monkeypatch.setattr("core.update_thread.TASK_BUDGET", test_budget)
    _, created = _create_task(session_factory, rw3_fixture)
    with session_factory.begin() as session:
        task = session.get(Task, created.task_id)
        assert task is not None
        task.budget = test_budget

    class _RetryableRuntime(TaskRuntime):
        def report_failure(self, failure: FailureObservation) -> FailureResult:
            return super().report_failure(
                FailureObservation(
                    task_id=failure.task_id,
                    attempt=failure.attempt,
                    observed_at=failure.observed_at,
                    reason=failure.reason,
                    retryable=True,
                )
            )

    class _CumulativeCostProvider(_FakeUpdateThreadProvider):
        def maximum_request_cost(
            self, *, system_prompt: str, user_prompt: str
        ) -> GenerationCostQuote:
            return GenerationCostQuote(
                provider=self.provider_name,
                model=self.model,
                maximum_input_tokens=31_872,
                maximum_output_tokens=128,
                input_usd_per_million_tokens=Decimal("0.152"),
                output_usd_per_million_tokens=Decimal("0.287"),
                pricing_revision="watch-rw3-update-thread-fake-v1",
            )

        def generate_raw(
            self,
            *,
            system_prompt: str,
            user_prompt: str,
            temperature: float = 0.1,
            timeout_seconds: float | None = None,
            deadline_monotonic: float | None = None,
        ) -> GenerationResult:
            self.calls += 1
            if self.calls == 1:
                return GenerationResult(
                    content={},
                    model=self.model,
                    usage=GenerationUsage(
                        input_tokens=31_872,
                        output_tokens=128,
                        estimated_cost_usd=Decimal("0"),
                    ),
                    elapsed_seconds=0.001,
                    request_id="rw3-cost-reconciled",
                    raw_content="not-json",
                )
            if self.calls == 2:
                raise GenerationProviderError(
                    "provider_temporarily_unavailable",
                    retryable=True,
                )
            raise AssertionError("provider_invoked_after_budget_exhaustion")

    provider = _CumulativeCostProvider('{"proposals":[]}')
    worker = UpdateThreadWorker(
        session_factory,
        snapshot_store,
        provider,
        runtime=_RetryableRuntime(session_factory, snapshot_store),
    )

    with pytest.raises(
        UpdateThreadWorkerError, match="update_thread_model_output_invalid"
    ):
        worker.run(created.task_id)
    with pytest.raises(
        UpdateThreadWorkerError, match="provider_temporarily_unavailable"
    ):
        worker.run(created.task_id)
    with pytest.raises(
        UpdateThreadWorkerError, match="task_generation_budget_exhausted"
    ):
        worker.run(created.task_id)

    assert provider.calls == 2
    with session_factory() as session:
        task = session.get(Task, created.task_id)
        charges = list(
            session.scalars(
                select(TaskGenerationCharge)
                .where(TaskGenerationCharge.task_id == created.task_id)
                .order_by(TaskGenerationCharge.attempt_count)
            )
        )
        assert task is not None
        assert task.status == "failed"
        assert task.attempt_count == 3
        assert len(charges) == 2
        assert [charge.attempt_count for charge in charges] == [1, 2]
        assert [charge.operation for charge in charges] == [
            "update_thread",
            "update_thread",
        ]
        assert charges[0].status == "reconciled"
        assert charges[0].accounted_cost_usd == charges[0].reserved_cost_usd
        assert charges[1].status == "unknown"
        assert charges[1].accounted_cost_usd is None
        assert charges[1].reserved_cost_usd == charges[0].reserved_cost_usd
        cumulative_exposure = sum(
            (
                charge.accounted_cost_usd
                if charge.accounted_cost_usd is not None
                else charge.reserved_cost_usd
                for charge in charges
            ),
            start=Decimal("0"),
        )
        next_reservation = charges[0].reserved_cost_usd
        assert cumulative_exposure <= Decimal("0.0099")
        assert cumulative_exposure + next_reservation > Decimal("0.0099")
        assert session.scalar(
            select(Hypothesis.id).where(Hypothesis.team_id == rw3_fixture.team_id)
        ) is None
        assert session.scalar(
            select(EvidenceLink.id).where(
                EvidenceLink.team_id == rw3_fixture.team_id
            )
        ) is None
        assert session.scalar(
            select(Event).where(
                Event.task_id == created.task_id,
                Event.type == PROPOSALS_EVENT_TYPE,
            )
        ) is None
        assert session.scalar(
            select(Event).where(
                Event.task_id == created.task_id,
                Event.type == "update_thread_committed",
            )
        ) is None




def test_update_thread_worker_records_context_identity_and_empty_proposal_set(
    session_factory: sessionmaker[Session],
    snapshot_store: SnapshotStore,
    rw3_fixture: Fixture,
) -> None:
    _, created = _create_task(session_factory, rw3_fixture)
    provider = _FakeUpdateThreadProvider('{"proposals":[]}')
    worker = UpdateThreadWorker(
        session_factory, snapshot_store, provider
    )

    result = worker.run(created.task_id)

    assert provider.calls == 1
    assert result.proposals == ()
    assert result.reconciliation.status == "reconciled"
    with session_factory() as session:
        receipt = session.get(Event, result.receipt_event_id)
        proposal_event = session.get(Event, result.proposals_event_id)
        charge = session.get(TaskGenerationCharge, result.charge_id)
        context_event = session.get(Event, result.context.event_id)
        task = session.get(Task, created.task_id)
        assert receipt is not None
        assert proposal_event is not None
        assert charge is not None
        assert context_event is not None
        assert task is not None
        identity = {
            "context_event_id": str(context_event.id),
            "context_snapshot_ref": context_event.payload["snapshot_ref"],
            "context_content_hash": context_event.payload["content_hash"],
        }
        assert {
            key: receipt.payload[key] for key in identity
        } == identity
        assert {
            key: proposal_event.payload[key] for key in identity
        } == identity
        assert receipt.payload["raw_completion_text"] == '{"proposals":[]}'
        assert receipt.payload["actor_type"] == "model_worker"
        assert receipt.payload["operation"] == "update_thread"
        assert proposal_event.payload["proposals"] == []
        assert proposal_event.payload["proposal_fingerprint"] == (
            result.proposal_fingerprint
        )
        assert charge.operation == "update_thread"
        assert charge.status == "reconciled"
        assert task.status == "done"
        assert task.attempt_count == 1
        outcome = session.scalar(
            select(Outcome).where(
                Outcome.recorded_by_task_id == created.task_id,
                Outcome.outcome_type == "task_execution",
            )
        )
        completed_event = session.scalar(
            select(Event).where(
                Event.task_id == created.task_id,
                Event.type == "task_completed",
            )
        )
        assert outcome is not None
        assert completed_event is not None
        assert completed_event.payload["result_category"] == "success_no_change"
        assert session.scalar(
            select(Event).where(
                Event.task_id == created.task_id,
                Event.type == "update_thread_committed",
            )
        ) is None
        assert session.scalar(
            select(Hypothesis).where(Hypothesis.team_id == rw3_fixture.team_id)
        ) is None


def test_empty_proposal_recovery_finalizes_success_no_change(
    monkeypatch: pytest.MonkeyPatch,
    session_factory: sessionmaker[Session],
    snapshot_store: SnapshotStore,
    rw3_fixture: Fixture,
) -> None:
    _, created = _create_task(session_factory, rw3_fixture)
    provider = _FakeUpdateThreadProvider('{"proposals":[]}')
    worker = UpdateThreadWorker(session_factory, snapshot_store, provider)
    monkeypatch.setattr(worker._runtime, "finalize", lambda observation: None)

    result = worker.run(created.task_id)

    assert result.proposals == ()
    assert result.reconciliation.status == "reconciled"
    assert provider.calls == 1
    with session_factory() as session:
        task = session.get(Task, created.task_id)
        charge = session.scalar(
            select(TaskGenerationCharge).where(
                TaskGenerationCharge.task_id == created.task_id
            )
        )
        receipt = session.scalar(
            select(Event).where(
                Event.task_id == created.task_id,
                Event.type == RECEIPT_EVENT_TYPE,
            )
        )
        proposals = session.scalar(
            select(Event).where(
                Event.task_id == created.task_id,
                Event.type == PROPOSALS_EVENT_TYPE,
            )
        )
        started = session.scalar(
            select(Event.created_at).where(
                Event.task_id == created.task_id,
                Event.type == "task_started",
            )
        )
        assert task is not None and task.status == "running"
        assert charge is not None and charge.status == "reconciled"
        assert receipt is not None
        assert proposals is not None and proposals.payload["proposals"] == []
        assert started is not None
        assert session.scalar(
            select(Event.id).where(
                Event.task_id == created.task_id,
                Event.type.in_(
                    (
                        "update_thread_proposal_accepted",
                        "update_thread_proposal_rejected",
                        "update_thread_committed",
                        "update_thread_rejected",
                        "update_thread_recovery_inconsistent",
                    )
                ),
            )
        ) is None

    with session_factory.begin() as session:
        receipt_event = session.scalar(
            select(Event).where(
                Event.task_id == created.task_id,
                Event.type == RECEIPT_EVENT_TYPE,
            )
        )
        assert receipt_event is not None
        historical_payload = dict(receipt_event.payload)
        historical_payload.pop("finish_reason", None)
        session.execute(
            update(Event)
            .where(Event.id == receipt_event.id)
            .values(payload=historical_payload)
        )

    runtime = TaskRuntime(session_factory, snapshot_store)
    recovered = runtime.recover_interrupted(
        now=started + timedelta(seconds=61)
    )
    assert recovered.completed == (created.task_id,)
    assert recovered.failed == ()
    replayed = runtime.recover_interrupted(
        now=started + timedelta(seconds=61)
    )
    assert replayed.completed == ()
    assert replayed.failed == ()
    assert replayed.retried == ()
    assert provider.calls == 1

    with session_factory() as session:
        task = session.get(Task, created.task_id)
        charge = session.scalar(
            select(TaskGenerationCharge).where(
                TaskGenerationCharge.task_id == created.task_id
            )
        )
        receipt_events = list(
            session.scalars(
                select(Event).where(
                    Event.task_id == created.task_id,
                    Event.type == RECEIPT_EVENT_TYPE,
                )
            )
        )
        proposal_events = list(
            session.scalars(
                select(Event).where(
                    Event.task_id == created.task_id,
                    Event.type == PROPOSALS_EVENT_TYPE,
                )
            )
        )
        completed = session.scalar(
            select(Event).where(
                Event.task_id == created.task_id,
                Event.type == "task_completed",
            )
        )
        outcome = session.scalar(
            select(Outcome).where(
                Outcome.recorded_by_task_id == created.task_id,
                Outcome.outcome_type == "task_execution",
            )
        )
        assert task is not None and task.status == "done"
        assert charge is not None and charge.status == "reconciled"
        assert len(receipt_events) == 1
        assert len(proposal_events) == 1
        assert completed is not None
        assert completed.payload["result_category"] == "success_no_change"
        assert outcome is not None
        assert session.scalar(
            select(Event.id).where(
                Event.task_id == created.task_id,
                Event.type.in_(
                    (
                        "update_thread_proposal_accepted",
                        "update_thread_proposal_rejected",
                        "update_thread_committed",
                        "update_thread_rejected",
                        "update_thread_recovery_inconsistent",
                        "hypothesis_created",
                        "evidence_link_added",
                        "confidence_changed",
                        "hypothesis_rejected",
                        "hypothesis_superseded",
                    )
                ),
            )
        ) is None
        assert session.scalar(
            select(Hypothesis.id).where(
                Hypothesis.team_id == rw3_fixture.team_id
            )
        ) is None
        assert session.scalar(
            select(EvidenceLink.id).where(
                EvidenceLink.originating_task_id == created.task_id
            )
        ) is None
        assert session.scalar(
            select(ConfidenceChange.id).where(
                ConfidenceChange.created_by_task_id == created.task_id
            )
        ) is None


def test_openai_update_thread_empty_proposals_finalize_success_no_change(
    session_factory: sessionmaker[Session],
    snapshot_store: SnapshotStore,
    rw3_fixture: Fixture,
) -> None:
    task_id = _prepare_live_task(session_factory, rw3_fixture)
    provider = _OpenAIUpdateThreadProvider(
        '{"proposals":[]}',
        finish_reason="stop",
    )
    cost_service = TaskGenerationCostService(
        session_factory,
        update_thread_rate_cards=(_authorized_live_rate_card(),),
    )
    result = UpdateThreadWorker(
        session_factory,
        snapshot_store,
        provider,
        cost_service=cost_service,
    ).run(task_id)

    assert result.proposals == ()
    assert result.reconciliation.status == "reconciled"
    assert provider.calls == 1
    with session_factory() as session:
        task = session.get(Task, task_id)
        charge = session.get(TaskGenerationCharge, result.charge_id)
        receipt = session.get(Event, result.receipt_event_id)
        completed = session.scalar(
            select(Event).where(
                Event.task_id == task_id,
                Event.type == "task_completed",
            )
        )
        outcome = session.scalar(
            select(Outcome).where(
                Outcome.recorded_by_task_id == task_id,
                Outcome.outcome_type == "task_execution",
            )
        )
        assert task is not None and task.status == "done"
        assert charge is not None
        assert charge.provider == "openai_compatible"
        assert charge.status == "reconciled"
        assert receipt is not None
        assert receipt.payload["provider"] == "openai_compatible"
        assert receipt.payload["finish_reason"] == "stop"
        assert completed is not None
        assert completed.payload["result_category"] == "success_no_change"
        assert outcome is not None
        assert session.scalar(
            select(EvidenceLink.id).where(
                EvidenceLink.originating_task_id == task_id
            )
        ) is None
        assert session.scalar(
            select(Hypothesis.id).where(
                Hypothesis.team_id == rw3_fixture.team_id
            )
        ) is None
        assert session.scalar(
            select(ConfidenceChange.id).where(
                ConfidenceChange.created_by_task_id == task_id
            )
        ) is None


@pytest.mark.parametrize(
    ("tamper", "expected_reason"),
    [
        ("receipt_provider", "update_thread_generation_receipt_invalid"),
        ("finish_reason", "update_thread_generation_receipt_invalid"),
        ("charge_provider", "update_thread_generation_charge_invalid"),
    ],
)
def test_openai_empty_proposal_finalization_rejects_invalid_receipt_or_charge(
    monkeypatch: pytest.MonkeyPatch,
    session_factory: sessionmaker[Session],
    snapshot_store: SnapshotStore,
    rw3_fixture: Fixture,
    tamper: str,
    expected_reason: str,
) -> None:
    task_id = _prepare_live_task(session_factory, rw3_fixture)
    provider = _OpenAIUpdateThreadProvider(
        '{"proposals":[]}',
        finish_reason="stop",
    )
    cost_service = TaskGenerationCostService(
        session_factory,
        update_thread_rate_cards=(_authorized_live_rate_card(),),
    )
    worker = UpdateThreadWorker(
        session_factory,
        snapshot_store,
        provider,
        cost_service=cost_service,
    )
    monkeypatch.setattr(worker._runtime, "finalize", lambda _observation: None)
    result = worker.run(task_id)
    assert result.proposals == ()
    assert provider.calls == 1

    with session_factory.begin() as session:
        if tamper in {"receipt_provider", "finish_reason"}:
            receipt = session.get(Event, result.receipt_event_id)
            assert receipt is not None
            payload = dict(receipt.payload)
            if tamper == "receipt_provider":
                payload["provider"] = "unregistered_provider"
            else:
                payload["finish_reason"] = "length"
            session.execute(
                update(Event).where(Event.id == receipt.id).values(payload=payload)
            )
        else:
            charge = session.get(TaskGenerationCharge, result.charge_id)
            assert charge is not None
            charge.provider = "watch_test_fake"

    with pytest.raises(TaskNotFinalizable, match=expected_reason):
        TaskRuntime(session_factory, snapshot_store).finalize(
            TerminalObservation(
                task_id=task_id,
                attempt=result.attempt,
                result_category="success_no_change",
                observed_at=datetime.now(timezone.utc),
            )
        )


@pytest.mark.parametrize(
    "raw_completion",
    [
        "not-json",
        '{"proposals":[],"proposals":[]}',
        '{"proposals":[],"extra":NaN}',
        json.dumps({"proposals": [], "operator_id": "forged"}),
        json.dumps(
            {
                "proposals": [
                    {
                        "kind": "hypothesis_create",
                        "key": "p1",
                        "kind_note": "not allowed",
                        "key_note": "not allowed",
                        "hypothesis_id": str(UUID(int=3)),
                        "statement": "Extra prompt commentary fields are rejected.",
                        "confidence": "low",
                    }
                ]
            }
        ),
        json.dumps(
            {
                "proposals": [
                    {
                        "kind": "hypothesis_create",
                        "key": "invalid-reference",
                        "hypothesis_id": "not-a-uuid",
                        "statement": "Malformed references must not pass parsing.",
                        "confidence": "low",
                    }
                ]
            }
        ),
        json.dumps(
            {
                "proposals": [
                    {
                        "kind": "evidence_link_add",
                        "key": "missing-source-reference",
                        "hypothesis_id": str(UUID(int=1)),
                        "source_kind": "signal",
                        "signal_id": None,
                        "outcome_id": None,
                        "stance": "supports",
                    }
                ]
            }
        ),
        json.dumps(
            {
                "proposals": [
                    {
                        "kind": "unsupported_proposal_kind",
                        "key": "unsupported-kind",
                    }
                ]
            }
        ),
        json.dumps(
            {
                "proposals": [
                    {
                        "kind": "hypothesis_create",
                        "key": "forged-authority",
                        "hypothesis_id": str(UUID(int=2)),
                        "statement": "A proposal cannot supply Operator authority.",
                        "confidence": "low",
                        "operator_id": "forged-operator",
                    }
                ]
            }
        ),
        json.dumps(
            {
                "proposals": [
                    {
                        "kind": "hypothesis_create",
                        "key": f"too-many-{index}",
                        "hypothesis_id": str(UUID(int=index + 10)),
                        "statement": f"Hypothesis {index}",
                        "confidence": "low",
                    }
                    for index in range(9)
                ]
            }
        ),
    ],
)
def test_update_thread_worker_persists_valid_usage_before_parser_failure(
    session_factory: sessionmaker[Session],
    snapshot_store: SnapshotStore,
    rw3_fixture: Fixture,
    raw_completion: str,
) -> None:
    _, created = _create_task(session_factory, rw3_fixture)
    provider = _FakeUpdateThreadProvider(raw_completion)
    worker = UpdateThreadWorker(
        session_factory, snapshot_store, provider
    )

    with pytest.raises(
        UpdateThreadWorkerError,
        match="update_thread_model_output_invalid",
    ) as caught:
        worker.run(created.task_id)

    assert caught.value.retryable is False
    assert provider.calls == 1
    with session_factory() as session:
        receipt = session.scalar(
            select(Event).where(
                Event.task_id == created.task_id,
                Event.type == RECEIPT_EVENT_TYPE,
            )
        )
        proposal_event = session.scalar(
            select(Event).where(
                Event.task_id == created.task_id,
                Event.type == PROPOSALS_EVENT_TYPE,
            )
        )
        charge = session.scalar(
            select(TaskGenerationCharge).where(
                TaskGenerationCharge.task_id == created.task_id
            )
        )
        task = session.get(Task, created.task_id)
        assert receipt is not None
        assert receipt.payload["raw_completion_text"] == raw_completion
        assert proposal_event is None
        assert charge is not None
        assert charge.status == "reconciled"
        assert task is not None
        assert task.status == "failed"
        assert session.scalar(
            select(Event.id).where(
                Event.task_id == created.task_id,
                Event.type.in_(
                    (
                        "update_thread_proposal_accepted",
                        "update_thread_proposal_rejected",
                        "update_thread_committed",
                        "update_thread_rejected",
                        "update_thread_recovery_inconsistent",
                        "hypothesis_created",
                        "evidence_link_added",
                        "confidence_changed",
                        "hypothesis_rejected",
                        "hypothesis_superseded",
                    )
                ),
            )
        ) is None
        assert session.scalar(
            select(Hypothesis.id).where(
                Hypothesis.team_id == rw3_fixture.team_id
            )
        ) is None
        assert session.scalar(
            select(EvidenceLink.id).where(
                EvidenceLink.originating_task_id == created.task_id
            )
        ) is None
        assert session.scalar(
            select(ConfidenceChange.id).where(
                ConfidenceChange.created_by_task_id == created.task_id
            )
        ) is None


def test_interrupted_provider_call_marks_reserved_charge_unknown_before_retry(
    session_factory: sessionmaker[Session],
    snapshot_store: SnapshotStore,
    rw3_fixture: Fixture,
) -> None:
    class _InterruptedProvider(_FakeUpdateThreadProvider):
        def generate_raw(
            self,
            *,
            system_prompt: str,
            user_prompt: str,
            temperature: float = 0.1,
            timeout_seconds: float | None = None,
            deadline_monotonic: float | None = None,
        ) -> GenerationResult:
            self.calls += 1
            self.timeout_seconds = timeout_seconds
            raise KeyboardInterrupt

    _, created = _create_task(session_factory, rw3_fixture)
    provider = _InterruptedProvider('{"proposals":[]}')
    worker = UpdateThreadWorker(session_factory, snapshot_store, provider)

    with pytest.raises(KeyboardInterrupt):
        worker.run(created.task_id)

    with session_factory() as session:
        started = session.scalar(
            select(Event.created_at).where(
                Event.task_id == created.task_id,
                Event.type == "task_started",
            )
        )
        charge = session.scalar(
            select(TaskGenerationCharge).where(
                TaskGenerationCharge.task_id == created.task_id
            )
        )
        task = session.get(Task, created.task_id)
        assert started is not None
        assert charge is not None and charge.status == "reserved"
        assert task is not None and task.status == "running"
    recovered = TaskRuntime(
        session_factory, snapshot_store
    ).recover_interrupted(now=started + timedelta(seconds=61))

    assert recovered.retried == (created.task_id,)
    assert provider.calls == 1
    with session_factory() as session:
        task = session.get(Task, created.task_id)
        charge = session.scalar(
            select(TaskGenerationCharge).where(
                TaskGenerationCharge.task_id == created.task_id
            )
        )
        unknown_event = session.scalar(
            select(Event).where(
                Event.task_id == created.task_id,
                Event.type == "generation_cost_unknown",
            )
        )
        receipt = session.scalar(
            select(Event).where(
                Event.task_id == created.task_id,
                Event.type == RECEIPT_EVENT_TYPE,
            )
        )
        assert task is not None and task.status == "pending"
        assert charge is not None and charge.status == "unknown"
        assert unknown_event is not None
        assert receipt is None
        assert session.scalar(
            select(Event.id).where(
                Event.task_id == created.task_id,
                Event.type == PROPOSALS_EVENT_TYPE,
            )
        ) is None
        assert session.scalar(
            select(Event.id).where(
                Event.task_id == created.task_id,
                Event.type.in_(
                    (
                        "update_thread_proposal_accepted",
                        "update_thread_proposal_rejected",
                        "update_thread_committed",
                        "update_thread_rejected",
                        "update_thread_recovery_inconsistent",
                        "hypothesis_created",
                        "evidence_link_added",
                        "confidence_changed",
                        "hypothesis_rejected",
                        "hypothesis_superseded",
                    )
                ),
            )
        ) is None
        assert session.scalar(
            select(Hypothesis.id).where(
                Hypothesis.team_id == rw3_fixture.team_id
            )
        ) is None
        assert session.scalar(
            select(EvidenceLink.id).where(
                EvidenceLink.originating_task_id == created.task_id
            )
        ) is None
        assert session.scalar(
            select(ConfidenceChange.id).where(
                ConfidenceChange.created_by_task_id == created.task_id
            )
        ) is None


@pytest.mark.parametrize(
    "output",
    [
        {"actor_type": "operator", "proposals": []},
        {
            "proposals": [
                {
                    "kind": "hypothesis_create",
                    "key": "forged",
                    "hypothesis_id": str(uuid4()),
                    "statement": "A proposal cannot provide its actor.",
                    "confidence": "low",
                    "operator_id": "forged-operator",
                }
            ]
        },
    ],
)
def test_model_output_cannot_supply_actor_identity(
    session_factory: sessionmaker[Session],
    snapshot_store: SnapshotStore,
    rw3_fixture: Fixture,
    output: dict[str, object],
) -> None:
    _, created = _create_task(session_factory, rw3_fixture)
    provider = _FakeUpdateThreadProvider(
        json.dumps(output, separators=(",", ":"))
    )

    with pytest.raises(
        UpdateThreadWorkerError,
        match="update_thread_model_output_invalid",
    ):
        UpdateThreadWorker(session_factory, snapshot_store, provider).run(
            created.task_id
        )

    assert provider.calls == 1
    with session_factory() as session:
        task = session.get(Task, created.task_id)
        assert task is not None and task.status == "failed"
        assert session.scalar(
            select(Hypothesis.id).where(
                Hypothesis.team_id == rw3_fixture.team_id
            )
        ) is None
        assert session.scalar(
            select(Event.id).where(
                Event.task_id == created.task_id,
                Event.type.in_(
                    (
                        "update_thread_proposal_accepted",
                        "update_thread_proposal_rejected",
                        "update_thread_committed",
                        "update_thread_rejected",
                    )
                ),
            )
        ) is None


@pytest.mark.parametrize(
    ("location", "field"),
    [
        ("event_manifest", "attempt"),
        ("event_manifest", "policy_version"),
        ("event_manifest", "evidence_characters"),
        ("snapshot_task", "attempt"),
        ("snapshot_task", "policy_version"),
        ("snapshot_policy", "version"),
    ],
)
def test_update_thread_worker_never_calls_provider_for_boolean_context_fields(
    session_factory: sessionmaker[Session],
    snapshot_store: SnapshotStore,
    rw3_fixture: Fixture,
    location: str,
    field: str,
) -> None:
    _, created = _create_task(session_factory, rw3_fixture)
    _admit_fixture_task(session_factory, created.task_id)
    assembler = UpdateThreadContextAssembler(session_factory, snapshot_store)
    assembler.assemble(created.task_id, 1)

    with session_factory.begin() as session:
        event = session.scalar(
            select(Event).where(
                Event.task_id == created.task_id,
                Event.type == CONTEXT_EVENT_TYPE,
            )
        )
        assert event is not None
        payload = dict(event.payload)
        if location == "event_manifest":
            payload["manifest"] = {**payload["manifest"], field: True}
        else:
            document = json.loads(snapshot_store.read(payload["snapshot_ref"]))
            document_key = "task" if location == "snapshot_task" else "policy"
            document[document_key][field] = True
            snapshot_ref, content_hash = snapshot_store.put(
                json.dumps(
                    document,
                    sort_keys=True,
                    ensure_ascii=False,
                    separators=(",", ":"),
                    allow_nan=False,
                ).encode("utf-8")
            )
            payload["snapshot_ref"] = snapshot_ref
            payload["content_hash"] = content_hash
        session.execute(
            update(Event).where(Event.id == event.id).values(payload=payload)
        )
        task = session.get(Task, created.task_id)
        assert task is not None
        task.status = "pending"
        task.attempt_count = 0

    provider = _FakeUpdateThreadProvider('{"proposals":[]}')
    with pytest.raises(UpdateThreadWorkerError):
        UpdateThreadWorker(session_factory, snapshot_store, provider).run(
            created.task_id
        )
    assert provider.calls == 0


@pytest.mark.parametrize(
    "tamper",
    ["boolean_manifest", "snapshot_hash", "duplicate_event", "future_attempt"],
)
def test_update_thread_worker_never_calls_provider_for_invalid_context(
    session_factory: sessionmaker[Session],
    snapshot_store: SnapshotStore,
    rw3_fixture: Fixture,
    tamper: str,
) -> None:
    _, created = _create_task(session_factory, rw3_fixture)
    # Seed an attempt-bound Context, then return the Task to pending to model
    # a worker restart before provider invocation.
    with session_factory.begin() as session:
        task = session.get(Task, created.task_id)
        assert task is not None
        task.status = "running"
        task.attempt_count = 1
    assembler = UpdateThreadContextAssembler(session_factory, snapshot_store)
    assembled = assembler.assemble(created.task_id, 1)

    with session_factory.begin() as session:
        event = session.get(Event, assembled.event_id)
        assert event is not None
        if tamper == "boolean_manifest":
            payload = dict(event.payload)
            payload["manifest"] = {
                **payload["manifest"],
                "attempt": True,
            }
            session.execute(
                update(Event).where(Event.id == event.id).values(payload=payload)
            )
        elif tamper == "snapshot_hash":
            payload = dict(event.payload)
            payload["content_hash"] = "sha256:" + ("0" * 64)
            session.execute(
                update(Event).where(Event.id == event.id).values(payload=payload)
            )
        elif tamper == "duplicate_event":
            session.add(
                Event(
                    id=uuid4(),
                    task_id=created.task_id,
                    type=CONTEXT_EVENT_TYPE,
                    payload=dict(event.payload),
                    created_at=datetime.now(timezone.utc),
                )
            )
        else:
            payload = dict(event.payload)
            payload["attempt"] = 2
            session.execute(
                update(Event).where(Event.id == event.id).values(payload=payload)
            )
        task = session.get(Task, created.task_id)
        assert task is not None
        task.status = "pending"
        task.attempt_count = 0

    provider = _FakeUpdateThreadProvider('{"proposals":[]}')
    worker = UpdateThreadWorker(
        session_factory, snapshot_store, provider
    )
    with pytest.raises(UpdateThreadWorkerError):
        worker.run(created.task_id)

    assert provider.calls == 0
    with session_factory() as session:
        task = session.get(Task, created.task_id)
        charges = list(
            session.scalars(
                select(TaskGenerationCharge).where(
                    TaskGenerationCharge.task_id == created.task_id
                )
            )
        )
        assert task is not None
        assert task.status == "failed"
        assert charges == []


@pytest.mark.parametrize("receipt_offset_seconds", [45, 46])
def test_update_thread_worker_does_not_materialize_receipt_only_recovery_after_deadline(
    session_factory: sessionmaker[Session],
    snapshot_store: SnapshotStore,
    rw3_fixture: Fixture,
    receipt_offset_seconds: int,
) -> None:
    _, created = _create_task(session_factory, rw3_fixture)
    provider = _FakeUpdateThreadProvider('{"proposals":[]}')
    worker = UpdateThreadWorker(session_factory, snapshot_store, provider)
    function_name = f"fail_rw3_proposals_{uuid4().hex}"
    trigger_name = f"fail_rw3_proposals_{uuid4().hex}"

    with session_factory.begin() as session:
        session.connection().exec_driver_sql(
            f"""
            CREATE FUNCTION {function_name}() RETURNS trigger AS $fn$
            BEGIN
                IF NEW.type = '{PROPOSALS_EVENT_TYPE}' THEN
                    RAISE EXCEPTION 'injected proposal Event failure';
                END IF;
                RETURN NEW;
            END;
            $fn$ LANGUAGE plpgsql
            """
        )
        session.connection().exec_driver_sql(
            f"""
            CREATE TRIGGER {trigger_name}
            BEFORE INSERT ON events
            FOR EACH ROW EXECUTE FUNCTION {function_name}()
            """
        )

    try:
        with pytest.raises(
            UpdateThreadProposalPersistencePending,
            match="update_thread_proposal_persistence_pending",
        ):
            worker.run(created.task_id)
    finally:
        with session_factory.begin() as session:
            session.connection().exec_driver_sql(
                f"DROP TRIGGER IF EXISTS {trigger_name} ON events"
            )
            session.connection().exec_driver_sql(
                f"DROP FUNCTION IF EXISTS {function_name}()"
            )

    assert provider.calls == 1
    with session_factory() as session:
        task = session.get(Task, created.task_id)
        receipt = session.scalar(
            select(Event).where(
                Event.task_id == created.task_id,
                Event.type == RECEIPT_EVENT_TYPE,
            )
        )
        proposal_event = session.scalar(
            select(Event).where(
                Event.task_id == created.task_id,
                Event.type == PROPOSALS_EVENT_TYPE,
            )
        )
        charge = session.scalar(
            select(TaskGenerationCharge).where(
                TaskGenerationCharge.task_id == created.task_id
            )
        )
        assert task is not None and task.status == "running"
        assert receipt is not None
        assert proposal_event is None
        assert charge is not None and charge.status == "reconciled"

    with session_factory() as session:
        started = session.scalar(
            select(Event.created_at).where(
                Event.task_id == created.task_id,
                Event.type == "task_started",
            )
        )
    assert started is not None
    receipt_timestamp = started + timedelta(seconds=receipt_offset_seconds)
    with session_factory.begin() as session:
        session.execute(
            update(Event)
            .where(
                Event.task_id == created.task_id,
                Event.type == RECEIPT_EVENT_TYPE,
            )
            .values(created_at=receipt_timestamp)
        )
    recovered = TaskRuntime(
        session_factory, snapshot_store
    ).recover_interrupted(now=started + timedelta(seconds=61))

    assert recovered.failed == (created.task_id,)
    assert provider.calls == 1
    with session_factory() as session:
        task = session.get(Task, created.task_id)
        failed_event = session.scalar(
            select(Event).where(
                Event.task_id == created.task_id,
                Event.type == "task_failed",
            )
        )
        proposal_event = session.scalar(
            select(Event).where(
                Event.task_id == created.task_id,
                Event.type == PROPOSALS_EVENT_TYPE,
            )
        )
        assert task is not None and task.status == "failed"
        assert failed_event is not None
        assert failed_event.payload["failure_reason"] == (
            "update_thread_deadline_exceeded"
        )
        assert proposal_event is None
        receipt = session.scalar(
            select(Event).where(
                Event.task_id == created.task_id,
                Event.type == RECEIPT_EVENT_TYPE,
            )
        )
        charge = session.scalar(
            select(TaskGenerationCharge).where(
                TaskGenerationCharge.task_id == created.task_id
            )
        )
        inconsistent_event = session.scalar(
            select(Event).where(
                Event.task_id == created.task_id,
                Event.type == "update_thread_recovery_inconsistent",
            )
        )
        assert receipt is not None and receipt.created_at == receipt_timestamp
        assert charge is not None and charge.status == "reconciled"
        assert inconsistent_event is None
        assert session.scalar(
            select(Event).where(
                Event.task_id == created.task_id,
                Event.type == "update_thread_committed",
            )
        ) is None


def test_transient_model_commit_failure_rolls_back_and_recovers_same_proposals(
    session_factory: sessionmaker[Session],
    snapshot_store: SnapshotStore,
    rw3_fixture: Fixture,
) -> None:
    _, created = _create_task(session_factory, rw3_fixture)
    proposal_values = [
        {
            "kind": "hypothesis_create",
            "key": key,
            "hypothesis_id": str(uuid4()),
            "statement": f"Durable proposal {key}.",
            "confidence": "low",
        }
        for key in ("first", "second")
    ]
    provider = _FakeUpdateThreadProvider(
        json.dumps({"proposals": proposal_values}, separators=(",", ":"))
    )
    worker = UpdateThreadWorker(session_factory, snapshot_store, provider)
    function_name = f"fail_rw3_commit_{uuid4().hex}"
    trigger_name = f"fail_rw3_commit_{uuid4().hex}"

    with session_factory.begin() as session:
        session.connection().exec_driver_sql(
            f"""
            CREATE FUNCTION {function_name}() RETURNS trigger AS $$
            BEGIN
                RAISE EXCEPTION 'injected model commit failure';
            END;
            $$ LANGUAGE plpgsql
            """
        )
        session.connection().exec_driver_sql(
            f"""
            CREATE TRIGGER {trigger_name}
            BEFORE INSERT ON hypotheses
            FOR EACH ROW EXECUTE FUNCTION {function_name}()
            """
        )

    try:
        with pytest.raises(
            UpdateThreadProposalPersistencePending,
            match="update_thread_commit_or_finalization_pending",
        ):
            worker.run(created.task_id)
    finally:
        with session_factory.begin() as session:
            session.connection().exec_driver_sql(
                f"DROP TRIGGER IF EXISTS {trigger_name} ON hypotheses"
            )
            session.connection().exec_driver_sql(
                f"DROP FUNCTION IF EXISTS {function_name}()"
            )

    assert provider.calls == 1
    with session_factory() as session:
        proposal_event = session.scalar(
            select(Event).where(
                Event.task_id == created.task_id,
                Event.type == PROPOSALS_EVENT_TYPE,
            )
        )
        task = session.get(Task, created.task_id)
        assert proposal_event is not None
        assert task is not None and task.status == "running"
        assert session.scalar(
            select(Hypothesis.id).where(
                Hypothesis.team_id == rw3_fixture.team_id
            )
        ) is None
        assert session.scalar(
            select(Event.id).where(
                Event.task_id == created.task_id,
                Event.type.in_(
                    (
                        "update_thread_proposal_accepted",
                        "update_thread_proposal_rejected",
                        "update_thread_committed",
                        "update_thread_rejected",
                    )
                ),
            )
        ) is None
        fingerprint = proposal_event.payload["proposal_fingerprint"]
        started = session.scalar(
            select(Event.created_at).where(
                Event.task_id == created.task_id,
                Event.type == "task_started",
            )
        )
    assert started is not None

    recovered = TaskRuntime(
        session_factory, snapshot_store
    ).recover_interrupted(now=started + timedelta(seconds=61))

    assert recovered.completed == (created.task_id,)
    replayed = TaskRuntime(
        session_factory, snapshot_store
    ).recover_interrupted(now=started + timedelta(seconds=61))
    assert replayed.completed == ()
    assert replayed.failed == ()
    assert provider.calls == 1
    with session_factory() as session:
        task = session.get(Task, created.task_id)
        proposal_event = session.scalar(
            select(Event).where(
                Event.task_id == created.task_id,
                Event.type == PROPOSALS_EVENT_TYPE,
            )
        )
        marker = session.scalar(
            select(Event).where(
                Event.task_id == created.task_id,
                Event.type == "update_thread_committed",
            )
        )
        assert task is not None and task.status == "done"
        assert proposal_event is not None
        assert proposal_event.payload["proposal_fingerprint"] == fingerprint
        assert marker is not None
        assert marker.payload["proposal_fingerprint"] == fingerprint
        assert marker.payload["accepted_proposal_keys"] == ["first", "second"]
        assert len(
            list(
                session.scalars(
                    select(Hypothesis).where(
                        Hypothesis.team_id == rw3_fixture.team_id
                    )
                )
            )
        ) == 2


def test_marker_recovery_reconstructs_terminal_result_without_reapplying(
    monkeypatch: pytest.MonkeyPatch,
    session_factory: sessionmaker[Session],
    snapshot_store: SnapshotStore,
    rw3_fixture: Fixture,
) -> None:
    _, created = _create_task(session_factory, rw3_fixture)
    hypothesis_id = uuid4()
    provider = _FakeUpdateThreadProvider(
        json.dumps(
            {
                "proposals": [
                    {
                        "kind": "hypothesis_create",
                        "key": "create",
                        "hypothesis_id": str(hypothesis_id),
                        "statement": "Recover the durable model commit.",
                        "confidence": "low",
                    }
                ]
            },
            separators=(",", ":"),
        )
    )
    worker = UpdateThreadWorker(session_factory, snapshot_store, provider)
    monkeypatch.setattr(worker._runtime, "finalize", lambda observation: None)

    worker.run(created.task_id)

    with session_factory() as session:
        task = session.get(Task, created.task_id)
        marker = session.scalar(
            select(Event).where(
                Event.task_id == created.task_id,
                Event.type == "update_thread_committed",
            )
        )
        hypothesis_count = len(
            list(
                session.scalars(
                    select(Hypothesis).where(
                        Hypothesis.id == hypothesis_id
                    )
                )
            )
        )
        started = session.scalar(
            select(Event.created_at).where(
                Event.task_id == created.task_id,
                Event.type == "task_started",
            )
        )
        assert task is not None and task.status == "running"
        assert marker is not None
        assert hypothesis_count == 1
    assert started is not None

    recovered = TaskRuntime(
        session_factory, snapshot_store
    ).recover_interrupted(now=started + timedelta(seconds=61))

    assert recovered.completed == (created.task_id,)
    assert provider.calls == 1
    with session_factory() as session:
        task = session.get(Task, created.task_id)
        completed_event = session.scalar(
            select(Event).where(
                Event.task_id == created.task_id,
                Event.type == "task_completed",
            )
        )
        assert task is not None and task.status == "done"
        assert completed_event is not None
        assert (
            completed_event.payload["result_category"]
            == "success_update_thread_committed"
        )
        assert len(
            list(
                session.scalars(
                    select(Hypothesis).where(
                        Hypothesis.id == hypothesis_id
                    )
                )
            )
        ) == 1


@pytest.mark.parametrize(
    ("field", "replacement"),
    [
        ("context_event_id", str(UUID(int=9001))),
        ("context_snapshot_ref", "sha256:" + "b" * 64),
        ("context_content_hash", "sha256:" + "c" * 64),
    ],
)
def test_committed_marker_context_substitution_fails_closed_without_reapplying(
    monkeypatch: pytest.MonkeyPatch,
    session_factory: sessionmaker[Session],
    snapshot_store: SnapshotStore,
    rw3_fixture: Fixture,
    field: str,
    replacement: str,
) -> None:
    _, created = _create_task(session_factory, rw3_fixture)
    hypothesis_id = uuid4()
    provider = _FakeUpdateThreadProvider(
        json.dumps(
            {
                "proposals": [
                    {
                        "kind": "hypothesis_create",
                        "key": "committed-marker-context",
                        "hypothesis_id": str(hypothesis_id),
                        "statement": "A corrupted marker cannot authorize replay.",
                        "confidence": "low",
                    }
                ]
            },
            separators=(",", ":"),
        )
    )
    worker = UpdateThreadWorker(session_factory, snapshot_store, provider)
    # Simulate a process interruption after the business transaction commits
    # but before TaskRuntime records its terminal Outcome/Event.
    monkeypatch.setattr(worker._runtime, "finalize", lambda observation: None)
    worker.run(created.task_id)

    business_event_types = (
        "update_thread_proposal_accepted",
        "update_thread_proposal_rejected",
        "hypothesis_created",
        "evidence_link_added",
        "confidence_changed",
        "hypothesis_rejected",
        "hypothesis_superseded",
    )
    with session_factory.begin() as session:
        task = session.scalar(
            select(Task).where(Task.id == created.task_id).with_for_update()
        )
        marker = session.scalar(
            select(Event).where(
                Event.task_id == created.task_id,
                Event.type == "update_thread_committed",
            )
        )
        started = session.scalar(
            select(Event.created_at).where(
                Event.task_id == created.task_id,
                Event.type == "task_started",
            )
        )
        assert task is not None and task.status == "running"
        assert marker is not None
        assert started is not None
        before_hypothesis_ids = set(
            session.scalars(
                select(Hypothesis.id).where(
                    Hypothesis.team_id == rw3_fixture.team_id
                )
            )
        )
        before_business_event_ids = set(
            session.scalars(
                select(Event.id).where(
                    Event.task_id == created.task_id,
                    Event.type.in_(business_event_types),
                )
            )
        )
        marker.payload = {
            **marker.payload,
            field: replacement,
        }
        session.flush()

    recovered = TaskRuntime(
        session_factory, snapshot_store
    ).recover_interrupted(now=started + timedelta(seconds=61))
    assert recovered.failed == (created.task_id,)
    assert provider.calls == 1

    with session_factory() as session:
        task = session.get(Task, created.task_id)
        inconsistent = session.scalar(
            select(Event).where(
                Event.task_id == created.task_id,
                Event.type == "update_thread_recovery_inconsistent",
            )
        )
        failed = session.scalar(
            select(Event).where(
                Event.task_id == created.task_id,
                Event.type == "task_failed",
            )
        )
        outcomes = list(
            session.scalars(
                select(Outcome).where(
                    Outcome.recorded_by_task_id == created.task_id,
                    Outcome.outcome_type == "task_execution",
                )
            )
        )
        assert task is not None and task.status == "failed"
        assert inconsistent is not None
        assert failed is not None
        assert len(outcomes) == 1
        assert set(
            session.scalars(
                select(Hypothesis.id).where(
                    Hypothesis.team_id == rw3_fixture.team_id
                )
            )
        ) == before_hypothesis_ids
        assert set(
            session.scalars(
                select(Event.id).where(
                    Event.task_id == created.task_id,
                    Event.type.in_(business_event_types),
                )
            )
        ) == before_business_event_ids

    repeated = TaskRuntime(
        session_factory, snapshot_store
    ).recover_interrupted(now=started + timedelta(seconds=122))
    assert repeated.failed == ()
    assert repeated.completed == ()
    assert repeated.retried == ()
    assert provider.calls == 1
    with session_factory() as session:
        assert len(
            list(
                session.scalars(
                    select(Outcome).where(
                        Outcome.recorded_by_task_id == created.task_id,
                        Outcome.outcome_type == "task_execution",
                    )
                )
            )
        ) == 1
        assert len(
            list(
                session.scalars(
                    select(Event).where(
                        Event.task_id == created.task_id,
                        Event.type == "task_failed",
                    )
                )
            )
        ) == 1


@pytest.mark.parametrize(
    "tamper",
    [
        "context_snapshot_ref",
        "context_content_hash",
        "context_event_id",
        "receipt_context_snapshot_ref",
        "receipt_context_content_hash",
        "receipt_context_event_id",
        "receipt_task_id",
        "receipt_team_id",
        "receipt_thread_id",
        "receipt_attempt",
        "receipt_policy_version",
        "context_event_content_hash",
        "context_event_task_id",
        "context_event_team_id",
        "context_event_thread_id",
        "context_event_attempt",
        "context_event_policy_version",
        "context_event_snapshot_ref",
        "task_id",
        "team_id",
        "thread_id",
        "policy_version",
        "attempt",
        "duplicate_proposals",
        "missing_context",
    ],
)
def test_permanent_provenance_conflict_records_inconsistent_without_writes(
    monkeypatch: pytest.MonkeyPatch,
    session_factory: sessionmaker[Session],
    snapshot_store: SnapshotStore,
    rw3_fixture: Fixture,
    tamper: str,
) -> None:
    from sqlalchemy.exc import OperationalError

    from core.world_memory import WorldMemoryCommitService

    _, created = _create_task(session_factory, rw3_fixture)
    hypothesis_id = uuid4()
    provider = _FakeUpdateThreadProvider(
        json.dumps(
            {
                "proposals": [
                    {
                        "kind": "hypothesis_create",
                        "key": "create",
                        "hypothesis_id": str(hypothesis_id),
                        "statement": "A proposal with corrupted provenance.",
                        "confidence": "low",
                    }
                ]
            },
            separators=(",", ":"),
        )
    )

    def transient_commit_failure(
        self: WorldMemoryCommitService,
        session: Session,
        task: Task,
        attempt: int,
    ) -> None:
        raise OperationalError(
            "injected serialization failure", {}, RuntimeError("retry")
        )

    monkeypatch.setattr(
        WorldMemoryCommitService,
        "resume_update_thread_in_session",
        transient_commit_failure,
    )
    worker = UpdateThreadWorker(session_factory, snapshot_store, provider)
    with pytest.raises(UpdateThreadProposalPersistencePending):
        worker.run(created.task_id)
    monkeypatch.undo()

    with session_factory.begin() as session:
        proposal_event = session.scalar(
            select(Event).where(
                Event.task_id == created.task_id,
                Event.type == PROPOSALS_EVENT_TYPE,
            )
        )
        assert proposal_event is not None
        if tamper == "missing_context":
            session.execute(
                delete(Event).where(
                    Event.id == UUID(proposal_event.payload["context_event_id"])
                )
            )
        elif tamper == "duplicate_proposals":
            session.add(
                Event(
                    id=uuid4(),
                    task_id=created.task_id,
                    type=PROPOSALS_EVENT_TYPE,
                    payload=dict(proposal_event.payload),
                    created_at=datetime.now(timezone.utc),
                )
            )
        elif tamper.startswith("receipt_"):
            receipt_event = session.scalar(
                select(Event).where(
                    Event.task_id == created.task_id,
                    Event.type == RECEIPT_EVENT_TYPE,
                )
            )
            assert receipt_event is not None
            receipt_payload = dict(receipt_event.payload)
            receipt_field = tamper.removeprefix("receipt_")
            if receipt_field in {"attempt", "policy_version"}:
                receipt_payload[receipt_field] += 1
            elif receipt_field == "context_content_hash":
                receipt_payload[receipt_field] = "sha256:" + ("0" * 64)
            else:
                receipt_payload[receipt_field] = str(uuid4())
            session.execute(
                update(Event)
                .where(Event.id == receipt_event.id)
                .values(payload=receipt_payload)
            )
        elif tamper.startswith("context_event_"):
            context_event = session.scalar(
                select(Event).where(
                    Event.task_id == created.task_id,
                    Event.type == CONTEXT_EVENT_TYPE,
                )
            )
            assert context_event is not None
            context_payload = dict(context_event.payload)
            context_field = tamper.removeprefix("context_event_")
            if context_field in {"attempt", "policy_version"}:
                context_payload[context_field] += 1
            elif context_field == "content_hash":
                context_payload[context_field] = "sha256:" + ("0" * 64)
            else:
                context_payload[context_field] = str(uuid4())
            session.execute(
                update(Event)
                .where(Event.id == context_event.id)
                .values(payload=context_payload)
            )
        else:
            tampered_payload = dict(proposal_event.payload)
            if tamper in {
                "context_snapshot_ref",
                "context_event_id",
            }:
                tampered_payload[tamper] = str(uuid4())
            elif tamper == "context_content_hash":
                tampered_payload[tamper] = "sha256:" + ("0" * 64)
            elif tamper in {"task_id", "team_id", "thread_id"}:
                tampered_payload[tamper] = str(uuid4())
            elif tamper in {"policy_version", "attempt"}:
                tampered_payload[tamper] += 1
            else:
                raise AssertionError(f"unhandled tamper case: {tamper}")
            session.execute(
                update(Event)
                .where(Event.id == proposal_event.id)
                .values(payload=tampered_payload)
            )
        started = session.scalar(
            select(Event.created_at).where(
                Event.task_id == created.task_id,
                Event.type == "task_started",
            )
        )
    assert started is not None

    recovered = TaskRuntime(
        session_factory, snapshot_store
    ).recover_interrupted(now=started + timedelta(seconds=61))

    assert recovered.failed == (created.task_id,)
    assert provider.calls == 1
    with session_factory() as session:
        task = session.get(Task, created.task_id)
        inconsistent = session.scalar(
            select(Event).where(
                Event.task_id == created.task_id,
                Event.type == "update_thread_recovery_inconsistent",
            )
        )
        assert task is not None and task.status == "failed"
        assert inconsistent is not None
        assert (
            inconsistent.payload["failure_category"]
            == "update_thread_recovery_inconsistent"
        )
        assert session.scalar(
            select(Hypothesis.id).where(Hypothesis.id == hypothesis_id)
        ) is None
        assert session.scalar(
            select(Event.id).where(
                Event.task_id == created.task_id,
                Event.type.in_(
                    (
                        "update_thread_proposal_accepted",
                        "update_thread_proposal_rejected",
                        "update_thread_committed",
                        "update_thread_rejected",
                    )
                ),
            )
        ) is None


def test_missing_request_provenance_terminalizes_as_recovery_inconsistent(
    session_factory: sessionmaker[Session],
    snapshot_store: SnapshotStore,
    rw3_fixture: Fixture,
) -> None:
    _, created = _create_task(session_factory, rw3_fixture)
    TaskRuntime(session_factory, snapshot_store).admit(created.task_id)
    with session_factory.begin() as session:
        session.execute(
            delete(Event).where(
                Event.task_id == created.task_id,
                Event.type == REQUEST_EVENT_TYPE,
            )
        )
        started = session.scalar(
            select(Event.created_at).where(
                Event.task_id == created.task_id,
                Event.type == "task_started",
            )
        )
    assert started is not None

    recovered = TaskRuntime(
        session_factory, snapshot_store
    ).recover_interrupted(now=started + timedelta(seconds=61))

    assert recovered.failed == (created.task_id,)
    with session_factory() as session:
        task = session.get(Task, created.task_id)
        marker = session.scalar(
            select(Event).where(
                Event.task_id == created.task_id,
                Event.type == "update_thread_recovery_inconsistent",
            )
        )
        failed_event = session.scalar(
            select(Event).where(
                Event.task_id == created.task_id,
                Event.type == "task_failed",
            )
        )
        assert task is not None and task.status == "failed"
        assert marker is not None
        assert marker.payload["thread_id"] is None
        assert failed_event is not None
        assert session.scalar(
            select(Hypothesis.id).where(
                Hypothesis.team_id == rw3_fixture.team_id
            )
        ) is None


def test_model_workers_serialize_concurrent_commits_for_same_thread(
    monkeypatch: pytest.MonkeyPatch,
    session_factory: sessionmaker[Session],
    snapshot_store: SnapshotStore,
    rw3_fixture: Fixture,
) -> None:
    from core.world_memory import WorldMemoryCommitService

    _, first_task = _create_task(session_factory, rw3_fixture)
    _, second_task = _create_task(session_factory, rw3_fixture)
    first_hypothesis_id, second_hypothesis_id = uuid4(), uuid4()
    first_provider = _FakeUpdateThreadProvider(
        json.dumps({"proposals": [{
            "kind": "hypothesis_create",
            "key": "first-concurrent-create",
            "hypothesis_id": str(first_hypothesis_id),
            "statement": "First concurrent model proposal.",
            "confidence": "low",
        }]}, separators=(",", ":"))
    )
    second_provider = _FakeUpdateThreadProvider(
        json.dumps({"proposals": [{
            "kind": "hypothesis_create",
            "key": "second-concurrent-create",
            "hypothesis_id": str(second_hypothesis_id),
            "statement": "Second concurrent model proposal.",
            "confidence": "low",
        }]}, separators=(",", ":"))
    )
    barrier = Barrier(2)
    original_commit = WorldMemoryCommitService.commit_model_in_session

    def synchronized_commit(
        self: WorldMemoryCommitService,
        session: Session,
        task: Task,
        attempt: int,
        envelope=None,
    ):
        barrier.wait(timeout=10)
        return original_commit(self, session, task, attempt, envelope)

    monkeypatch.setattr(
        WorldMemoryCommitService,
        "commit_model_in_session",
        synchronized_commit,
    )
    workers = (
        UpdateThreadWorker(session_factory, snapshot_store, first_provider),
        UpdateThreadWorker(session_factory, snapshot_store, second_provider),
    )
    with ThreadPoolExecutor(max_workers=2) as executor:
        results = list(
            executor.map(
                lambda args: args[0].run(args[1]),
                zip(workers, (first_task.task_id, second_task.task_id)),
            )
        )

    assert {result.task_id for result in results} == {
        first_task.task_id,
        second_task.task_id,
    }
    assert first_provider.calls == second_provider.calls == 1
    with session_factory() as session:
        tasks = [
            session.get(Task, task_id)
            for task_id in (first_task.task_id, second_task.task_id)
        ]
        assert all(task is not None and task.status == "done" for task in tasks)
        hypotheses = list(
            session.scalars(
                select(Hypothesis).where(
                    Hypothesis.id.in_(
                        (first_hypothesis_id, second_hypothesis_id)
                    )
                )
            )
        )
        assert {item.id for item in hypotheses} == {
            first_hypothesis_id,
            second_hypothesis_id,
        }
        assert {item.thread_id for item in hypotheses} == {rw3_fixture.thread_id}


def test_update_thread_worker_rejects_live_provider_until_separately_authorized(
    session_factory: sessionmaker[Session],
    snapshot_store: SnapshotStore,
) -> None:
    class _LiveProvider:
        provider_name = "cloudflare_workers_ai"

        def maximum_request_cost(
            self, *, system_prompt: str, user_prompt: str
        ) -> GenerationCostQuote:
            raise AssertionError("live provider must not be called")

        def generate_raw(
            self,
            *,
            system_prompt: str,
            user_prompt: str,
            temperature: float = 0.1,
            timeout_seconds: float | None = None,
            deadline_monotonic: float | None = None,
        ) -> GenerationResult:
            raise AssertionError("live provider must not be called")

    with pytest.raises(
        UpdateThreadWorkerError,
        match="update_thread_live_provider_not_authorized",
    ):
        UpdateThreadWorker(session_factory, snapshot_store, _LiveProvider())


def test_update_thread_worker_rejects_unsupported_task_type_before_provider_call(
    session_factory: sessionmaker[Session],
    snapshot_store: SnapshotStore,
    rw3_fixture: Fixture,
) -> None:
    _, created = _create_task(session_factory, rw3_fixture)
    with session_factory.begin() as session:
        task = session.get(Task, created.task_id)
        assert task is not None and task.status == "pending"
        task.task_type = "ingest_source"

    provider = _FakeUpdateThreadProvider('{"proposals":[]}')
    worker = UpdateThreadWorker(session_factory, snapshot_store, provider)

    with pytest.raises(
        UpdateThreadWorkerError,
        match="update_thread_task_shape_invalid",
    ):
        worker.run(created.task_id)

    assert provider.calls == 0


def test_update_thread_context_schema_excludes_team_experience_projection(
    session_factory: sessionmaker[Session],
    snapshot_store: SnapshotStore,
    rw3_fixture: Fixture,
) -> None:
    _, created = _create_task(session_factory, rw3_fixture)
    TaskRuntime(session_factory, snapshot_store).admit(created.task_id)
    context = UpdateThreadContextAssembler(
        session_factory, snapshot_store
    ).assemble(created.task_id, 1)

    assert set(context.document) == {
        "schema_version",
        "task",
        "team",
        "thread",
        "policy",
        "hypotheses",
        "evidence_links",
        "source_snapshots",
        "manifest",
    }
    assert "team_experience" not in context.document
    assert "team_experience_passages" not in context.document


def test_update_thread_committed_result_is_rejected_for_other_task_types(
    session_factory: sessionmaker[Session],
    snapshot_store: SnapshotStore,
    rw3_fixture: Fixture,
) -> None:
    from core.task_runtime import TaskNotFinalizable, TerminalObservation

    with pytest.raises(
        TaskNotFinalizable,
        match="update_thread_result_wrong_task_type",
    ):
        TaskRuntime(session_factory, snapshot_store).finalize(
            TerminalObservation(
                task_id=rw3_fixture.source_task_id,
                attempt=1,
                result_category="success_update_thread_committed",
                observed_at=datetime.now(timezone.utc),
            )
        )


def test_update_thread_worker_receipt_and_charge_reconciliation_are_atomic(
    session_factory: sessionmaker[Session],
    snapshot_store: SnapshotStore,
    rw3_fixture: Fixture,
) -> None:
    _, created = _create_task(session_factory, rw3_fixture)
    provider = _FakeUpdateThreadProvider('{"proposals":[]}')
    worker = UpdateThreadWorker(session_factory, snapshot_store, provider)
    function_name = f"fail_rw3_receipt_{uuid4().hex}"
    trigger_name = f"fail_rw3_receipt_{uuid4().hex}"

    with session_factory.begin() as session:
        session.connection().exec_driver_sql(
            f"""
            CREATE FUNCTION {function_name}() RETURNS trigger AS $$
            BEGIN
                IF NEW.type = '{RECEIPT_EVENT_TYPE}' THEN
                    RAISE EXCEPTION 'injected receipt Event failure';
                END IF;
                RETURN NEW;
            END;
            $$ LANGUAGE plpgsql
            """
        )
        session.connection().exec_driver_sql(
            f"""
            CREATE TRIGGER {trigger_name}
            BEFORE INSERT ON events
            FOR EACH ROW EXECUTE FUNCTION {function_name}()
            """
        )

    try:
        with pytest.raises(UpdateThreadWorkerError):
            worker.run(created.task_id)
    finally:
        with session_factory.begin() as session:
            session.connection().exec_driver_sql(
                f"DROP TRIGGER IF EXISTS {trigger_name} ON events"
            )
            session.connection().exec_driver_sql(
                f"DROP FUNCTION IF EXISTS {function_name}()"
            )

    assert provider.calls == 1
    with session_factory() as session:
        receipt = session.scalar(
            select(Event).where(
                Event.task_id == created.task_id,
                Event.type == RECEIPT_EVENT_TYPE,
            )
        )
        reconciled_event = session.scalar(
            select(Event).where(
                Event.task_id == created.task_id,
                Event.type == "generation_cost_reconciled",
            )
        )
        unknown_event = session.scalar(
            select(Event).where(
                Event.task_id == created.task_id,
                Event.type == "generation_cost_unknown",
            )
        )
        charge = session.scalar(
            select(TaskGenerationCharge).where(
                TaskGenerationCharge.task_id == created.task_id
            )
        )
        task = session.get(Task, created.task_id)
        assert receipt is None
        assert reconciled_event is None
        assert unknown_event is not None
        assert charge is not None
        assert charge.status == "unknown"
        assert charge.accounted_cost_usd is None
        assert task is not None
        assert task.status == "failed"


def test_update_thread_worker_commits_typed_proposal_with_model_actor(
    session_factory: sessionmaker[Session],
    snapshot_store: SnapshotStore,
    rw3_fixture: Fixture,
) -> None:
    _, created = _create_task(session_factory, rw3_fixture)
    hypothesis_id = uuid4()
    raw_completion = json.dumps(
        {
            "proposals": [
                {
                    "kind": "hypothesis_create",
                    "key": "create-hypothesis-supply-pressure",
                    "hypothesis_id": str(hypothesis_id),
                    "statement": "Supply pressure is likely to persist.",
                    "confidence": "low",
                }
            ]
        },
        separators=(",", ":"),
    )
    provider = _FakeUpdateThreadProvider(raw_completion)
    worker = UpdateThreadWorker(session_factory, snapshot_store, provider)

    result = worker.run(created.task_id)

    assert provider.calls == 1
    assert len(result.proposals) == 1
    assert result.proposals[0].hypothesis_id == hypothesis_id
    with session_factory() as session:
        task = session.get(Task, created.task_id)
        proposal_event = session.get(Event, result.proposals_event_id)
        receipt_event = session.scalar(
            select(Event).where(
                Event.task_id == created.task_id,
                Event.type == RECEIPT_EVENT_TYPE,
            )
        )
        context_event = session.scalar(
            select(Event).where(
                Event.task_id == created.task_id,
                Event.type == CONTEXT_EVENT_TYPE,
            )
        )
        assert task is not None
        assert task.status == "done"
        assert proposal_event is not None
        assert receipt_event is not None
        assert context_event is not None
        assert len(proposal_event.payload["proposals"]) == 1
        assert proposal_event.payload["proposals"][0]["hypothesis_id"] == str(
            hypothesis_id
        )
        hypothesis = session.scalar(
            select(Hypothesis).where(
                Hypothesis.team_id == rw3_fixture.team_id
            )
        )
        assert hypothesis is not None
        assert hypothesis.id == hypothesis_id
        marker = session.scalar(
            select(Event).where(
                Event.task_id == created.task_id,
                Event.type == "update_thread_committed",
            )
        )
        assert marker is not None
        assert marker.payload["accepted_proposal_keys"] == [
            "create-hypothesis-supply-pressure"
        ]
        assert marker.payload["rejected_proposal_keys"] == []
        context_identity = {
            "context_event_id": str(context_event.id),
            "context_snapshot_ref": context_event.payload["snapshot_ref"],
            "context_content_hash": context_event.payload["content_hash"],
        }
        assert {
            key: receipt_event.payload[key] for key in context_identity
        } == context_identity
        assert {
            key: proposal_event.payload[key] for key in context_identity
        } == context_identity
        assert {
            key: marker.payload[key] for key in context_identity
        } == context_identity
        assert (
            marker.payload["proposal_fingerprint"]
            == proposal_event.payload["proposal_fingerprint"]
        )
        model_events = list(
            session.scalars(
                select(Event).where(
                    Event.task_id == created.task_id,
                    Event.type.in_(
                        (
                            "update_thread_proposal_accepted",
                            "update_thread_proposal_rejected",
                            "update_thread_committed",
                            "hypothesis_created",
                        )
                    ),
                )
            )
        )
        assert model_events
        assert all("operator_id" not in event.payload for event in model_events)
        completed_event = session.scalar(
            select(Event).where(
                Event.task_id == created.task_id,
                Event.type == "task_completed",
            )
        )
        assert completed_event is not None
        assert (
            completed_event.payload["result_category"]
            == "success_update_thread_committed"
        )


@pytest.mark.parametrize(
    ("invalid_confidences", "expected_accepted", "expected_rejected"),
    [
        ({"second"}, ["first"], ["second"]),
        ({"first", "second"}, [], ["first", "second"]),
    ],
)
def test_update_thread_model_commit_partitions_proposals_exhaustively(
    session_factory: sessionmaker[Session],
    snapshot_store: SnapshotStore,
    rw3_fixture: Fixture,
    invalid_confidences: set[str],
    expected_accepted: list[str],
    expected_rejected: list[str],
) -> None:
    _, created = _create_task(session_factory, rw3_fixture)
    proposals = [
        {
            "kind": "hypothesis_create",
            "key": key,
            "hypothesis_id": str(uuid4()),
            "statement": f"Proposal {key}.",
            "confidence": "moderate" if key in invalid_confidences else "low",
        }
        for key in ("first", "second")
    ]
    provider = _FakeUpdateThreadProvider(
        json.dumps({"proposals": proposals}, separators=(",", ":"))
    )

    UpdateThreadWorker(session_factory, snapshot_store, provider).run(
        created.task_id
    )

    with session_factory() as session:
        task = session.get(Task, created.task_id)
        marker_type = (
            "update_thread_rejected"
            if not expected_accepted
            else "update_thread_committed"
        )
        marker = session.scalar(
            select(Event).where(
                Event.task_id == created.task_id,
                Event.type == marker_type,
            )
        )
        assert task is not None
        assert task.status == ("failed" if not expected_accepted else "done")
        assert marker is not None
        assert marker.payload["accepted_proposal_keys"] == expected_accepted
        assert marker.payload["rejected_proposal_keys"] == expected_rejected
        assert len(
            list(
                session.scalars(
                    select(Event).where(
                        Event.task_id == created.task_id,
                        Event.type == "update_thread_proposal_accepted",
                    )
                )
            )
        ) == len(expected_accepted)
        assert len(
            list(
                session.scalars(
                    select(Event).where(
                        Event.task_id == created.task_id,
                        Event.type == "update_thread_proposal_rejected",
                    )
                )
            )
        ) == len(expected_rejected)
        assert len(
            list(
                session.scalars(
                    select(Hypothesis).where(
                        Hypothesis.team_id == rw3_fixture.team_id
                    )
                )
            )
        ) == len(expected_accepted)


def test_update_thread_worker_terminalizes_generation_cost_overrun_without_writes(
    session_factory: sessionmaker[Session],
    snapshot_store: SnapshotStore,
    rw3_fixture: Fixture,
) -> None:
    class _OverrunProvider(_FakeUpdateThreadProvider):
        def generate_raw(
            self,
            *,
            system_prompt: str,
            user_prompt: str,
            temperature: float = 0.1,
            timeout_seconds: float | None = None,
            deadline_monotonic: float | None = None,
        ) -> GenerationResult:
            self.calls += 1
            self.timeout_seconds = timeout_seconds
            return GenerationResult(
                content={},
                model=self.model,
                usage=GenerationUsage(
                    input_tokens=100,
                    output_tokens=129,
                    estimated_cost_usd=Decimal("0"),
                ),
                elapsed_seconds=0.001,
                request_id="rw3-overrun-request",
                raw_content=self.raw_completion,
            )

    _, created = _create_task(session_factory, rw3_fixture)
    provider = _OverrunProvider('{"proposals":[]}')
    worker = UpdateThreadWorker(session_factory, snapshot_store, provider)

    with pytest.raises(
        UpdateThreadWorkerError,
        match="generation_cost_overrun",
    ):
        worker.run(created.task_id)

    assert provider.calls == 1
    with session_factory() as session:
        task = session.get(Task, created.task_id)
        charge = session.scalar(
            select(TaskGenerationCharge).where(
                TaskGenerationCharge.task_id == created.task_id
            )
        )
        receipt = session.scalar(
            select(Event).where(
                Event.task_id == created.task_id,
                Event.type == RECEIPT_EVENT_TYPE,
            )
        )
        overrun_event = session.scalar(
            select(Event).where(
                Event.task_id == created.task_id,
                Event.type == "generation_cost_overrun",
            )
        )
        failed_event = session.scalar(
            select(Event).where(
                Event.task_id == created.task_id,
                Event.type == "task_failed",
            )
        )
        assert task is not None and task.status == "failed"
        assert charge is not None and charge.status == "overrun"
        assert receipt is not None
        assert overrun_event is not None
        assert failed_event is not None
        assert failed_event.payload["failure_reason"] == "generation_cost_overrun"
        assert session.scalar(
            select(Event.id).where(
                Event.task_id == created.task_id,
                Event.type.in_(
                    (
                        PROPOSALS_EVENT_TYPE,
                        "update_thread_proposal_accepted",
                        "update_thread_proposal_rejected",
                        "update_thread_committed",
                        "update_thread_rejected",
                        "update_thread_recovery_inconsistent",
                    )
                ),
            )
        ) is None
        assert session.scalar(
            select(Hypothesis.id).where(
                Hypothesis.team_id == rw3_fixture.team_id
            )
        ) is None
        assert session.scalar(
            select(EvidenceLink.id).where(
                EvidenceLink.originating_task_id == created.task_id
            )
        ) is None


def test_model_commit_savepoint_rolls_back_staged_writes_before_inconsistent_marker(
    monkeypatch: pytest.MonkeyPatch,
    session_factory: sessionmaker[Session],
    snapshot_store: SnapshotStore,
    rw3_fixture: Fixture,
) -> None:
    from core.models import ConfidenceChange
    from core.world_memory import WorldMemoryCommitService, WorldMemoryError

    _, created = _create_task(session_factory, rw3_fixture)
    hypothesis_id = uuid4()
    provider = _FakeUpdateThreadProvider(
        json.dumps(
            {
                "proposals": [
                    {
                        "kind": "hypothesis_create",
                        "key": "stage-then-fail",
                        "hypothesis_id": str(hypothesis_id),
                        "statement": "This staged row must be rolled back.",
                        "confidence": "low",
                    }
                ]
            },
            separators=(",", ":"),
        )
    )
    original_commit = WorldMemoryCommitService.commit_model_in_session

    def commit_then_raise(
        self: WorldMemoryCommitService,
        session: Session,
        task: Task,
        attempt: int,
        envelope=None,
    ):
        original_commit(self, session, task, attempt, envelope)
        raise WorldMemoryError("injected_post_stage_integrity_failure")

    monkeypatch.setattr(
        WorldMemoryCommitService,
        "commit_model_in_session",
        commit_then_raise,
    )

    UpdateThreadWorker(session_factory, snapshot_store, provider).run(
        created.task_id
    )

    assert provider.calls == 1
    with session_factory() as session:
        task = session.get(Task, created.task_id)
        receipt = session.scalar(
            select(Event).where(
                Event.task_id == created.task_id,
                Event.type == RECEIPT_EVENT_TYPE,
            )
        )
        proposal_event = session.scalar(
            select(Event).where(
                Event.task_id == created.task_id,
                Event.type == PROPOSALS_EVENT_TYPE,
            )
        )
        inconsistent = session.scalar(
            select(Event).where(
                Event.task_id == created.task_id,
                Event.type == "update_thread_recovery_inconsistent",
            )
        )
        assert task is not None and task.status == "failed"
        assert receipt is not None
        assert proposal_event is not None
        assert inconsistent is not None
        assert session.get(Hypothesis, hypothesis_id) is None
        assert session.scalar(
            select(EvidenceLink.id).where(
                EvidenceLink.originating_task_id == created.task_id
            )
        ) is None
        assert session.scalar(
            select(ConfidenceChange.id).where(
                ConfidenceChange.created_by_task_id == created.task_id
            )
        ) is None
        assert session.scalar(
            select(Event.id).where(
                Event.task_id == created.task_id,
                Event.type.in_(
                    (
                        "hypothesis_created",
                        "evidence_link_added",
                        "confidence_changed",
                        "hypothesis_rejected",
                        "hypothesis_superseded",
                        "update_thread_proposal_accepted",
                        "update_thread_proposal_rejected",
                        "update_thread_committed",
                        "update_thread_rejected",
                    )
                ),
            )
        ) is None


@pytest.mark.parametrize("field", ["schema_version", "attempt"])
def test_model_proposal_disposition_event_rejects_boolean_integer_substitution(
    session_factory: sessionmaker[Session],
    snapshot_store: SnapshotStore,
    rw3_fixture: Fixture,
    field: str,
) -> None:
    from core.world_memory import (
        WorldMemoryError,
        load_model_update_thread_envelope,
        validate_model_update_thread_marker,
    )

    _, created = _create_task(session_factory, rw3_fixture)
    hypothesis_id = uuid4()
    provider = _FakeUpdateThreadProvider(
        json.dumps(
            {
                "proposals": [
                    {
                        "kind": "hypothesis_create",
                        "key": "strict-integer-fields",
                        "hypothesis_id": str(hypothesis_id),
                        "statement": "Boolean integers are not valid provenance.",
                        "confidence": "low",
                    }
                ]
            },
            separators=(",", ":"),
        )
    )
    UpdateThreadWorker(session_factory, snapshot_store, provider).run(
        created.task_id
    )

    with session_factory.begin() as session:
        accepted_event = session.scalar(
            select(Event).where(
                Event.task_id == created.task_id,
                Event.type == "update_thread_proposal_accepted",
            )
        )
        assert accepted_event is not None
        payload = dict(accepted_event.payload)
        payload[field] = True
        session.execute(
            update(Event)
            .where(Event.id == accepted_event.id)
            .values(payload=payload)
        )

    with session_factory() as session:
        task = session.get(Task, created.task_id)
        marker = session.scalar(
            select(Event).where(
                Event.task_id == created.task_id,
                Event.type == "update_thread_committed",
            )
        )
        assert task is not None
        assert marker is not None
        envelope = load_model_update_thread_envelope(
            session, task, 1, snapshot_store
        )
        with pytest.raises(
            WorldMemoryError,
            match="update_thread_proposal_event_invalid",
        ):
            validate_model_update_thread_marker(
                session, task, envelope, marker, snapshot_store
            )



# RW3.4 test-only proof obligations: model proposal boundaries and fingerprint.

def _model_proposal(index: int) -> dict[str, object]:
    return {
        "kind": "hypothesis_create",
        "key": f"hypothesis-{index}",
        "hypothesis_id": str(UUID(int=index + 1)),
        "statement": f"Hypothesis {index}",
        "confidence": "low",
    }


def test_model_response_rejects_duplicate_json_object_keys() -> None:
    raw = '{"proposals":[],"proposals":[{"kind":"hypothesis_create"}]}'
    with pytest.raises(worker_module._ModelOutputValidationError) as caught:
        worker_module._parse_model_response(raw)

    assert isinstance(caught.value, ValueError)
    assert str(caught.value) == "duplicate_json_object_key"
    assert caught.value.category == "duplicate_json_object_key"
    assert caught.value.detail == "key=proposals"


@pytest.mark.parametrize(
    ("duplicate_key", "expected_key"),
    [
        ("  bad \n\x01 key  ", "bad key"),
        ("x" * 80, "x" * 64),
    ],
)
def test_model_response_sanitizes_duplicate_json_object_key_diagnostic(
    duplicate_key: str,
    expected_key: str,
) -> None:
    encoded_key = json.dumps(duplicate_key)
    raw = '{"proposals":[],' + encoded_key + ':0,' + encoded_key + ':1}'

    with pytest.raises(worker_module._ModelOutputValidationError) as caught:
        worker_module._parse_model_response(raw)

    assert isinstance(caught.value, ValueError)
    assert str(caught.value) == "duplicate_json_object_key"
    assert caught.value.detail == f"key={expected_key}"


@pytest.mark.parametrize("constant", ["NaN", "Infinity", "-Infinity"])
def test_model_response_rejects_nonstandard_json_constants(constant: str) -> None:
    raw = '{"proposals":[],"extra":' + constant + "}"
    with pytest.raises(ValueError, match="nonstandard_json_constant"):
        worker_module._parse_model_response(raw)


def test_model_response_rejects_unknown_top_level_fields() -> None:
    raw = json.dumps({"proposals": [], "operator_id": "forged"})
    with pytest.raises(ValidationError):
        worker_module._parse_model_response(raw)


def test_model_proposal_count_accepts_eight_and_rejects_nine() -> None:
    accepted = worker_module._parse_model_response(
        json.dumps({"proposals": [_model_proposal(i) for i in range(8)]})
    )
    assert len(accepted.proposals) == 8

    with pytest.raises(ValidationError):
        worker_module._parse_model_response(
            json.dumps({"proposals": [_model_proposal(i) for i in range(9)]})
        )


def test_operator_update_proposal_count_remains_sixty_four() -> None:
    proposals = [
        HypothesisCreateProposal(
            kind="hypothesis_create",
            key=f"operator-hypothesis-{index}",
            hypothesis_id=UUID(int=index + 1),
            statement=f"Operator hypothesis {index}",
            confidence="low",
        )
        for index in range(64)
    ]
    request = OperatorUpdateRequest(
        thread_id=UUID(int=1000),
        idempotency_key=UUID(int=1001),
        proposals=proposals,
    )
    assert len(request.proposals) == 64

    with pytest.raises(ValidationError):
        OperatorUpdateRequest(
            thread_id=UUID(int=1000),
            idempotency_key=UUID(int=1002),
            proposals=[
                *proposals,
                HypothesisCreateProposal(
                    kind="hypothesis_create",
                    key="operator-hypothesis-64",
                    hypothesis_id=UUID(int=65),
                    statement="Operator hypothesis 64",
                    confidence="low",
                ),
            ],
        )


def test_model_proposal_fingerprint_has_canonical_golden_vector() -> None:
    context = SimpleNamespace(
        event_id=UUID("00000000-0000-0000-0000-000000000006"),
        snapshot_ref="sha256:context-snapshot",
        content_hash="sha256:" + "a" * 64,
    )
    proposal = _model_proposal(6)
    proposal["key"] = "create-one"
    proposal["statement"] = "Supply pressure persists."
    proposals = [proposal]
    actual = worker_module._fingerprint(
        task_id=UUID("00000000-0000-0000-0000-000000000001"),
        team_id=UUID("00000000-0000-0000-0000-000000000002"),
        thread_id=UUID("00000000-0000-0000-0000-000000000003"),
        attempt=1,
        policy_version=2,
        receipt_event_id=UUID("00000000-0000-0000-0000-000000000004"),
        context=context,
        charge_id=UUID("00000000-0000-0000-0000-000000000005"),
        proposals=proposals,
    )
    assert actual == (
        "sha256:57921c654b93a07f8d30065377d8e77b109394676482359c2007cb005d546893"
    )
    assert worker_module._canonical_json(
        {
            "z": "آخر",
            "a": ["first", "second"],
        }
    ) == '{"a":["first","second"],"z":"آخر"}'.encode("utf-8")


def test_model_proposal_fingerprint_preserves_proposal_array_order() -> None:
    context = SimpleNamespace(
        event_id=UUID("00000000-0000-0000-0000-000000000006"),
        snapshot_ref="sha256:context-snapshot",
        content_hash="sha256:" + "a" * 64,
    )
    proposals = [_model_proposal(1), _model_proposal(2)]
    arguments = {
        "task_id": UUID("00000000-0000-0000-0000-000000000001"),
        "team_id": UUID("00000000-0000-0000-0000-000000000002"),
        "thread_id": UUID("00000000-0000-0000-0000-000000000003"),
        "attempt": 1,
        "policy_version": 2,
        "receipt_event_id": UUID("00000000-0000-0000-0000-000000000004"),
        "context": context,
        "charge_id": UUID("00000000-0000-0000-0000-000000000005"),
    }
    forward = worker_module._fingerprint(**arguments, proposals=proposals)
    reverse = worker_module._fingerprint(
        **arguments, proposals=list(reversed(proposals))
    )
    assert forward != reverse


@pytest.mark.parametrize(
    ("principal", "error_type"),
    [
        (None, InvalidOperatorPrincipal),
        (
            TrustedOperatorPrincipal(
                issuer="https://host.example/identity",
                subject="",
                grants=frozenset(),
            ),
            InvalidOperatorPrincipal,
        ),
    ],
)
def test_creator_rejects_missing_or_malformed_principal_without_task_or_event(
    session_factory: sessionmaker[Session],
    rw3_fixture: Fixture,
    principal: TrustedOperatorPrincipal | None,
    error_type: type[Exception],
) -> None:
    request = UpdateThreadTaskRequest(rw3_fixture.thread_id, uuid4())
    with pytest.raises(error_type):
        OperatorApplicationAdapter(session_factory).create_update_thread_task(
            principal, request  # type: ignore[arg-type]
        )
    with session_factory() as session:
        assert session.scalar(
            select(Task.id).where(
                Task.team_id == rw3_fixture.team_id,
                Task.task_type == "update_thread",
            )
        ) is None
        assert session.scalar(
            select(Event.id).where(
                Event.type == REQUEST_EVENT_TYPE,
                Event.payload["team_id"].as_string() == str(rw3_fixture.team_id),
            )
        ) is None


def test_creator_rejects_wrong_team_grant_without_task_or_event(
    session_factory: sessionmaker[Session],
    rw3_fixture: Fixture,
) -> None:
    request = UpdateThreadTaskRequest(rw3_fixture.thread_id, uuid4())
    principal = TrustedOperatorPrincipal(
        issuer="https://host.example/identity",
        subject="rw3-operator",
        grants=frozenset({OperatorGrant(uuid4(), "request_update_thread")}),
    )
    with pytest.raises(OperatorNotAuthorized):
        OperatorApplicationAdapter(session_factory).create_update_thread_task(
            principal, request
        )
    with session_factory() as session:
        assert session.scalar(
            select(Task.id).where(
                Task.team_id == rw3_fixture.team_id,
                Task.task_type == "update_thread",
            )
        ) is None
        assert session.scalar(
            select(Event.id).where(
                Event.type == REQUEST_EVENT_TYPE,
                Event.task_id.in_(
                    select(Task.id).where(Task.team_id == rw3_fixture.team_id)
                ),
            )
        ) is None


def test_creator_rejects_inactive_team_without_task_or_event(
    session_factory: sessionmaker[Session],
    rw3_fixture: Fixture,
) -> None:
    with session_factory.begin() as session:
        team = session.get(Team, rw3_fixture.team_id)
        assert team is not None
        team.status = "inactive"
    request = UpdateThreadTaskRequest(rw3_fixture.thread_id, uuid4())
    with pytest.raises(
        OperatorApplicationError, match="update_thread_team_not_active"
    ):
        OperatorApplicationAdapter(session_factory).create_update_thread_task(
            _principal(rw3_fixture.team_id), request
        )
    with session_factory() as session:
        assert session.scalar(
            select(Task.id).where(Task.team_id == rw3_fixture.team_id)
        ) is not None  # The source fixture Task remains; no update_thread Task exists.
        assert session.scalar(
            select(Task.id).where(
                Task.team_id == rw3_fixture.team_id,
                Task.task_type == "update_thread",
            )
        ) is None


def test_creator_rejects_resolved_thread_without_task_or_event(
    session_factory: sessionmaker[Session],
    rw3_fixture: Fixture,
) -> None:
    with session_factory.begin() as session:
        thread = session.get(Thread, rw3_fixture.thread_id)
        assert thread is not None
        thread.status = "resolved"
    request = UpdateThreadTaskRequest(rw3_fixture.thread_id, uuid4())
    with pytest.raises(
        OperatorApplicationError, match="update_thread_target_not_available"
    ):
        OperatorApplicationAdapter(session_factory).create_update_thread_task(
            _principal(rw3_fixture.team_id), request
        )
    with session_factory() as session:
        assert session.scalar(
            select(Task.id).where(
                Task.team_id == rw3_fixture.team_id,
                Task.task_type == "update_thread",
            )
        ) is None


@pytest.mark.parametrize(
    "field",
    [
        "operator_id",
        "actor_type",
        "task_id",
        "team_id",
        "thread_id",
        "policy_version",
        "budget",
        "charge_id",
        "write_scope",
        "authority",
    ],
)
def test_model_proposal_rejects_forged_authority_fields(field: str) -> None:
    proposal = _model_proposal(0)
    proposal[field] = "forged"
    with pytest.raises(ValidationError):
        worker_module._parse_model_response(
            json.dumps({"proposals": [proposal]})
        )


def test_creator_rejects_cross_team_thread_without_task_or_event(
    session_factory: sessionmaker[Session],
    rw3_fixture: Fixture,
) -> None:
    foreign_team_id, foreign_thread_id = uuid4(), uuid4()
    with session_factory.begin() as session:
        session.add(
            Team(id=foreign_team_id, domain="foreign_rw3_test", status="active")
        )
        session.flush()
        session.add(
            TeamPolicy(
                id=uuid4(),
                team_id=foreign_team_id,
                version=1,
                schema_version=1,
                rules={},
            )
        )
        session.add(
            Thread(
                id=foreign_thread_id,
                team_id=foreign_team_id,
                domain="foreign_rw3_test",
                title="Foreign Thread",
                status="active",
            )
        )
        session.flush()

    request = UpdateThreadTaskRequest(foreign_thread_id, uuid4())
    with pytest.raises(OperatorNotAuthorized):
        OperatorApplicationAdapter(session_factory).create_update_thread_task(
            _principal(rw3_fixture.team_id), request
        )

    with session_factory() as session:
        assert session.scalar(
            select(Task.id).where(
                Task.team_id == foreign_team_id,
                Task.task_type == "update_thread",
            )
        ) is None
        assert session.scalar(
            select(Event.id).where(
                Event.type == REQUEST_EVENT_TYPE,
                Event.task_id.in_(
                    select(Task.id).where(
                        Task.team_id == foreign_team_id,
                        Task.task_type == "update_thread",
                    )
                ),
            )
        ) is None

    with session_factory.begin() as session:
        session.execute(delete(Thread).where(Thread.id == foreign_thread_id))
        session.execute(
            delete(TeamPolicy).where(TeamPolicy.team_id == foreign_team_id)
        )
        session.execute(delete(Team).where(Team.id == foreign_team_id))


def test_proposal_only_recovery_fails_closed_without_business_writes(
    session_factory: sessionmaker[Session],
    snapshot_store: SnapshotStore,
    rw3_fixture: Fixture,
) -> None:
    _, created = _create_task(session_factory, rw3_fixture)
    hypothesis_id = uuid4()
    provider = _FakeUpdateThreadProvider(
        json.dumps(
            {
                "proposals": [
                    {
                        "kind": "hypothesis_create",
                        "key": "proposal-without-receipt",
                        "hypothesis_id": str(hypothesis_id),
                        "statement": (
                            "A proposal without its generation receipt is invalid."
                        ),
                        "confidence": "low",
                    }
                ]
            },
            separators=(",", ":"),
        )
    )
    worker = UpdateThreadWorker(session_factory, snapshot_store, provider)
    function_name = f"fail_rw3_commit_{uuid4().hex}"
    trigger_name = f"fail_rw3_commit_{uuid4().hex}"

    with session_factory.begin() as session:
        session.connection().exec_driver_sql(
            f"""
            CREATE FUNCTION {function_name}() RETURNS trigger AS $$
            BEGIN
                RAISE EXCEPTION 'injected model commit failure';
            END;
            $$ LANGUAGE plpgsql
            """
        )
        session.connection().exec_driver_sql(
            f"""
            CREATE TRIGGER {trigger_name}
            BEFORE INSERT ON hypotheses
            FOR EACH ROW EXECUTE FUNCTION {function_name}()
            """
        )

    try:
        with pytest.raises(UpdateThreadProposalPersistencePending):
            worker.run(created.task_id)
    finally:
        with session_factory.begin() as session:
            session.connection().exec_driver_sql(
                f"DROP TRIGGER IF EXISTS {trigger_name} ON hypotheses"
            )
            session.connection().exec_driver_sql(
                f"DROP FUNCTION IF EXISTS {function_name}()"
            )

    assert provider.calls == 1
    with session_factory.begin() as session:
        receipt = session.scalar(
            select(Event).where(
                Event.task_id == created.task_id,
                Event.type == RECEIPT_EVENT_TYPE,
            )
        )
        proposal_event = session.scalar(
            select(Event).where(
                Event.task_id == created.task_id,
                Event.type == PROPOSALS_EVENT_TYPE,
            )
        )
        started = session.scalar(
            select(Event.created_at).where(
                Event.task_id == created.task_id,
                Event.type == "task_started",
            )
        )
        assert receipt is not None
        assert proposal_event is not None
        assert started is not None
        session.delete(receipt)

    recovered = TaskRuntime(
        session_factory, snapshot_store
    ).recover_interrupted(now=started + timedelta(seconds=61))

    assert recovered.failed == (created.task_id,)
    assert provider.calls == 1
    with session_factory() as session:
        task = session.get(Task, created.task_id)
        inconsistent = session.scalar(
            select(Event).where(
                Event.task_id == created.task_id,
                Event.type == "update_thread_recovery_inconsistent",
            )
        )
        assert task is not None and task.status == "failed"
        assert inconsistent is not None
        assert inconsistent.payload["failure_category"] == (
            "update_thread_recovery_inconsistent"
        )
        assert session.scalar(
            select(Hypothesis.id).where(Hypothesis.id == hypothesis_id)
        ) is None
        assert session.scalar(
            select(Event.id).where(
                Event.task_id == created.task_id,
                Event.type.in_(
                    (
                        "update_thread_proposal_accepted",
                        "update_thread_proposal_rejected",
                        "update_thread_committed",
                        "update_thread_rejected",
                    )
                ),
            )
        ) is None


def test_malformed_receipt_without_inconsistency_marker_blocks_finalization(
    monkeypatch: pytest.MonkeyPatch,
    session_factory: sessionmaker[Session],
    snapshot_store: SnapshotStore,
    rw3_fixture: Fixture,
) -> None:
    from sqlalchemy.exc import OperationalError

    from core.world_memory import WorldMemoryCommitService

    _, created = _create_task(session_factory, rw3_fixture)
    provider = _FakeUpdateThreadProvider(
        json.dumps(
            {
                "proposals": [
                    {
                        "kind": "hypothesis_create",
                        "key": "malformed-receipt",
                        "hypothesis_id": str(uuid4()),
                        "statement": (
                            "A malformed receipt cannot authorize finalization."
                        ),
                        "confidence": "low",
                    }
                ]
            },
            separators=(",", ":"),
        )
    )

    def transient_commit_failure(
        self: WorldMemoryCommitService,
        session: Session,
        task: Task,
        attempt: int,
    ) -> None:
        raise OperationalError(
            "injected serialization failure", {}, RuntimeError("retry")
        )

    monkeypatch.setattr(
        WorldMemoryCommitService,
        "resume_update_thread_in_session",
        transient_commit_failure,
    )
    with pytest.raises(UpdateThreadProposalPersistencePending):
        UpdateThreadWorker(session_factory, snapshot_store, provider).run(
            created.task_id
        )

    with session_factory.begin() as session:
        receipt = session.scalar(
            select(Event).where(
                Event.task_id == created.task_id,
                Event.type == RECEIPT_EVENT_TYPE,
            )
        )
        assert receipt is not None
        payload = dict(receipt.payload)
        payload["task_id"] = str(uuid4())
        session.execute(
            update(Event)
            .where(Event.id == receipt.id)
            .values(payload=payload)
        )
        assert session.scalar(
            select(Event.id).where(
                Event.task_id == created.task_id,
                Event.type == "update_thread_recovery_inconsistent",
            )
        ) is None

    observation = TerminalObservation(
        task_id=created.task_id,
        attempt=1,
        result_category="terminal_failure",
        observed_at=datetime.now(timezone.utc),
        failure_reason="test_terminal_failure",
    )
    with pytest.raises(
        TaskNotFinalizable,
        match="update_thread_generation_receipt_invalid",
    ):
        TaskRuntime(session_factory, snapshot_store).finalize(observation)

    with session_factory() as session:
        task = session.get(Task, created.task_id)
        assert task is not None and task.status == "running"
        assert session.scalar(
            select(Event.id).where(
                Event.task_id == created.task_id,
                Event.type == "task_failed",
            )
        ) is None
        assert session.scalar(
            select(Event.id).where(
                Event.task_id == created.task_id,
                Event.type == "update_thread_recovery_inconsistent",
            )
        ) is None



def test_context_rejects_evidence_signal_from_another_team_domain(
    session_factory: sessionmaker[Session],
    snapshot_store: SnapshotStore,
    rw3_fixture: Fixture,
) -> None:
    _, created = _create_task(session_factory, rw3_fixture)
    _admit_fixture_task(session_factory, created.task_id)
    foreign_signal_id = uuid4()
    with session_factory.begin() as session:
        session.add(
            Signal(
                id=foreign_signal_id,
                domain="foreign_rw3_test",
                source_type="fixture",
                origin_url=f"https://example.test/foreign/{foreign_signal_id}",
                fetched_at=datetime.now(timezone.utc),
                content_hash=rw3_fixture.snapshot_hash,
                snapshot_ref=rw3_fixture.snapshot_ref,
            )
        )
        session.flush()
    _seed_hypothesis_and_link(
        session_factory,
        rw3_fixture,
        signal_id=foreign_signal_id,
    )

    assembler = UpdateThreadContextAssembler(session_factory, snapshot_store)
    with pytest.raises(
        UpdateThreadContextError,
        match="update_thread_signal_team_mismatch",
    ):
        assembler.assemble(created.task_id, 1)

    with session_factory() as session:
        assert session.scalar(
            select(Event.id).where(
                Event.task_id == created.task_id,
                Event.type == CONTEXT_EVENT_TYPE,
            )
        ) is None



def test_update_thread_worker_never_invokes_team_experience_retrieval(
    monkeypatch: pytest.MonkeyPatch,
    session_factory: sessionmaker[Session],
    snapshot_store: SnapshotStore,
    rw3_fixture: Fixture,
) -> None:
    from core.knowledge_index import HybridKnowledgeRetriever

    retrieval_calls = 0

    def reject_team_experience_retrieval(
        self: HybridKnowledgeRetriever, team_id: UUID, query: str
    ):
        nonlocal retrieval_calls
        retrieval_calls += 1
        raise AssertionError("update_thread must not retrieve Team Experience")

    monkeypatch.setattr(
        HybridKnowledgeRetriever,
        "retrieve",
        reject_team_experience_retrieval,
    )
    _, created = _create_task(session_factory, rw3_fixture)
    provider = _FakeUpdateThreadProvider('{"proposals":[]}')
    UpdateThreadWorker(session_factory, snapshot_store, provider).run(
        created.task_id
    )

    assert provider.calls == 1
    assert retrieval_calls == 0
    with session_factory() as session:
        context_event = session.scalar(
            select(Event).where(
                Event.task_id == created.task_id,
                Event.type == CONTEXT_EVENT_TYPE,
            )
        )
        assert context_event is not None
        context_bytes = snapshot_store.read(context_event.payload["snapshot_ref"])
        context_document = json.loads(context_bytes)
        assert "team_experience" not in context_document
        assert "team_experience_passages" not in context_document



def test_model_marker_validator_rejects_operator_event_family(
    session_factory: sessionmaker[Session],
    snapshot_store: SnapshotStore,
    rw3_fixture: Fixture,
) -> None:
    from core.world_memory import (
        WorldMemoryError,
        load_model_update_thread_envelope,
        validate_model_update_thread_marker,
    )

    _, created = _create_task(session_factory, rw3_fixture)
    hypothesis_id = uuid4()
    provider = _FakeUpdateThreadProvider(
        json.dumps(
            {
                "proposals": [
                    {
                        "kind": "hypothesis_create",
                        "key": "actor-family",
                        "hypothesis_id": str(hypothesis_id),
                        "statement": "Model marker family must remain distinct.",
                        "confidence": "low",
                    }
                ]
            },
            separators=(",", ":"),
        )
    )
    UpdateThreadWorker(session_factory, snapshot_store, provider).run(
        created.task_id
    )

    with session_factory() as session:
        task = session.get(Task, created.task_id)
        assert task is not None
        envelope = load_model_update_thread_envelope(
            session, task, 1, snapshot_store
        )
        operator_marker = Event(
            id=uuid4(),
            task_id=created.task_id,
            type="operator_update_committed",
            payload={},
            created_at=datetime.now(timezone.utc),
        )
        with pytest.raises(
            WorldMemoryError,
            match="update_thread_commit_marker_invalid",
        ):
            validate_model_update_thread_marker(
                session, task, envelope, operator_marker, snapshot_store
            )



@pytest.mark.parametrize(
    "proposal",
    [
        {
            "kind": "hypothesis_create",
            "key": "invalid-reference",
            "hypothesis_id": "not-a-uuid",
            "statement": "Malformed references must not pass parsing.",
            "confidence": "low",
        },
        {
            "kind": "evidence_link_add",
            "key": "missing-source-reference",
            "hypothesis_id": str(UUID(int=1)),
            "source_kind": "signal",
            "signal_id": None,
            "outcome_id": None,
            "stance": "supports",
        },
        {
            "kind": "unsupported_proposal_kind",
            "key": "unsupported-kind",
        },
    ],
)
def test_model_response_rejects_unsupported_shapes_and_invalid_references(
    proposal: dict[str, object],
) -> None:
    with pytest.raises(ValidationError):
        worker_module._parse_model_response(
            json.dumps({"proposals": [proposal]})
        )



def test_model_worker_accepted_evidence_touches_preexisting_hypothesis_at_commit_time(
    session_factory: sessionmaker[Session],
    snapshot_store: SnapshotStore,
    rw3_fixture: Fixture,
) -> None:
    _, created = _create_task(session_factory, rw3_fixture)
    original_touch = datetime(2020, 1, 2, 3, 4, 5, tzinfo=timezone.utc)
    hypothesis_id, _ = _seed_hypothesis_and_link(
        session_factory,
        rw3_fixture,
        hypothesis_id=uuid4(),
        created_at=original_touch,
    )
    with session_factory.begin() as session:
        hypothesis = session.get(Hypothesis, hypothesis_id)
        assert hypothesis is not None
        hypothesis.last_touched_at = original_touch

    quote_start = _CONTENT.decode("utf-8").index(_QUOTE)
    quote_end = quote_start + len(_QUOTE)
    provider = _FakeUpdateThreadProvider(
        json.dumps(
            {
                "proposals": [
                    {
                        "kind": "evidence_link_add",
                        "key": "accepted-model-evidence-touches-hypothesis",
                        "hypothesis_id": str(hypothesis_id),
                        "source_kind": "signal",
                        "signal_id": str(rw3_fixture.signal_id),
                        "stance": "challenges",
                        "snapshot_ref": rw3_fixture.snapshot_ref,
                        "snapshot_hash": rw3_fixture.snapshot_hash,
                        "quote_text": _QUOTE,
                        "quote_start": quote_start,
                        "quote_end": quote_end,
                    }
                ]
            },
            separators=(",", ":"),
        )
    )
    result = UpdateThreadWorker(
        session_factory, snapshot_store, provider
    ).run(created.task_id)

    assert provider.calls == 1
    assert result.proposals
    with session_factory() as session:
        hypothesis = session.get(Hypothesis, hypothesis_id)
        marker = session.scalar(
            select(Event).where(
                Event.task_id == created.task_id,
                Event.type == "update_thread_committed",
            )
        )
        accepted = session.scalar(
            select(EvidenceLink).where(
                EvidenceLink.originating_task_id == created.task_id,
                EvidenceLink.hypothesis_id == hypothesis_id,
                EvidenceLink.stance == "challenges",
            )
        )
        assert hypothesis is not None
        assert marker is not None
        assert accepted is not None
        assert hypothesis.last_touched_at == marker.created_at
        assert hypothesis.last_touched_at > original_touch

@pytest.mark.parametrize(
    ("event_type", "field", "replacement"),
    [
        (RECEIPT_EVENT_TYPE, "context_event_id", str(UUID(int=9001))),
        (RECEIPT_EVENT_TYPE, "context_snapshot_ref", "sha256:" + "b" * 64),
        (RECEIPT_EVENT_TYPE, "context_content_hash", "sha256:" + "c" * 64),
        (PROPOSALS_EVENT_TYPE, "context_event_id", str(UUID(int=9002))),
        (PROPOSALS_EVENT_TYPE, "context_snapshot_ref", "sha256:" + "d" * 64),
        (PROPOSALS_EVENT_TYPE, "context_content_hash", "sha256:" + "e" * 64),
    ],
)
def test_empty_proposal_recovery_context_substitution_fails_closed(
    monkeypatch: pytest.MonkeyPatch,
    session_factory: sessionmaker[Session],
    snapshot_store: SnapshotStore,
    rw3_fixture: Fixture,
    event_type: str,
    field: str,
    replacement: str,
) -> None:
    _, created = _create_task(session_factory, rw3_fixture)
    provider = _FakeUpdateThreadProvider('{"proposals":[]}')
    worker = UpdateThreadWorker(session_factory, snapshot_store, provider)
    monkeypatch.setattr(worker._runtime, "finalize", lambda observation: None)

    result = worker.run(created.task_id)

    assert result.proposals == ()
    assert result.reconciliation.status == "reconciled"
    assert provider.calls == 1
    with session_factory.begin() as session:
        event = session.scalar(
            select(Event).where(
                Event.task_id == created.task_id,
                Event.type == event_type,
            )
        )
        started = session.scalar(
            select(Event.created_at).where(
                Event.task_id == created.task_id,
                Event.type == "task_started",
            )
        )
        assert event is not None and started is not None
        event.payload = {**event.payload, field: replacement}

    runtime = TaskRuntime(session_factory, snapshot_store)
    recovered = runtime.recover_interrupted(
        now=started + timedelta(seconds=61)
    )
    assert recovered.failed == (created.task_id,)
    assert recovered.completed == ()
    assert provider.calls == 1

    with session_factory() as session:
        task = session.get(Task, created.task_id)
        inconsistent = list(
            session.scalars(
                select(Event).where(
                    Event.task_id == created.task_id,
                    Event.type == "update_thread_recovery_inconsistent",
                )
            )
        )
        failed = list(
            session.scalars(
                select(Event).where(
                    Event.task_id == created.task_id,
                    Event.type == "task_failed",
                )
            )
        )
        outcomes = list(
            session.scalars(
                select(Outcome).where(
                    Outcome.recorded_by_task_id == created.task_id,
                    Outcome.outcome_type == "task_execution",
                )
            )
        )
        assert task is not None and task.status == "failed"
        assert len(inconsistent) == 1
        assert len(failed) == 1
        assert len(outcomes) == 1
        assert session.scalar(
            select(Event.id).where(
                Event.task_id == created.task_id,
                Event.type.in_(
                    (
                        "update_thread_proposal_accepted",
                        "update_thread_proposal_rejected",
                        "update_thread_committed",
                        "update_thread_rejected",
                        "hypothesis_created",
                        "evidence_link_added",
                        "confidence_changed",
                        "hypothesis_rejected",
                        "hypothesis_superseded",
                    )
                ),
            )
        ) is None
        assert session.scalar(
            select(Hypothesis.id).where(
                Hypothesis.team_id == rw3_fixture.team_id
            )
        ) is None
        assert session.scalar(
            select(EvidenceLink.id).where(
                EvidenceLink.originating_task_id == created.task_id
            )
        ) is None
        assert session.scalar(
            select(ConfidenceChange.id).where(
                ConfidenceChange.created_by_task_id == created.task_id
            )
        ) is None

    repeated = runtime.recover_interrupted(
        now=started + timedelta(seconds=122)
    )
    assert repeated.failed == ()
    assert repeated.completed == ()
    assert repeated.retried == ()
    assert provider.calls == 1
    with session_factory() as session:
        assert len(
            list(
                session.scalars(
                    select(Outcome).where(
                        Outcome.recorded_by_task_id == created.task_id,
                        Outcome.outcome_type == "task_execution",
                    )
                )
            )
        ) == 1
        assert len(
            list(
                session.scalars(
                    select(Event).where(
                        Event.task_id == created.task_id,
                        Event.type == "task_failed",
                    )
                )
            )
        ) == 1
@pytest.mark.parametrize(
    ("event_type", "mutation"),
    [
        (RECEIPT_EVENT_TYPE, "duplicate"),
        (RECEIPT_EVENT_TYPE, "future_attempt"),
        (PROPOSALS_EVENT_TYPE, "duplicate"),
        (PROPOSALS_EVENT_TYPE, "future_attempt"),
    ],
)
def test_empty_result_recovery_rejects_duplicate_or_future_attempt_evidence(
    monkeypatch: pytest.MonkeyPatch,
    session_factory: sessionmaker[Session],
    snapshot_store: SnapshotStore,
    rw3_fixture: Fixture,
    event_type: str,
    mutation: str,
) -> None:
    _, created = _create_task(session_factory, rw3_fixture)
    provider = _FakeUpdateThreadProvider('{"proposals":[]}')
    worker = UpdateThreadWorker(session_factory, snapshot_store, provider)
    monkeypatch.setattr(worker._runtime, "finalize", lambda observation: None)
    worker.run(created.task_id)

    with session_factory.begin() as session:
        event = session.scalar(
            select(Event).where(
                Event.task_id == created.task_id,
                Event.type == event_type,
            )
        )
        started = session.scalar(
            select(Event.created_at).where(
                Event.task_id == created.task_id,
                Event.type == "task_started",
            )
        )
        assert event is not None and started is not None
        payload = dict(event.payload)
        if mutation == "future_attempt":
            payload["attempt"] = 2
        session.add(
            Event(
                id=uuid4(),
                task_id=created.task_id,
                type=event_type,
                payload=payload,
                created_at=datetime.now(timezone.utc),
            )
        )

    runtime = TaskRuntime(session_factory, snapshot_store)
    recovered = runtime.recover_interrupted(
        now=started + timedelta(seconds=61)
    )
    assert recovered.failed == (created.task_id,)
    assert recovered.completed == ()
    assert recovered.inconsistent == ()
    assert provider.calls == 1

    with session_factory() as session:
        task = session.get(Task, created.task_id)
        assert task is not None and task.status == "failed"
        assert len(
            list(
                session.scalars(
                    select(Event).where(
                        Event.task_id == created.task_id,
                        Event.type == "update_thread_recovery_inconsistent",
                    )
                )
            )
        ) == 1
        assert len(
            list(
                session.scalars(
                    select(Event).where(
                        Event.task_id == created.task_id,
                        Event.type == "task_failed",
                    )
                )
            )
        ) == 1
        assert len(
            list(
                session.scalars(
                    select(Outcome).where(
                        Outcome.recorded_by_task_id == created.task_id,
                        Outcome.outcome_type == "task_execution",
                    )
                )
            )
        ) == 1
        assert session.scalar(
            select(Event.id).where(
                Event.task_id == created.task_id,
                Event.type.in_(
                    (
                        "update_thread_proposal_accepted",
                        "update_thread_proposal_rejected",
                        "update_thread_committed",
                        "update_thread_rejected",
                        "hypothesis_created",
                        "evidence_link_added",
                        "confidence_changed",
                        "hypothesis_rejected",
                        "hypothesis_superseded",
                    )
                ),
            )
        ) is None
        assert session.scalar(
            select(Hypothesis.id).where(
                Hypothesis.team_id == rw3_fixture.team_id
            )
        ) is None
        assert session.scalar(
            select(EvidenceLink.id).where(
                EvidenceLink.originating_task_id == created.task_id
            )
        ) is None
        assert session.scalar(
            select(ConfidenceChange.id).where(
                ConfidenceChange.created_by_task_id == created.task_id
            )
        ) is None

    repeated = runtime.recover_interrupted(
        now=started + timedelta(seconds=122)
    )
    assert repeated.failed == ()
    assert repeated.completed == ()
    assert repeated.retried == ()
    assert provider.calls == 1


def _seed_interrupted_rejected_marker(
    monkeypatch: pytest.MonkeyPatch,
    session_factory: sessionmaker[Session],
    snapshot_store: SnapshotStore,
    rw3_fixture: Fixture,
    marker_type: str = "update_thread_rejected",
) -> tuple[UUID, _FakeUpdateThreadProvider, datetime, UUID]:
    _, created = _create_task(session_factory, rw3_fixture)
    hypothesis_id = uuid4()
    confidence = "low" if marker_type == "update_thread_committed" else "moderate"
    provider = _FakeUpdateThreadProvider(
        json.dumps(
            {
                "proposals": [
                    {
                        "kind": "hypothesis_create",
                        "key": "all-invalid",
                        "hypothesis_id": str(hypothesis_id),
                        "statement": "A domain-invalid proposal.",
                        "confidence": confidence,
                    }
                ]
            },
            separators=(",", ":"),
        )
    )
    worker = UpdateThreadWorker(session_factory, snapshot_store, provider)
    monkeypatch.setattr(worker._runtime, "finalize", lambda observation: None)
    worker.run(created.task_id)
    with session_factory() as session:
        marker = session.scalar(
            select(Event).where(
                Event.task_id == created.task_id,
                Event.type == marker_type,
            )
        )
        started = session.scalar(
            select(Event.created_at).where(
                Event.task_id == created.task_id,
                Event.type == "task_started",
            )
        )
        assert marker is not None
        assert marker.type == marker_type
        assert marker.payload["accepted_proposal_keys"] == (
            ["all-invalid"] if marker_type == "update_thread_committed" else []
        )
        assert marker.payload["rejected_proposal_keys"] == (
            [] if marker_type == "update_thread_committed" else ["all-invalid"]
        )
        assert started is not None
    return created.task_id, provider, started, hypothesis_id


@pytest.mark.parametrize(
    ("field", "replacement"),
    [
        ("context_event_id", str(UUID(int=9101))),
        ("context_snapshot_ref", "sha256:" + "f" * 64),
        ("context_content_hash", "sha256:" + "a" * 64),
    ],
)
def test_rejected_marker_context_substitution_fails_closed_during_recovery(
    monkeypatch: pytest.MonkeyPatch,
    session_factory: sessionmaker[Session],
    snapshot_store: SnapshotStore,
    rw3_fixture: Fixture,
    field: str,
    replacement: str,
) -> None:
    task_id, provider, started, _ = _seed_interrupted_rejected_marker(
        monkeypatch, session_factory, snapshot_store, rw3_fixture
    )
    with session_factory.begin() as session:
        marker = session.scalar(
            select(Event).where(
                Event.task_id == task_id,
                Event.type == "update_thread_rejected",
            )
        )
        assert marker is not None
        marker.payload = {**marker.payload, field: replacement}

    runtime = TaskRuntime(session_factory, snapshot_store)
    recovered = runtime.recover_interrupted(now=started + timedelta(seconds=61))
    assert recovered.failed == (task_id,)
    assert provider.calls == 1
    with session_factory() as session:
        task = session.get(Task, task_id)
        assert task is not None and task.status == "failed"
        assert session.scalar(
            select(Event.id).where(
                Event.task_id == task_id,
                Event.type == "update_thread_recovery_inconsistent",
            )
        ) is not None
        assert len(list(session.scalars(
            select(Outcome).where(
                Outcome.recorded_by_task_id == task_id,
                Outcome.outcome_type == "task_execution",
            )
        ))) == 1


@pytest.mark.parametrize("mutation", ["duplicate", "future_attempt"])
@pytest.mark.parametrize(
    "marker_type", ["update_thread_committed", "update_thread_rejected"]
)
def test_recovery_refuses_terminalization_for_duplicate_or_future_terminal_marker(
    monkeypatch: pytest.MonkeyPatch,
    session_factory: sessionmaker[Session],
    snapshot_store: SnapshotStore,
    rw3_fixture: Fixture,
    marker_type: str,
    mutation: str,
) -> None:
    task_id, provider, started, hypothesis_id = _seed_interrupted_rejected_marker(
        monkeypatch, session_factory, snapshot_store, rw3_fixture, marker_type
    )
    with session_factory.begin() as session:
        marker = session.scalar(
            select(Event).where(
                Event.task_id == task_id,
                Event.type == marker_type,
            )
        )
        assert marker is not None
        payload = dict(marker.payload)
        if mutation == "future_attempt":
            payload["attempt"] = 2
            marker.payload = payload
        else:
            session.add(
                Event(
                    id=uuid4(),
                    task_id=task_id,
                    type=marker_type,
                    payload=payload,
                    created_at=datetime.now(timezone.utc),
                )
            )

    runtime = TaskRuntime(session_factory, snapshot_store)
    expected_reason = (
        "update_thread_commit_marker_count_invalid"
        if mutation == "duplicate"
        else "update_thread_inconsistent_prior_marker_invalid"
    )
    # The integrity validator records the inconsistency, but deliberately
    # refuses terminalization when marker cardinality/attempt identity cannot
    # prove which business-commit boundary is authoritative.
    with pytest.raises(TaskNotFinalizable, match=expected_reason):
        runtime.recover_interrupted(now=started + timedelta(seconds=61))
    assert provider.calls == 1
    with session_factory() as session:
        task = session.get(Task, task_id)
        assert task is not None and task.status == "running"
        assert len(list(session.scalars(
            select(Event.id).where(
                Event.task_id == task_id,
                Event.type == "update_thread_recovery_inconsistent",
            )
        ))) == 1
        assert session.scalar(
            select(Event.id).where(
                Event.task_id == task_id,
                Event.type == "task_failed",
            )
        ) is None
        assert len(list(session.scalars(
            select(Outcome).where(
                Outcome.recorded_by_task_id == task_id,
                Outcome.outcome_type == "task_execution",
            )
        ))) == 0
        assert len(list(session.scalars(
            select(Hypothesis).where(Hypothesis.id == hypothesis_id)
        ))) == (1 if marker_type == "update_thread_committed" else 0)
        assert len(list(session.scalars(
            select(Event.id).where(
                Event.task_id == task_id,
                Event.type == "hypothesis_created",
            )
        ))) == (1 if marker_type == "update_thread_committed" else 0)

    # Repeated recovery remains fail-closed and does not add another marker,
    # Outcome, business write, or provider invocation.
    with pytest.raises(TaskNotFinalizable, match=expected_reason):
        runtime.recover_interrupted(now=started + timedelta(seconds=122))
    assert provider.calls == 1
    with session_factory() as session:
        assert len(list(session.scalars(
            select(Event.id).where(
                Event.task_id == task_id,
                Event.type == "update_thread_recovery_inconsistent",
            )
        ))) == 1
        assert len(list(session.scalars(
            select(Outcome).where(
                Outcome.recorded_by_task_id == task_id,
                Outcome.outcome_type == "task_execution",
            )
        ))) == 0


def test_model_same_batch_create_and_supersede_includes_successor_id(
    session_factory: sessionmaker[Session],
    snapshot_store: SnapshotStore,
    rw3_fixture: Fixture,
) -> None:
    from core.world_memory import (
        load_model_update_thread_envelope,
        validate_model_update_thread_marker,
    )

    _, created = _create_task(session_factory, rw3_fixture)
    old_hypothesis_id = uuid4()
    new_hypothesis_id = uuid4()
    now = datetime.now(timezone.utc)
    with session_factory.begin() as session:
        task = session.get(Task, created.task_id)
        assert task is not None
        req_ev = session.scalar(
            select(Event).where(
                Event.task_id == created.task_id,
                Event.type == "update_thread_requested",
            )
        )
        assert req_ev is not None
        thread_id = UUID(req_ev.payload["thread_id"])
        session.add(
            Hypothesis(
                id=old_hypothesis_id,
                team_id=task.team_id,
                thread_id=thread_id,
                statement="Original hypothesis to supersede in same batch.",
                status="active",
                confidence="low",
                created_at=now,
                last_touched_at=now,
            )
        )

    provider = _FakeUpdateThreadProvider(
        json.dumps(
            {
                "proposals": [
                    {
                        "kind": "hypothesis_create",
                        "key": "create-successor",
                        "hypothesis_id": str(new_hypothesis_id),
                        "statement": "Successor created in same batch.",
                        "confidence": "low",
                    },
                    {
                        "kind": "hypothesis_transition",
                        "key": "supersede-old",
                        "hypothesis_id": str(old_hypothesis_id),
                        "action": "supersede",
                        "reason": "Replaced by same-batch successor.",
                        "successor_hypothesis_id": str(new_hypothesis_id),
                    },
                ]
            },
            separators=(",", ":"),
        )
    )
    UpdateThreadWorker(session_factory, snapshot_store, provider).run(
        created.task_id
    )
    with session_factory() as session:
        task = session.get(Task, created.task_id)
        assert task is not None and task.status == "done"
        superseded_event = session.scalar(
            select(Event).where(
                Event.task_id == created.task_id,
                Event.type == "hypothesis_superseded",
            )
        )
        marker = session.scalar(
            select(Event).where(
                Event.task_id == created.task_id,
                Event.type == "update_thread_committed",
            )
        )
        assert superseded_event is not None
        assert (
            superseded_event.payload.get("successor_hypothesis_id")
            == str(new_hypothesis_id)
        )
        assert marker is not None
        envelope = load_model_update_thread_envelope(
            session, task, task.attempt_count, snapshot_store
        )
        verified = validate_model_update_thread_marker(
            session, task, envelope, marker, snapshot_store
        )
        assert verified.status == "committed"


def test_model_marker_validation_survives_later_hypothesis_confidence_change(
    session_factory: sessionmaker[Session],
    snapshot_store: SnapshotStore,
    rw3_fixture: Fixture,
) -> None:
    from core.world_memory import (
        load_model_update_thread_envelope,
        validate_model_update_thread_marker,
    )

    _, created = _create_task(session_factory, rw3_fixture)
    hypothesis_id = uuid4()
    provider = _FakeUpdateThreadProvider(
        json.dumps(
            {
                "proposals": [
                    {
                        "kind": "hypothesis_create",
                        "key": "create-initial",
                        "hypothesis_id": str(hypothesis_id),
                        "statement": "Created low then later changed to moderate.",
                        "confidence": "low",
                    }
                ]
            },
            separators=(",", ":"),
        )
    )
    UpdateThreadWorker(session_factory, snapshot_store, provider).run(
        created.task_id
    )

    with session_factory.begin() as session:
        hypothesis = session.get(Hypothesis, hypothesis_id)
        assert hypothesis is not None and hypothesis.confidence == "low"
        hypothesis.confidence = "moderate"

    with session_factory() as session:
        task = session.get(Task, created.task_id)
        marker = session.scalar(
            select(Event).where(
                Event.task_id == created.task_id,
                Event.type == "update_thread_committed",
            )
        )
        assert task is not None and task.status == "done" and marker is not None
        envelope = load_model_update_thread_envelope(
            session, task, task.attempt_count, snapshot_store
        )
        verified = validate_model_update_thread_marker(
            session, task, envelope, marker, snapshot_store
        )
        assert verified.status == "committed"


def test_p2_12_context_assembler_holds_zero_db_locks_during_snapshot_put(
    session_factory: sessionmaker[Session],
    snapshot_store: SnapshotStore,
    rw3_fixture: Fixture,
) -> None:
    from queue import Queue
    from threading import Event as ThreadEvent
    from threading import Thread as PyThread

    from sqlalchemy import text

    from core.database_locking import CanonicalLockCoordinator

    _, created = _create_task(session_factory, rw3_fixture)
    _admit_fixture_task(session_factory, created.task_id)
    _seed_hypothesis_and_link(
        session_factory, rw3_fixture, created_at=datetime.now(timezone.utc)
    )

    entered_put = ThreadEvent()
    release_put = ThreadEvent()

    class BlockingPutSnapshotStore(SnapshotStore):
        def put(self, content: bytes) -> tuple[str, str]:
            entered_put.set()
            assert release_put.wait(timeout=8)
            return super().put(content)

    blocking_store = BlockingPutSnapshotStore(snapshot_store._root)
    assembler = UpdateThreadContextAssembler(session_factory, blocking_store)
    result_q: Queue[object] = Queue()

    def run_assemble() -> None:
        try:
            result_q.put(assembler.assemble(created.task_id, 1))
        except BaseException as error:
            result_q.put(error)

    worker = PyThread(target=run_assemble)
    worker.start()
    try:
        assert entered_put.wait(timeout=8), "SnapshotStore.put was not reached"
        with session_factory() as monitor:
            held_locks = monitor.execute(
                text(
                    "SELECT c.relname, l.mode "
                    "FROM pg_locks AS l "
                    "JOIN pg_class AS c ON c.oid = l.relation "
                    "JOIN pg_stat_activity AS a ON a.pid = l.pid "
                    "WHERE c.relname IN ("
                    "'tasks', 'teams', 'threads', 'hypotheses', 'evidence_links'"
                    ") "
                    "AND l.granted "
                    "AND l.mode IN ('RowExclusiveLock', 'ShareUpdateExclusiveLock', "
                    "'ShareLock', 'ShareRowExclusiveLock', 'ExclusiveLock', "
                    "'AccessExclusiveLock') "
                    "AND a.pid <> pg_backend_pid()"
                )
            ).all()
            assert held_locks == []

        # Concurrent writer can acquire Team & Thread locks while put() blocks.
        with session_factory.begin() as writer:
            coordinator = CanonicalLockCoordinator(writer)
            coordinator.lock_team(rw3_fixture.team_id)
            coordinator.lock_threads([rw3_fixture.thread_id])

        release_put.set()
        worker.join(timeout=8)
        assert not worker.is_alive()
        outcome = result_q.get(timeout=2)
        assert not isinstance(outcome, BaseException), outcome
        assert outcome.snapshot_ref.startswith("snap://sha256/")
    finally:
        release_put.set()
        if worker.is_alive():
            worker.join(timeout=5)


def test_p2_02_03_04_05_context_assembler_retries_on_concurrent_commit_during_put(
    session_factory: sessionmaker[Session],
    snapshot_store: SnapshotStore,
    rw3_fixture: Fixture,
) -> None:
    from queue import Queue
    from threading import Event as ThreadEvent
    from threading import Thread as PyThread

    from core.models import Signal
    from core.operator_application import (
        OperatorApplicationAdapter,
        OperatorGrant,
        TrustedOperatorPrincipal,
    )
    from core.world_memory import (
        EvidenceLinkProposal,
        HypothesisCreateProposal,
        HypothesisTransitionProposal,
        OperatorUpdateRequest,
    )

    _, created = _create_task(session_factory, rw3_fixture)
    _admit_fixture_task(session_factory, created.task_id)
    now = datetime.now(timezone.utc)
    old_hypothesis_id, _ = _seed_hypothesis_and_link(
        session_factory, rw3_fixture, created_at=now
    )
    with session_factory() as session:
        team = session.get(Team, rw3_fixture.team_id)
        assert team is not None
        signal = session.scalar(
            select(Signal).where(
                Signal.snapshot_ref == rw3_fixture.snapshot_ref,
                Signal.domain == team.domain,
            )
        )
        assert signal is not None
        signal_id = signal.id

    entered_first_put = ThreadEvent()
    release_first_put = ThreadEvent()
    put_calls = 0

    class InterceptFirstPutStore(SnapshotStore):
        def put(self, content: bytes) -> tuple[str, str]:
            nonlocal put_calls
            put_calls += 1
            if put_calls == 1:
                entered_first_put.set()
                assert release_first_put.wait(timeout=8)
            return super().put(content)

    store = InterceptFirstPutStore(snapshot_store._root)
    assembler = UpdateThreadContextAssembler(session_factory, store)
    result_q: Queue[object] = Queue()

    def run_assemble() -> None:
        try:
            result_q.put(assembler.assemble(created.task_id, 1))
        except BaseException as error:
            result_q.put(error)

    worker = PyThread(target=run_assemble)
    worker.start()
    try:
        assert entered_first_put.wait(timeout=8)

        new_hypothesis_id = uuid4()
        principal = TrustedOperatorPrincipal(
            issuer="https://host.example/identity",
            subject="operator-rw5-p2-02",
            grants=frozenset(
                {OperatorGrant(rw3_fixture.team_id, "operator_update")}
            ),
        )
        update_result = OperatorApplicationAdapter(
            session_factory, snapshot_store
        ).operator_update(
            principal,
            OperatorUpdateRequest(
                thread_id=rw3_fixture.thread_id,
                idempotency_key=uuid4(),
                proposals=[
                    HypothesisCreateProposal(
                        kind="hypothesis_create",
                        key="concurrent-create",
                        hypothesis_id=new_hypothesis_id,
                        statement="Committed while Context SnapshotStore.put blocked.",
                        confidence="low",
                    ),
                    EvidenceLinkProposal(
                        kind="evidence_link_add",
                        key="concurrent-ev",
                        hypothesis_id=new_hypothesis_id,
                        source_kind="signal",
                        signal_id=signal_id,
                        stance="supports",
                    ),
                    HypothesisTransitionProposal(
                        kind="hypothesis_transition",
                        key="concurrent-reject-old",
                        hypothesis_id=old_hypothesis_id,
                        action="reject",
                        reason="Retired concurrently before TX 2 re-verification.",
                    ),
                ],
            ),
        )
        assert update_result.task_status == "done"
        assert update_result.committed_count == 3
        assert update_result.rejected_count == 0

        release_first_put.set()
        worker.join(timeout=8)
        assert not worker.is_alive()
        assembled = result_q.get(timeout=2)
        assert not isinstance(assembled, BaseException), assembled
        assert put_calls == 2
        assert [item["id"] for item in assembled.document["hypotheses"]] == [
            str(new_hypothesis_id)
        ]
        assert len(assembled.document["evidence_links"]) == 1
        assert (
            assembled.document["evidence_links"][0]["hypothesis_id"]
            == str(new_hypothesis_id)
        )
    finally:
        release_first_put.set()
        if worker.is_alive():
            worker.join(timeout=5)


def test_p2_13_14_snapshot_or_event_failure_leaves_no_context_event(
    monkeypatch: pytest.MonkeyPatch,
    session_factory: sessionmaker[Session],
    snapshot_store: SnapshotStore,
    rw3_fixture: Fixture,
) -> None:
    from sqlalchemy import event as sqlalchemy_event

    # P2-13: failed SnapshotStore.put() writes no Event.
    _, created_put_fail = _create_task(session_factory, rw3_fixture)
    _admit_fixture_task(session_factory, created_put_fail.task_id)

    class FailingPutStore(SnapshotStore):
        def put(self, content: bytes) -> tuple[str, str]:
            raise OSError("simulated_snapshot_fsync_failure")

    with pytest.raises(OSError, match="simulated_snapshot_fsync_failure"):
        UpdateThreadContextAssembler(
            session_factory, FailingPutStore(snapshot_store._root)
        ).assemble(created_put_fail.task_id, 1)

    with session_factory() as session:
        assert (
            session.scalar(
                select(Event.id).where(
                    Event.task_id == created_put_fail.task_id,
                    Event.type == CONTEXT_EVENT_TYPE,
                )
            )
            is None
        )

    # P2-14: failed Event persistence in TX 2 rolls back cleanly.
    _, created_event_fail = _create_task(session_factory, rw3_fixture)
    _admit_fixture_task(session_factory, created_event_fail.task_id)

    def fail_context_event_flush(session, flush_context, instances) -> None:
        for obj in session.new:
            if isinstance(obj, Event) and obj.type == CONTEXT_EVENT_TYPE:
                raise RuntimeError("simulated_event_commit_failure")

    sqlalchemy_event.listen(Session, "before_flush", fail_context_event_flush)
    try:
        with pytest.raises(RuntimeError, match="simulated_event_commit_failure"):
            UpdateThreadContextAssembler(
                session_factory, snapshot_store
            ).assemble(created_event_fail.task_id, 1)
    finally:
        sqlalchemy_event.remove(
            Session, "before_flush", fail_context_event_flush
        )

    with session_factory() as session:
        assert (
            session.scalar(
                select(Event.id).where(
                    Event.task_id == created_event_fail.task_id,
                    Event.type == CONTEXT_EVENT_TYPE,
                )
            )
            is None
        )


@pytest.mark.parametrize(
    ("initial_confidence", "stance", "to_confidence", "expected_reason"),
    [
        (
            "low",
            "challenges",
            "moderate",
            "challenges_evidence_cannot_raise_confidence",
        ),
        (
            "moderate",
            "supports",
            "low",
            "supports_evidence_cannot_lower_confidence",
        ),
    ],
)
def test_update_thread_rejects_confidence_change_with_wrong_evidence_polarity(
    session_factory: sessionmaker[Session],
    snapshot_store: SnapshotStore,
    rw3_fixture: Fixture,
    initial_confidence: str,
    stance: str,
    to_confidence: str,
    expected_reason: str,
) -> None:
    hypothesis_id, evidence_id = _seed_hypothesis_and_link(
        session_factory,
        rw3_fixture,
        confidence=initial_confidence,
        stance=stance,
    )
    with session_factory() as session:
        revision_before = session.scalar(
            select(Team.world_memory_revision).where(
                Team.id == rw3_fixture.team_id
            )
        )
    _, created = _create_task(session_factory, rw3_fixture)
    provider = _FakeUpdateThreadProvider(
        json.dumps(
            {
                "proposals": [
                    {
                        "kind": "confidence_change",
                        "key": "wrong-confidence-polarity",
                        "hypothesis_id": str(hypothesis_id),
                        "evidence_link_id": str(evidence_id),
                        "to_confidence": to_confidence,
                    }
                ]
            },
            separators=(",", ":"),
        )
    )

    UpdateThreadWorker(session_factory, snapshot_store, provider).run(
        created.task_id
    )

    assert provider.calls == 1
    with session_factory() as session:
        task = session.get(Task, created.task_id)
        hypothesis = session.get(Hypothesis, hypothesis_id)
        rejection = session.scalar(
            select(Event).where(
                Event.task_id == created.task_id,
                Event.type == "update_thread_proposal_rejected",
            )
        )
        failure = session.scalar(
            select(Event).where(
                Event.task_id == created.task_id,
                Event.type == "task_failed",
            )
        )
        assert task is not None and task.status == "failed"
        assert hypothesis is not None
        assert hypothesis.confidence == initial_confidence
        assert rejection is not None
        assert rejection.payload["reason"] == expected_reason
        assert failure is not None
        assert failure.payload["failure_reason"] == (
            "all_update_thread_proposals_rejected"
        )
        assert session.scalar(
            select(ConfidenceChange.id).where(
                ConfidenceChange.created_by_task_id == created.task_id
            )
        ) is None
        assert session.scalar(
            select(Team.world_memory_revision).where(
                Team.id == rw3_fixture.team_id
            )
        ) == revision_before


def test_model_marker_validator_rejects_tampered_confidence_polarity(
    session_factory: sessionmaker[Session],
    snapshot_store: SnapshotStore,
    rw3_fixture: Fixture,
) -> None:
    from core.world_memory import (
        WorldMemoryError,
        load_model_update_thread_envelope,
        validate_model_update_thread_marker,
    )

    hypothesis_id, evidence_id = _seed_hypothesis_and_link(
        session_factory, rw3_fixture, confidence="low", stance="supports"
    )
    _, created = _create_task(session_factory, rw3_fixture)
    provider = _FakeUpdateThreadProvider(
        json.dumps(
            {
                "proposals": [
                    {
                        "kind": "confidence_change",
                        "key": "valid-supporting-step",
                        "hypothesis_id": str(hypothesis_id),
                        "evidence_link_id": str(evidence_id),
                        "to_confidence": "moderate",
                    }
                ]
            },
            separators=(",", ":"),
        )
    )
    UpdateThreadWorker(session_factory, snapshot_store, provider).run(
        created.task_id
    )

    with session_factory.begin() as session:
        session.connection().exec_driver_sql("SET LOCAL ROLE watch_owner")
        session.connection().exec_driver_sql(
            "ALTER TABLE public.evidence_links DISABLE TRIGGER USER"
        )
        session.execute(
            update(EvidenceLink)
            .where(EvidenceLink.id == evidence_id)
            .values(stance="challenges")
        )
        session.connection().exec_driver_sql(
            "ALTER TABLE public.evidence_links ENABLE TRIGGER USER"
        )

    with session_factory() as session:
        task = session.get(Task, created.task_id)
        marker = session.scalar(
            select(Event).where(
                Event.task_id == created.task_id,
                Event.type == "update_thread_committed",
            )
        )
        assert task is not None and marker is not None
        envelope = load_model_update_thread_envelope(
            session, task, task.attempt_count, snapshot_store
        )
        with pytest.raises(
            WorldMemoryError,
            match="update_thread_confidence_cause_invalid",
        ):
            validate_model_update_thread_marker(
                session, task, envelope, marker, snapshot_store
            )



_LIVE_MODEL = "qwen4-35b-a3b"
_LIVE_REVISION = "avalai-qwen4-2026-12-22"
_LIVE_INPUT_RATE = Decimal("0.152")
_LIVE_OUTPUT_RATE = Decimal("0.287")
_LIVE_QUOTE_TEXT = (
    "Demand for this product increased steadily during the third quarter, "
    "despite a modest rise in wholesale prices."
)


def _authorized_live_rate_card() -> AuthorizedUpdateThreadRateCard:
    return AuthorizedUpdateThreadRateCard(
        provider="openai_compatible",
        model=_LIVE_MODEL,
        pricing_revision=_LIVE_REVISION,
        input_usd_per_million_tokens=_LIVE_INPUT_RATE,
        output_usd_per_million_tokens=_LIVE_OUTPUT_RATE,
        max_output_tokens=4_096,
        max_context_tokens=128_000,
    )


class _OpenAIUpdateThreadProvider(_FakeUpdateThreadProvider):
    provider_name = "openai_compatible"
    model = _LIVE_MODEL

    def maximum_request_cost(
        self, *, system_prompt: str, user_prompt: str
    ) -> GenerationCostQuote:
        input_tokens = (
            len(system_prompt.encode("utf-8"))
            + len(user_prompt.encode("utf-8"))
            + 128
        )
        return GenerationCostQuote(
            provider=self.provider_name,
            model=self.model,
            maximum_input_tokens=input_tokens,
            maximum_output_tokens=4_096,
            input_usd_per_million_tokens=_LIVE_INPUT_RATE,
            output_usd_per_million_tokens=_LIVE_OUTPUT_RATE,
            pricing_revision=_LIVE_REVISION,
        )


def _evidence_response(
    hypothesis_id: UUID,
    signal_id: UUID,
    quote_text: str | None,
) -> str:
    return json.dumps(
        {
            "proposals": [
                {
                    "kind": "evidence_link_add",
                    "key": "live-evidence-quote",
                    "hypothesis_id": str(hypothesis_id),
                    "source_kind": "signal",
                    "signal_id": str(signal_id),
                    "stance": "supports",
                    "quote_text": quote_text,
                }
            ]
        },
        ensure_ascii=False,
        separators=(",", ":"),
    )


def _prepare_live_task(
    session_factory: sessionmaker[Session], fixture: Fixture
) -> UUID:
    _, created = _create_task(session_factory, fixture)
    with session_factory.begin() as session:
        task = session.get(Task, created.task_id)
        assert task is not None
        task.budget = {
            "max_tool_calls": 0,
            "max_cost_usd": 0.05,
            "deadline_seconds": 120,
        }
    return created.task_id


def _seed_live_snapshot_and_hypothesis(
    session_factory: sessionmaker[Session],
    snapshot_store: SnapshotStore,
    fixture: Fixture,
    content: bytes,
) -> tuple[UUID, str, str]:
    snapshot_ref, snapshot_hash = snapshot_store.put(content)
    hypothesis_id = uuid4()
    now = datetime.now(timezone.utc)
    with session_factory.begin() as session:
        signal = session.get(Signal, fixture.signal_id)
        assert signal is not None
        signal.snapshot_ref = snapshot_ref
        signal.content_hash = snapshot_hash
        session.add(
            Hypothesis(
                id=hypothesis_id,
                team_id=fixture.team_id,
                thread_id=fixture.thread_id,
                statement="Demand is increasing.",
                status="active",
                confidence="low",
                created_at=now,
                last_touched_at=now,
            )
        )
    return hypothesis_id, snapshot_ref, snapshot_hash


def test_update_thread_task_accepts_bounded_live_budget_without_changing_default(
    session_factory: sessionmaker[Session],
    rw3_fixture: Fixture,
) -> None:
    assert TASK_BUDGET == {
        "max_tool_calls": 0,
        "max_cost_usd": 0.02,
        "deadline_seconds": 45,
    }
    _, created = _create_task(session_factory, rw3_fixture)
    with session_factory.begin() as session:
        task = session.get(Task, created.task_id)
        assert task is not None
        task.budget = {
            "max_tool_calls": 0,
            "max_cost_usd": 0.05,
            "deadline_seconds": 600,
        }
    with session_factory() as session:
        task = session.get(Task, created.task_id)
        assert task is not None
        validate_update_thread_task_request(session, task)
        assert task.budget["max_cost_usd"] == 0.05
        assert task.budget["deadline_seconds"] == 600


@pytest.mark.parametrize(
    "budget",
    [
        {"max_tool_calls": 1, "max_cost_usd": 0.05, "deadline_seconds": 120},
        {"max_tool_calls": 0, "max_cost_usd": 0, "deadline_seconds": 120},
        {"max_tool_calls": 0, "max_cost_usd": 1.01, "deadline_seconds": 120},
        {"max_tool_calls": 0, "max_cost_usd": 0.05, "deadline_seconds": 0},
        {"max_tool_calls": 0, "max_cost_usd": 0.05, "deadline_seconds": 601},
        {
            "max_tool_calls": 0,
            "max_cost_usd": 0.05,
            "deadline_seconds": 120,
            "extra": 1,
        },
    ],
)
def test_update_thread_task_rejects_budget_outside_bounded_rule(
    session_factory: sessionmaker[Session],
    rw3_fixture: Fixture,
    budget: dict[str, object],
) -> None:
    _, created = _create_task(session_factory, rw3_fixture)
    with session_factory.begin() as session:
        task = session.get(Task, created.task_id)
        assert task is not None
        task.budget = budget
    with session_factory() as session:
        task = session.get(Task, created.task_id)
        assert task is not None
        with pytest.raises(
            UpdateThreadTaskError, match="update_thread_task_shape_invalid"
        ):
            validate_update_thread_task_request(session, task)


def test_update_thread_worker_requires_a_matching_live_rate_card(
    session_factory: sessionmaker[Session],
    snapshot_store: SnapshotStore,
) -> None:
    provider = _OpenAIUpdateThreadProvider('{"proposals":[]}')
    with pytest.raises(
        UpdateThreadWorkerError,
        match="update_thread_live_provider_not_authorized",
    ):
        UpdateThreadWorker(session_factory, snapshot_store, provider)
    service = TaskGenerationCostService(
        session_factory,
        update_thread_rate_cards=(_authorized_live_rate_card(),),
    )
    worker = UpdateThreadWorker(
        session_factory, snapshot_store, provider, cost_service=service
    )
    assert worker._cost_service is service


def test_openai_update_thread_resolves_unique_utf8_quote_and_replays_receipt(
    session_factory: sessionmaker[Session],
    snapshot_store: SnapshotStore,
    rw3_fixture: Fixture,
) -> None:
    prefix = "Analyst note: café market update. "
    content = (prefix + _LIVE_QUOTE_TEXT + " Further notes follow.").encode("utf-8")
    task_id = _prepare_live_task(session_factory, rw3_fixture)
    hypothesis_id, snapshot_ref, snapshot_hash = _seed_live_snapshot_and_hypothesis(
        session_factory, snapshot_store, rw3_fixture, content
    )
    raw_completion = _evidence_response(
        hypothesis_id, rw3_fixture.signal_id, _LIVE_QUOTE_TEXT
    )
    provider = _OpenAIUpdateThreadProvider(raw_completion)
    cost_service = TaskGenerationCostService(
        session_factory,
        update_thread_rate_cards=(_authorized_live_rate_card(),),
    )

    result = UpdateThreadWorker(
        session_factory,
        snapshot_store,
        provider,
        cost_service=cost_service,
    ).run(task_id)

    expected_start = len(prefix)
    expected_end = expected_start + len(_LIVE_QUOTE_TEXT)
    assert result.task_id == task_id
    assert provider.calls == 1
    assert provider.timeout_seconds is not None
    assert 0 < provider.timeout_seconds <= 120
    with session_factory() as session:
        task = session.get(Task, task_id)
        receipt = session.scalar(
            select(Event).where(
                Event.task_id == task_id,
                Event.type == RECEIPT_EVENT_TYPE,
            )
        )
        proposals_event = session.scalar(
            select(Event).where(
                Event.task_id == task_id,
                Event.type == PROPOSALS_EVENT_TYPE,
            )
        )
        link = session.scalar(
            select(EvidenceLink).where(
                EvidenceLink.originating_task_id == task_id
            )
        )
        assert task is not None and task.status == "done"
        assert receipt is not None
        assert receipt.payload["raw_completion_text"] == raw_completion
        assert '"quote_start"' not in receipt.payload["raw_completion_text"]
        assert proposals_event is not None
        stored_proposal = proposals_event.payload["proposals"][0]
        assert stored_proposal["quote_start"] == expected_start
        assert stored_proposal["quote_end"] == expected_end
        assert link is not None
        assert link.quote_text == _LIVE_QUOTE_TEXT
        assert link.quote_start == expected_start
        assert link.quote_end == expected_end
        assert link.snapshot_ref == snapshot_ref
        assert link.snapshot_hash == snapshot_hash
        from core.world_memory import load_model_update_thread_envelope

        envelope = load_model_update_thread_envelope(session, task, 1, snapshot_store)
        evidence = envelope.proposals[0]
        assert evidence.quote_start == expected_start
        assert evidence.quote_end == expected_end




def test_openai_update_thread_accepts_verbatim_quote_over_300_characters(
    session_factory: sessionmaker[Session],
    snapshot_store: SnapshotStore,
    rw3_fixture: Fixture,
) -> None:
    quote_sentence = (
        "Independent observations across the measured redshift bins show a stable "
        "residual pattern, and the calibration remains consistent after known "
        "selection effects are accounted for. "
    )
    quote_text = quote_sentence * 3
    assert 300 < len(quote_text) <= 4_000
    prefix = "DESI reports Ω_m = 0.295 ± 0.015 — "
    snapshot_text = prefix + quote_text + " Additional source material follows."
    content = snapshot_text.encode("utf-8")
    task_id = _prepare_live_task(session_factory, rw3_fixture)
    hypothesis_id, snapshot_ref, snapshot_hash = _seed_live_snapshot_and_hypothesis(
        session_factory, snapshot_store, rw3_fixture, content
    )
    raw_completion = _evidence_response(
        hypothesis_id, rw3_fixture.signal_id, quote_text
    )
    provider = _OpenAIUpdateThreadProvider(raw_completion)
    cost_service = TaskGenerationCostService(
        session_factory,
        update_thread_rate_cards=(_authorized_live_rate_card(),),
    )

    result = UpdateThreadWorker(
        session_factory,
        snapshot_store,
        provider,
        cost_service=cost_service,
    ).run(task_id)

    expected_start = len(prefix)
    expected_end = expected_start + len(quote_text)
    assert result.task_id == task_id
    with session_factory() as session:
        task = session.get(Task, task_id)
        proposal_event = session.scalar(
            select(Event).where(
                Event.task_id == task_id,
                Event.type == PROPOSALS_EVENT_TYPE,
            )
        )
        link = session.scalar(
            select(EvidenceLink).where(
                EvidenceLink.originating_task_id == task_id
            )
        )
        assert task is not None and task.status == "done"
        assert proposal_event is not None
        stored_proposal = proposal_event.payload["proposals"][0]
        assert stored_proposal["quote_start"] == expected_start
        assert stored_proposal["quote_end"] == expected_end
        assert link is not None
        assert link.quote_text == quote_text
        assert link.quote_start == expected_start
        assert link.quote_end == expected_end
        assert snapshot_text[link.quote_start:link.quote_end] == quote_text
        assert link.quote_start != len(
            snapshot_text[:link.quote_start].encode("utf-8")
        )
        assert link.snapshot_ref == snapshot_ref
        assert link.snapshot_hash == snapshot_hash

        from core.world_memory import load_model_update_thread_envelope

        envelope = load_model_update_thread_envelope(session, task, 1, snapshot_store)
        evidence = envelope.proposals[0]
        assert evidence.quote_start == expected_start
        assert evidence.quote_end == expected_end


def test_openai_update_thread_accepts_unquoted_evidence_link(
    session_factory: sessionmaker[Session],
    snapshot_store: SnapshotStore,
    rw3_fixture: Fixture,
) -> None:
    snapshot_text = (
        "Source snapshot: a verified observation without a selected excerpt."
    )
    content = snapshot_text.encode("utf-8")
    task_id = _prepare_live_task(session_factory, rw3_fixture)
    hypothesis_id, snapshot_ref, snapshot_hash = _seed_live_snapshot_and_hypothesis(
        session_factory, snapshot_store, rw3_fixture, content
    )
    raw_completion = _evidence_response(
        hypothesis_id, rw3_fixture.signal_id, None
    )
    provider = _OpenAIUpdateThreadProvider(raw_completion)
    cost_service = TaskGenerationCostService(
        session_factory,
        update_thread_rate_cards=(_authorized_live_rate_card(),),
    )

    result = UpdateThreadWorker(
        session_factory,
        snapshot_store,
        provider,
        cost_service=cost_service,
    ).run(task_id)

    assert result.task_id == task_id
    with session_factory() as session:
        task = session.get(Task, task_id)
        proposal_event = session.scalar(
            select(Event).where(
                Event.task_id == task_id,
                Event.type == PROPOSALS_EVENT_TYPE,
            )
        )
        link = session.scalar(
            select(EvidenceLink).where(
                EvidenceLink.originating_task_id == task_id
            )
        )
        assert task is not None and task.status == "done"
        assert proposal_event is not None
        stored_proposal = proposal_event.payload["proposals"][0]
        assert stored_proposal.get("quote_text") is None
        assert stored_proposal.get("quote_start") is None
        assert stored_proposal.get("quote_end") is None
        assert link is not None
        assert link.quote_text is None
        assert link.quote_start is None
        assert link.quote_end is None
        assert link.snapshot_ref == snapshot_ref
        assert link.snapshot_hash == snapshot_hash


def test_openai_update_thread_non_ascii_quote_uses_character_offsets_across_turns(
    session_factory: sessionmaker[Session],
    snapshot_store: SnapshotStore,
    rw3_fixture: Fixture,
) -> None:
    snapshot_text = "DESI DR2 finds Ω_m = 0.295 ± 0.015 — tension with ΛCDM."
    quote_text = "tension with ΛCDM"
    content = snapshot_text.encode("utf-8")
    task_id = _prepare_live_task(session_factory, rw3_fixture)
    hypothesis_id, snapshot_ref, snapshot_hash = _seed_live_snapshot_and_hypothesis(
        session_factory, snapshot_store, rw3_fixture, content
    )
    raw_completion = _evidence_response(
        hypothesis_id, rw3_fixture.signal_id, quote_text
    )
    provider = _OpenAIUpdateThreadProvider(raw_completion)
    cost_service = TaskGenerationCostService(
        session_factory,
        update_thread_rate_cards=(_authorized_live_rate_card(),),
    )

    result = UpdateThreadWorker(
        session_factory,
        snapshot_store,
        provider,
        cost_service=cost_service,
    ).run(task_id)

    expected_start = snapshot_text.index(quote_text)
    expected_end = expected_start + len(quote_text)
    assert result.task_id == task_id
    with session_factory() as session:
        turn1_task = session.get(Task, task_id)
        link = session.scalar(
            select(EvidenceLink).where(
                EvidenceLink.originating_task_id == task_id
            )
        )
        assert turn1_task is not None and turn1_task.status == "done"
        assert link is not None
        assert link.quote_text == quote_text
        assert link.quote_start == expected_start
        assert link.quote_end == expected_end
        assert snapshot_text[link.quote_start:link.quote_end] == quote_text
        assert link.quote_start != len(
            snapshot_text[:link.quote_start].encode("utf-8")
        )
        assert link.snapshot_ref == snapshot_ref
        assert link.snapshot_hash == snapshot_hash

        from core.world_memory import load_model_update_thread_envelope

        envelope = load_model_update_thread_envelope(
            session, turn1_task, 1, snapshot_store
        )
        evidence = envelope.proposals[0]
        assert evidence.quote_start == expected_start
        assert evidence.quote_end == expected_end

    # Turn 2 targets the same Thread and must be able to consume Turn 1's link.
    _, turn2_created = _create_task(session_factory, rw3_fixture)
    _admit_fixture_task(session_factory, turn2_created.task_id)
    turn2_context = UpdateThreadContextAssembler(
        session_factory, snapshot_store
    ).assemble(turn2_created.task_id, 1)
    assert turn2_context.thread_id == rw3_fixture.thread_id


@pytest.mark.parametrize(
    ("snapshot_text", "expected_reason"),
    [
        (
            "A source snapshot that contains no matching excerpt at all.",
            "update_thread_quote_not_found",
        ),
        (
            _LIVE_QUOTE_TEXT + " repeated: " + _LIVE_QUOTE_TEXT,
            "update_thread_quote_ambiguous",
        ),
    ],
)
def test_openai_update_thread_rejects_missing_or_ambiguous_quote_without_writes(
    session_factory: sessionmaker[Session],
    snapshot_store: SnapshotStore,
    rw3_fixture: Fixture,
    snapshot_text: str,
    expected_reason: str,
) -> None:
    content = snapshot_text.encode("utf-8")
    task_id = _prepare_live_task(session_factory, rw3_fixture)
    hypothesis_id, _, _ = _seed_live_snapshot_and_hypothesis(
        session_factory, snapshot_store, rw3_fixture, content
    )
    raw_completion = _evidence_response(
        hypothesis_id, rw3_fixture.signal_id, _LIVE_QUOTE_TEXT
    )
    provider = _OpenAIUpdateThreadProvider(raw_completion)
    service = TaskGenerationCostService(
        session_factory,
        update_thread_rate_cards=(_authorized_live_rate_card(),),
    )

    with pytest.raises(
        UpdateThreadWorkerError,
        match="update_thread_model_output_invalid",
    ) as caught:
        UpdateThreadWorker(
            session_factory, snapshot_store, provider, cost_service=service
        ).run(task_id)
    assert expected_reason in str(caught.value.__cause__)

    with session_factory() as session:
        task = session.get(Task, task_id)
        receipt = session.scalar(
            select(Event).where(
                Event.task_id == task_id,
                Event.type == RECEIPT_EVENT_TYPE,
            )
        )
        proposal_event = session.scalar(
            select(Event).where(
                Event.task_id == task_id,
                Event.type == PROPOSALS_EVENT_TYPE,
            )
        )
        assert task is not None and task.status == "failed"
        assert receipt is not None
        assert receipt.payload["raw_completion_text"] == raw_completion
        assert proposal_event is None
        assert session.scalar(
            select(EvidenceLink.id).where(
                EvidenceLink.originating_task_id == task_id
            )
        ) is None



def _run_output_rejected_worker(
    session_factory: sessionmaker[Session],
    snapshot_store: SnapshotStore,
    task_id: UUID,
    raw_completion: str,
) -> UpdateThreadWorkerError:
    provider = _OpenAIUpdateThreadProvider(raw_completion)
    cost_service = TaskGenerationCostService(
        session_factory,
        update_thread_rate_cards=(_authorized_live_rate_card(),),
    )
    with pytest.raises(UpdateThreadWorkerError) as caught:
        UpdateThreadWorker(
            session_factory,
            snapshot_store,
            provider,
            cost_service=cost_service,
        ).run(task_id)
    return caught.value


def _single_output_rejected_event(
    session_factory: sessionmaker[Session], task_id: UUID
) -> Event:
    with session_factory() as session:
        events = list(
            session.scalars(
                select(Event).where(
                    Event.task_id == task_id,
                    Event.type == OUTPUT_REJECTED_EVENT_TYPE,
                )
            )
        )
        assert len(events) == 1
        return events[0]


def test_update_thread_output_rejection_records_top_level_duplicate_key(
    session_factory: sessionmaker[Session],
    snapshot_store: SnapshotStore,
    rw3_fixture: Fixture,
) -> None:
    task_id = _prepare_live_task(session_factory, rw3_fixture)
    error = _run_output_rejected_worker(
        session_factory,
        snapshot_store,
        task_id,
        '{"proposals":[],"proposals":[]}',
    )

    assert error.reason == "update_thread_model_output_invalid"
    assert error.diagnostic == {
        "category": "duplicate_json_object_key",
        "proposal_index": None,
        "proposal_key": None,
        "detail": "key=proposals",
    }
    event = _single_output_rejected_event(session_factory, task_id)
    assert event.payload["category"] == error.diagnostic["category"]
    assert event.payload["detail"] == error.diagnostic["detail"]
    assert event.payload["proposal_index"] is None
    assert event.payload["proposal_key"] is None


def test_update_thread_output_rejection_records_nested_duplicate_key_without_link_write(
    session_factory: sessionmaker[Session],
    snapshot_store: SnapshotStore,
    rw3_fixture: Fixture,
) -> None:
    task_id = _prepare_live_task(session_factory, rw3_fixture)
    raw_completion = (
        '{"proposals":[{"kind":"evidence_link_add","key":"duplicate-stance",'
        f'"hypothesis_id":"{uuid4()}","source_kind":"signal",'
        f'"signal_id":"{rw3_fixture.signal_id}","stance":"supports",'
        '"stance":"challenges","quote_text":null}]}'
    )
    error = _run_output_rejected_worker(
        session_factory, snapshot_store, task_id, raw_completion
    )

    assert error.reason == "update_thread_model_output_invalid"
    assert error.diagnostic == {
        "category": "duplicate_json_object_key",
        "proposal_index": None,
        "proposal_key": None,
        "detail": "key=stance",
    }
    event = _single_output_rejected_event(session_factory, task_id)
    assert event.payload["category"] == error.diagnostic["category"]
    assert event.payload["detail"] == error.diagnostic["detail"]
    assert session_factory is not None
    with session_factory() as session:
        assert session.scalar(
            select(EvidenceLink.id).where(
                EvidenceLink.originating_task_id == task_id
            )
        ) is None
        assert session.scalar(
            select(Event.id).where(
                Event.task_id == task_id,
                Event.type == PROPOSALS_EVENT_TYPE,
            )
        ) is None


def test_update_thread_output_rejection_records_missing_quote_diagnostic(
    session_factory: sessionmaker[Session],
    snapshot_store: SnapshotStore,
    rw3_fixture: Fixture,
) -> None:
    raw_quote = "RAW_QUOTE_MUST_NOT_ENTER_DIAGNOSTIC_EVENT_84721"
    task_id = _prepare_live_task(session_factory, rw3_fixture)
    hypothesis_id, _, _ = _seed_live_snapshot_and_hypothesis(
        session_factory,
        snapshot_store,
        rw3_fixture,
        b"This snapshot does not contain the requested exact quotation.",
    )
    raw_completion = json.dumps(
        {
            "proposals": [
                {
                    "kind": "hypothesis_create",
                    "key": "baseline",
                    "hypothesis_id": str(uuid4()),
                    "statement": "A bounded baseline hypothesis.",
                    "confidence": "low",
                },
                {
                    "kind": "evidence_link_add",
                    "key": "missing-span",
                    "hypothesis_id": str(hypothesis_id),
                    "source_kind": "signal",
                    "signal_id": str(rw3_fixture.signal_id),
                    "stance": "supports",
                    "quote_text": raw_quote,
                },
            ]
        },
        separators=(",", ":"),
    )

    error = _run_output_rejected_worker(
        session_factory, snapshot_store, task_id, raw_completion
    )

    assert error.reason == "update_thread_model_output_invalid"
    assert error.diagnostic == {
        "category": "update_thread_quote_not_found",
        "proposal_index": 1,
        "proposal_key": "missing-span",
        "detail": "match_count=0",
    }
    event = _single_output_rejected_event(session_factory, task_id)
    assert set(event.payload) == {
        "schema_version",
        "task_id",
        "team_id",
        "thread_id",
        "attempt",
        "receipt_event_id",
        "reason",
        "category",
        "proposal_index",
        "proposal_key",
        "detail",
    }
    assert event.payload["schema_version"] == 1
    assert event.payload["task_id"] == str(task_id)
    assert event.payload["team_id"] == str(rw3_fixture.team_id)
    assert event.payload["thread_id"] == str(rw3_fixture.thread_id)
    assert event.payload["attempt"] == 1
    assert event.payload["reason"] == "update_thread_model_output_invalid"
    assert event.payload["category"] == "update_thread_quote_not_found"
    assert event.payload["proposal_index"] == 1
    assert event.payload["proposal_key"] == "missing-span"
    assert event.payload["detail"] == "match_count=0"
    assert raw_quote not in repr(event.payload)
    with session_factory() as session:
        receipt = session.scalar(
            select(Event).where(
                Event.id == UUID(event.payload["receipt_event_id"]),
                Event.task_id == task_id,
                Event.type == RECEIPT_EVENT_TYPE,
            )
        )
        assert receipt is not None


def test_update_thread_output_rejection_records_ambiguous_quote_diagnostic(
    session_factory: sessionmaker[Session],
    snapshot_store: SnapshotStore,
    rw3_fixture: Fixture,
) -> None:
    raw_quote = "ambiguous exact evidence quotation"
    task_id = _prepare_live_task(session_factory, rw3_fixture)
    hypothesis_id, _, _ = _seed_live_snapshot_and_hypothesis(
        session_factory,
        snapshot_store,
        rw3_fixture,
        (raw_quote + " and again " + raw_quote).encode("utf-8"),
    )
    raw_completion = _evidence_response(
        hypothesis_id, rw3_fixture.signal_id, raw_quote
    )
    raw_document = json.loads(raw_completion)
    raw_document["proposals"][0]["key"] = "ambiguous-span"
    raw_completion = json.dumps(raw_document, separators=(",", ":"))

    error = _run_output_rejected_worker(
        session_factory, snapshot_store, task_id, raw_completion
    )

    assert error.reason == "update_thread_model_output_invalid"
    assert error.diagnostic == {
        "category": "update_thread_quote_ambiguous",
        "proposal_index": 0,
        "proposal_key": "ambiguous-span",
        "detail": "match_count>=2",
    }
    event = _single_output_rejected_event(session_factory, task_id)
    assert event.payload["category"] == "update_thread_quote_ambiguous"
    assert event.payload["proposal_index"] == 0
    assert event.payload["proposal_key"] == "ambiguous-span"
    assert event.payload["detail"] == "match_count>=2"
    assert raw_quote not in repr(event.payload)


def test_update_thread_output_rejection_rejects_nine_proposals_before_snapshot_read(
    session_factory: sessionmaker[Session],
    snapshot_store: SnapshotStore,
    rw3_fixture: Fixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    task_id = _prepare_live_task(session_factory, rw3_fixture)
    hypothesis_id, _, _ = _seed_live_snapshot_and_hypothesis(
        session_factory,
        snapshot_store,
        rw3_fixture,
        (_QUOTE + " appears here once.").encode("utf-8"),
    )
    read_count = 0
    original_read = snapshot_store.read

    def counted_read(snapshot_ref: str) -> bytes:
        nonlocal read_count
        read_count += 1
        return original_read(snapshot_ref)

    monkeypatch.setattr(snapshot_store, "read", counted_read)
    raw_completion = json.dumps(
        {
            "proposals": [
                {
                    "kind": "evidence_link_add",
                    "key": f"too-many-{index}",
                    "hypothesis_id": str(hypothesis_id),
                    "source_kind": "signal",
                    "signal_id": str(rw3_fixture.signal_id),
                    "stance": "supports",
                    "quote_text": _QUOTE,
                }
                for index in range(9)
            ]
        },
        separators=(",", ":"),
    )
    with session_factory() as session:
        task = session.get(Task, task_id)
        assert task is not None
        with pytest.raises(worker_module._ModelOutputValidationError) as caught:
            worker_module._resolve_model_proposals(
                raw_completion, session, task, snapshot_store
            )

    assert caught.value.category == "update_thread_too_many_proposals"
    assert caught.value.detail == "count=9;max=8"
    assert read_count == 0


def test_update_thread_output_rejection_records_content_free_pydantic_diagnostic(
    session_factory: sessionmaker[Session],
    snapshot_store: SnapshotStore,
    rw3_fixture: Fixture,
) -> None:
    task_id = _prepare_live_task(session_factory, rw3_fixture)
    raw_completion = json.dumps(
        {
            "proposals": [
                {
                    "kind": "evidence_link_add",
                    "key": "bad-stance",
                    "hypothesis_id": str(uuid4()),
                    "source_kind": "signal",
                    "signal_id": str(rw3_fixture.signal_id),
                    "stance": "unknown",
                    "quote_text": None,
                }
            ]
        },
        separators=(",", ":"),
    )

    error = _run_output_rejected_worker(
        session_factory, snapshot_store, task_id, raw_completion
    )

    assert error.reason == "update_thread_model_output_invalid"
    assert error.diagnostic is not None
    assert error.diagnostic["category"] == "pydantic_validation_error"
    assert error.diagnostic["proposal_index"] == 0
    assert error.diagnostic["proposal_key"] == "bad-stance"
    assert isinstance(error.diagnostic["detail"], str)
    assert "proposals.0.evidence_link_add.stance" in error.diagnostic["detail"]
    assert "unknown" not in error.diagnostic["detail"]
    event = _single_output_rejected_event(session_factory, task_id)
    assert event.payload["category"] == "pydantic_validation_error"
    assert event.payload["proposal_index"] == 0
    assert event.payload["proposal_key"] == "bad-stance"
    assert "proposals.0.evidence_link_add.stance" in str(event.payload["detail"])
    assert "unknown" not in repr(event.payload)


def test_update_thread_output_rejection_records_malformed_json_diagnostic(
    session_factory: sessionmaker[Session],
    snapshot_store: SnapshotStore,
    rw3_fixture: Fixture,
) -> None:
    task_id = _prepare_live_task(session_factory, rw3_fixture)
    raw_completion = '{"proposals": []} trailing prose'

    error = _run_output_rejected_worker(
        session_factory, snapshot_store, task_id, raw_completion
    )

    assert error.reason == "update_thread_model_output_invalid"
    assert error.diagnostic is not None
    assert error.diagnostic["category"] == "json_decode_error"
    assert error.diagnostic["proposal_index"] is None
    assert error.diagnostic["proposal_key"] is None
    assert isinstance(error.diagnostic["detail"], str)
    assert error.diagnostic["detail"].startswith("line=1;col=")
    event = _single_output_rejected_event(session_factory, task_id)
    assert event.payload["category"] == "json_decode_error"
    assert event.payload["proposal_index"] is None
    assert event.payload["proposal_key"] is None
    assert isinstance(event.payload["detail"], str)
    assert event.payload["detail"].startswith("line=1;col=")


def test_quote_resolver_does_not_overwrite_explicit_offsets(
    session_factory: sessionmaker[Session],
    snapshot_store: SnapshotStore,
    rw3_fixture: Fixture,
) -> None:
    task_id = _prepare_live_task(session_factory, rw3_fixture)
    proposal = {
        "kind": "evidence_link_add",
        "key": "explicit-offsets",
        "hypothesis_id": str(uuid4()),
        "source_kind": "signal",
        "signal_id": str(rw3_fixture.signal_id),
        "stance": "supports",
        "quote_text": _LIVE_QUOTE_TEXT,
        "quote_start": 13,
        "quote_end": 13 + len(_LIVE_QUOTE_TEXT),
    }
    with session_factory() as session:
        task = session.get(Task, task_id)
        assert task is not None
        resolved = worker_module._resolve_model_proposals(
            json.dumps({"proposals": [proposal]}),
            session,
            task,
            snapshot_store,
        )
    assert resolved.proposals[0].quote_start == 13
    assert resolved.proposals[0].quote_end == 13 + len(_LIVE_QUOTE_TEXT)


def test_quote_span_search_handles_unicode_character_offsets_and_overlaps() -> None:
    assert worker_module._find_unique_text_span(
        "café " + _LIVE_QUOTE_TEXT, _LIVE_QUOTE_TEXT
    ) == (
        len("café "),
        len("café ") + len(_LIVE_QUOTE_TEXT),
    )
    with pytest.raises(ValueError, match="update_thread_quote_not_found"):
        worker_module._find_unique_text_span("abcdef", "missing")
    with pytest.raises(ValueError, match="update_thread_quote_ambiguous"):
        worker_module._find_unique_text_span("abababa", "ababa")


def test_quote_resolver_rejects_foreign_signal_before_snapshot_read(
    session_factory: sessionmaker[Session],
    snapshot_store: SnapshotStore,
    rw3_fixture: Fixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    foreign_signal_id = uuid4()
    with session_factory.begin() as session:
        session.add(
            Signal(
                id=foreign_signal_id,
                domain="foreign-domain",
                source_type="fixture",
                origin_url=f"https://foreign.example/{foreign_signal_id}",
                fetched_at=datetime.now(timezone.utc),
                content_hash=rw3_fixture.snapshot_hash,
                snapshot_ref=rw3_fixture.snapshot_ref,
            )
        )
    reads: list[str] = []
    original_read = snapshot_store.read

    def counted_read(reference: str) -> bytes:
        reads.append(reference)
        return original_read(reference)

    monkeypatch.setattr(snapshot_store, "read", counted_read)
    proposal = {
        "kind": "evidence_link_add",
        "key": "foreign-signal",
        "hypothesis_id": str(uuid4()),
        "source_kind": "signal",
        "signal_id": str(foreign_signal_id),
        "stance": "supports",
        "quote_text": _LIVE_QUOTE_TEXT,
    }
    try:
        with session_factory() as session:
            task = SimpleNamespace(team_id=rw3_fixture.team_id)
            with pytest.raises(
                ValueError, match="update_thread_evidence_source_invalid"
            ):
                worker_module._resolve_model_proposals(
                    json.dumps({"proposals": [proposal]}),
                    session,
                    task,  # type: ignore[arg-type]
                    snapshot_store,
                )
        assert reads == []
    finally:
        with session_factory.begin() as session:
            session.execute(delete(Signal).where(Signal.id == foreign_signal_id))


def test_quote_resolver_rejects_missing_team_and_invalid_source_uuid_before_read(
    session_factory: sessionmaker[Session],
    snapshot_store: SnapshotStore,
    rw3_fixture: Fixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    reads: list[str] = []
    original_read = snapshot_store.read

    def counted_read(reference: str) -> bytes:
        reads.append(reference)
        return original_read(reference)

    monkeypatch.setattr(snapshot_store, "read", counted_read)
    proposal = {
        "kind": "evidence_link_add",
        "key": "invalid-source",
        "hypothesis_id": str(uuid4()),
        "source_kind": "signal",
        "signal_id": "not-a-uuid",
        "stance": "supports",
        "quote_text": _LIVE_QUOTE_TEXT,
    }
    with session_factory() as session:
        task = SimpleNamespace(team_id=uuid4())
        with pytest.raises(ValueError, match="update_thread_team_missing"):
            worker_module._resolve_model_proposals(
                json.dumps({"proposals": [proposal]}),
                session,
                task,  # type: ignore[arg-type]
                snapshot_store,
            )
        task = SimpleNamespace(team_id=rw3_fixture.team_id)
        with pytest.raises(ValueError, match="update_thread_evidence_source_invalid"):
            worker_module._resolve_model_proposals(
                json.dumps({"proposals": [proposal]}),
                session,
                task,  # type: ignore[arg-type]
                snapshot_store,
            )
    assert reads == []



def test_quote_resolver_rejects_invalid_hypothesis_uuid_before_snapshot_read(
    session_factory: sessionmaker[Session],
    snapshot_store: SnapshotStore,
    rw3_fixture: Fixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    reads: list[str] = []
    original_read = snapshot_store.read

    def counted_read(reference: str) -> bytes:
        reads.append(reference)
        return original_read(reference)

    monkeypatch.setattr(snapshot_store, "read", counted_read)
    proposal = {
        "kind": "evidence_link_add",
        "key": "invalid-hypothesis-id",
        "hypothesis_id": "not-a-uuid",
        "source_kind": "signal",
        "signal_id": str(rw3_fixture.signal_id),
        "stance": "supports",
        "quote_text": _LIVE_QUOTE_TEXT,
    }
    with session_factory() as session:
        task = SimpleNamespace(team_id=rw3_fixture.team_id)
        with pytest.raises(
            ValueError, match="update_thread_evidence_hypothesis_invalid"
        ):
            worker_module._resolve_model_proposals(
                json.dumps({"proposals": [proposal]}),
                session,
                task,  # type: ignore[arg-type]
                snapshot_store,
            )
    assert reads == []


def test_quote_resolver_rejects_outcome_from_another_team_before_snapshot_read(
    session_factory: sessionmaker[Session],
    snapshot_store: SnapshotStore,
    rw3_fixture: Fixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    foreign_team_id = uuid4()
    outcome_id = uuid4()
    with session_factory.begin() as session:
        session.add(
            Team(
                id=foreign_team_id,
                domain="foreign-outcome-domain",
                status="active",
            )
        )
        session.add(
            Outcome(
                id=outcome_id,
                team_id=rw3_fixture.team_id,
                subject_kind="task",
                subject_id=rw3_fixture.source_task_id,
                outcome_type="task_execution",
                expected={},
                observation_snapshot_ref=rw3_fixture.snapshot_ref,
                observation_hash=rw3_fixture.snapshot_hash,
                observed_at=datetime.now(timezone.utc),
                recorded_by_task_id=rw3_fixture.source_task_id,
            )
        )
    reads: list[str] = []
    original_read = snapshot_store.read

    def counted_read(reference: str) -> bytes:
        reads.append(reference)
        return original_read(reference)

    monkeypatch.setattr(snapshot_store, "read", counted_read)
    proposal = {
        "kind": "evidence_link_add",
        "key": "foreign-outcome",
        "hypothesis_id": str(uuid4()),
        "source_kind": "outcome",
        "outcome_id": str(outcome_id),
        "stance": "supports",
        "quote_text": _LIVE_QUOTE_TEXT,
    }
    try:
        with session_factory() as session:
            task = SimpleNamespace(team_id=foreign_team_id)
            with pytest.raises(
                ValueError, match="update_thread_evidence_source_invalid"
            ):
                worker_module._resolve_model_proposals(
                    json.dumps({"proposals": [proposal]}),
                    session,
                    task,  # type: ignore[arg-type]
                    snapshot_store,
                )
        assert reads == []
    finally:
        with session_factory.begin() as session:
            session.execute(delete(Team).where(Team.id == foreign_team_id))


def test_p1b_v2_request_signal_budget_replay_and_live_worker_context(
    monkeypatch: pytest.MonkeyPatch,
    session_factory: sessionmaker[Session],
    snapshot_store: SnapshotStore,
    rw3_fixture: Fixture,
) -> None:
    quote = "The latest observation supports the revised supply estimate."
    signal_text = "Incoming signal: " + quote + " " + ("extended-source " * 1_100)
    assert len(signal_text) > 16_000
    signal_bytes = signal_text.encode("utf-8")
    signal_ref, signal_hash = snapshot_store.put(signal_bytes)
    signal_id, conflicting_signal_id, foreign_signal_id = (
        uuid4() for _ in range(3)
    )
    now = datetime.now(timezone.utc)
    new_signal_ids = [signal_id, conflicting_signal_id, foreign_signal_id]
    try:
        with session_factory.begin() as session:
            session.add_all(
                [
                    Signal(
                        id=signal_id,
                        domain="rw3_test",
                        source_type="fixture",
                        origin_url=f"https://example.test/p1b/{signal_id}",
                        fetched_at=now,
                        content_hash=signal_hash,
                        snapshot_ref=signal_ref,
                    ),
                    Signal(
                        id=conflicting_signal_id,
                        domain="rw3_test",
                        source_type="fixture",
                        origin_url=(
                            f"https://example.test/p1b/{conflicting_signal_id}"
                        ),
                        fetched_at=now + timedelta(seconds=1),
                        content_hash=signal_hash,
                        snapshot_ref=signal_ref,
                    ),
                    Signal(
                        id=foreign_signal_id,
                        domain="another_domain",
                        source_type="fixture",
                        origin_url=f"https://foreign.example/{foreign_signal_id}",
                        fetched_at=now,
                        content_hash=signal_hash,
                        snapshot_ref=signal_ref,
                    ),
                ]
            )

        budget = {
            "max_tool_calls": 0,
            "max_cost_usd": 0.05,
            "deadline_seconds": 120,
        }
        request = UpdateThreadTaskRequest(
            thread_id=rw3_fixture.thread_id,
            idempotency_key=uuid4(),
            signal_id=signal_id,
            budget=budget,
        )
        adapter = OperatorApplicationAdapter(session_factory)
        created = adapter.create_update_thread_task(
            _principal(rw3_fixture.team_id), request
        )
        replay = adapter.create_update_thread_task(
            _principal(rw3_fixture.team_id), request
        )
        assert created.replayed is False
        assert replay.task_id == created.task_id
        assert replay.replayed is True

        conflicting_signal_request = replace(
            request, signal_id=conflicting_signal_id
        )
        with pytest.raises(
            OperatorTaskRequestConflict,
            match="update_thread_idempotency_key_reused",
        ):
            adapter.create_update_thread_task(
                _principal(rw3_fixture.team_id), conflicting_signal_request
            )
        conflicting_budget_request = replace(
            request,
            budget={**budget, "max_cost_usd": 0.04},
        )
        with pytest.raises(
            OperatorTaskRequestConflict,
            match="update_thread_idempotency_key_reused",
        ):
            adapter.create_update_thread_task(
                _principal(rw3_fixture.team_id), conflicting_budget_request
            )
        with pytest.raises(
            OperatorApplicationError,
            match="update_thread_signal_not_available",
        ):
            adapter.create_update_thread_task(
                _principal(rw3_fixture.team_id),
                UpdateThreadTaskRequest(
                    thread_id=rw3_fixture.thread_id,
                    idempotency_key=uuid4(),
                    signal_id=foreign_signal_id,
                    budget=budget,
                ),
            )

        hypothesis_id, _ = _seed_hypothesis_and_link(
            session_factory, rw3_fixture
        )
        context_assembler = UpdateThreadContextAssembler(
            session_factory, snapshot_store
        )
        raw_completion = _evidence_response(hypothesis_id, signal_id, quote)
        provider = _OpenAIUpdateThreadProvider(raw_completion)
        captured_prompts: list[str] = []
        original_generate_raw = provider.generate_raw

        def capture_generate_raw(**kwargs):
            captured_prompts.append(kwargs["user_prompt"])
            return original_generate_raw(**kwargs)

        monkeypatch.setattr(provider, "generate_raw", capture_generate_raw)
        cost_service = TaskGenerationCostService(
            session_factory,
            update_thread_rate_cards=(_authorized_live_rate_card(),),
        )
        result = UpdateThreadWorker(
            session_factory,
            snapshot_store,
            provider,
            context_assembler=context_assembler,
            cost_service=cost_service,
        ).run(created.task_id)

        assert result.task_id == created.task_id
        assert len(captured_prompts) == 1
        assert quote in captured_prompts[0]
        assert "incoming_signals" in captured_prompts[0]
        with session_factory() as session:
            task = session.get(Task, created.task_id)
            context_event = session.scalar(
                select(Event).where(
                    Event.task_id == created.task_id,
                    Event.type == CONTEXT_EVENT_TYPE,
                )
            )
            evidence = session.scalar(
                select(EvidenceLink).where(
                    EvidenceLink.originating_task_id == created.task_id
                )
            )
            assert task is not None and task.status == "done"
            assert task.budget == budget
            assert context_event is not None
            assert evidence is not None
            assert evidence.quote_text == quote
            assert evidence.quote_start == signal_text.index(quote)
            assert evidence.quote_end == signal_text.index(quote) + len(quote)
            document = json.loads(
                snapshot_store.read(context_event.payload["snapshot_ref"])
            )
            incoming = document["incoming_signals"]
            assert len(incoming) == 1
            assert incoming[0]["signal_id"] == str(signal_id)
            assert incoming[0]["selection_source"] == "request"
            assert incoming[0]["text"] == signal_text[:16_000]
            assert incoming[0]["truncated"] is True
            assert incoming[0]["total_characters"] == len(signal_text)
            assert incoming[0]["included_characters"] == 16_000
            artifact = AssembledUpdateThreadContext(
                task_id=task.id,
                team_id=task.team_id,
                thread_id=rw3_fixture.thread_id,
                attempt=1,
                snapshot_ref=context_event.payload["snapshot_ref"],
                content_hash=context_event.payload["content_hash"],
                event_id=context_event.id,
                manifest=context_event.payload["manifest"],
                document=document,
            )
            verified = context_assembler.verify_context_in_session(
                session, task, artifact
            )
            assert verified.replayed is True

            from core.world_memory import load_model_update_thread_envelope

            envelope = load_model_update_thread_envelope(
                session, task, 1, snapshot_store
            )
            assert envelope.task_id == created.task_id
            assert envelope.proposals[0].quote_start == signal_text.index(quote)
            assert envelope.proposals[0].quote_end == (
                signal_text.index(quote) + len(quote)
            )
    finally:
        with session_factory.begin() as session:
            session.execute(
                delete(EvidenceLink).where(
                    EvidenceLink.team_id == rw3_fixture.team_id
                )
            )
            session.execute(
                delete(Signal).where(Signal.id.in_(new_signal_ids))
            )


def test_p1b_v2_includes_matched_dispositions_without_request_signal_duplicates(
    session_factory: sessionmaker[Session],
    snapshot_store: SnapshotStore,
    rw3_fixture: Fixture,
) -> None:
    now = datetime.now(timezone.utc)
    request_signal_id, matched_signal_id = uuid4(), uuid4()
    ids = [request_signal_id, matched_signal_id]
    content = b"P1b incoming signal disposition fixture."
    snapshot_ref, snapshot_hash = snapshot_store.put(content)
    with session_factory.begin() as session:
        session.add_all(
            [
                Signal(
                    id=signal_id,
                    domain="rw3_test",
                    source_type="fixture",
                    origin_url=f"https://example.test/matched/{signal_id}",
                    fetched_at=now,
                    content_hash=snapshot_hash,
                    snapshot_ref=snapshot_ref,
                )
                for signal_id in ids
            ]
        )
        session.flush()
        for signal_id in ids:
            triage_task_id = uuid4()
            session.add(
                Task(
                    id=triage_task_id,
                    team_id=rw3_fixture.team_id,
                    task_type="triage_signal",
                    signal_id=signal_id,
                    identity_version="triage_identity_v1",
                    status="done",
                    attempt_count=1,
                    policy_version=1,
                    allowed_writes=["SignalDisposition"],
                    budget=dict(TASK_BUDGET),
                    completed_at=now,
                )
            )
            session.flush()
            session.add(
                SignalDisposition(
                    id=uuid4(),
                    team_id=rw3_fixture.team_id,
                    signal_id=signal_id,
                    disposition="matched",
                    thread_id=rw3_fixture.thread_id,
                    duplicate_of_signal_id=None,
                    reason_code=None,
                    decided_by_task_id=triage_task_id,
                    identity_version="triage_identity_v1",
                )
            )

    request = UpdateThreadTaskRequest(
        thread_id=rw3_fixture.thread_id,
        idempotency_key=uuid4(),
        signal_id=request_signal_id,
    )
    created = OperatorApplicationAdapter(session_factory).create_update_thread_task(
        _principal(rw3_fixture.team_id), request
    )
    _admit_fixture_task(session_factory, created.task_id)
    context = UpdateThreadContextAssembler(
        session_factory, snapshot_store, context_version="v2"
    ).assemble(created.task_id, 1)

    assert [item["signal_id"] for item in context.document["incoming_signals"]] == [
        str(request_signal_id),
        str(matched_signal_id),
    ]
    assert [
        item["selection_source"] for item in context.document["incoming_signals"]
    ] == ["request", "triage_matched"]
    assert context.manifest["total_incoming_signal_count"] == 2
    assert context.manifest["incoming_signal_ids"] == [
        str(request_signal_id),
        str(matched_signal_id),
    ]


def test_p1b_v2_uses_newest_evidence_window_and_character_budget(
    session_factory: sessionmaker[Session],
    snapshot_store: SnapshotStore,
    rw3_fixture: Fixture,
) -> None:
    _, first_created = _create_task(session_factory, rw3_fixture)
    _admit_fixture_task(session_factory, first_created.task_id)
    hypothesis_id = uuid4()
    first_now = datetime.now(timezone.utc)
    first_signal_ids: list[UUID] = []
    first_link_ids: list[UUID] = []
    with session_factory.begin() as session:
        session.add(
            Hypothesis(
                id=hypothesis_id,
                team_id=rw3_fixture.team_id,
                thread_id=rw3_fixture.thread_id,
                statement="The ten-source synthesis remains current.",
                status="active",
                confidence="low",
                created_at=first_now,
                last_touched_at=first_now,
            )
        )
        session.flush()
        for index in range(10):
            signal_id = uuid4()
            content = f"Unique source snapshot number {index}.".encode("utf-8")
            snapshot_ref, snapshot_hash = snapshot_store.put(content)
            signal_ids = first_signal_ids
            signal_ids.append(signal_id)
            session.add(
                Signal(
                    id=signal_id,
                    domain="rw3_test",
                    source_type="fixture",
                    origin_url=f"https://example.test/ten/{signal_id}",
                    fetched_at=first_now + timedelta(microseconds=index),
                    content_hash=snapshot_hash,
                    snapshot_ref=snapshot_ref,
                )
            )
            session.flush()
            link_id = uuid4()
            first_link_ids.append(link_id)
            session.add(
                EvidenceLink(
                    id=link_id,
                    team_id=rw3_fixture.team_id,
                    subject_kind="hypothesis",
                    evaluation_id=None,
                    hypothesis_id=hypothesis_id,
                    originating_task_id=rw3_fixture.source_task_id,
                    source_kind="signal",
                    outcome_id=None,
                    signal_id=signal_id,
                    snapshot_ref=snapshot_ref,
                    snapshot_hash=snapshot_hash,
                    stance="mentions",
                    quote_text=None,
                    quote_start=None,
                    quote_end=None,
                    reference_key=f"p1b-ten:{link_id}",
                    created_at=first_now + timedelta(microseconds=index),
                )
            )

    with pytest.raises(
        UpdateThreadContextError,
        match="update_thread_evidence_link_bound_exceeded",
    ):
        UpdateThreadContextAssembler(
            session_factory, snapshot_store
        ).assemble(first_created.task_id, 1)

    first_context = UpdateThreadContextAssembler(
        session_factory, snapshot_store, context_version="v2"
    ).assemble(first_created.task_id, 1)
    first_ids = [item["id"] for item in first_context.document["evidence_links"]]
    assert len(first_ids) == 10
    assert set(first_ids) == {str(value) for value in first_link_ids}
    assert len(first_context.document["source_snapshots"]) == 10
    first_times = [
        item["created_at"] for item in first_context.document["evidence_links"]
    ]
    assert first_times == sorted(first_times)
    assert first_context.manifest["evidence_links_truncated"] is False

    _, second_created = _create_task(session_factory, rw3_fixture)
    _admit_fixture_task(session_factory, second_created.task_id)
    large_now = first_now + timedelta(seconds=1)
    large_link_ids: list[UUID] = []
    large_signal_ids: list[UUID] = []
    with session_factory.begin() as session:
        for index in range(40):
            signal_id = uuid4()
            quote = f"{index:03d}" + chr(65 + (index % 26)) * 697
            snapshot_text = quote + " source tail"
            snapshot_ref, snapshot_hash = snapshot_store.put(
                snapshot_text.encode("utf-8")
            )
            large_signal_ids.append(signal_id)
            session.add(
                Signal(
                    id=signal_id,
                    domain="rw3_test",
                    source_type="fixture",
                    origin_url=f"https://example.test/large/{signal_id}",
                    fetched_at=large_now + timedelta(microseconds=index),
                    content_hash=snapshot_hash,
                    snapshot_ref=snapshot_ref,
                )
            )
            session.flush()
            link_id = uuid4()
            large_link_ids.append(link_id)
            session.add(
                EvidenceLink(
                    id=link_id,
                    team_id=rw3_fixture.team_id,
                    subject_kind="hypothesis",
                    evaluation_id=None,
                    hypothesis_id=hypothesis_id,
                    originating_task_id=rw3_fixture.source_task_id,
                    source_kind="signal",
                    outcome_id=None,
                    signal_id=signal_id,
                    snapshot_ref=snapshot_ref,
                    snapshot_hash=snapshot_hash,
                    stance="supports",
                    quote_text=quote,
                    quote_start=0,
                    quote_end=len(quote),
                    reference_key=f"p1b-large:{link_id}",
                    created_at=large_now + timedelta(microseconds=index),
                )
            )

    large_context = UpdateThreadContextAssembler(
        session_factory, snapshot_store, context_version="v2"
    ).assemble(second_created.task_id, 1)
    large_links = large_context.document["evidence_links"]
    assert len(large_links) == 22
    assert large_context.manifest["total_evidence_link_count"] == 50
    assert large_context.manifest["evidence_characters"] == 22 * 700
    assert large_context.manifest["evidence_links_truncated"] is True
    assert set(item["id"] for item in large_links) == {
        str(item) for item in large_link_ids[-22:]
    }
    chronological = [item["created_at"] for item in large_links]
    assert chronological == sorted(chronological)
    assert len(large_context.document["source_snapshots"]) == 22
    with session_factory.begin() as session:
        session.execute(
            delete(EvidenceLink).where(
                EvidenceLink.id.in_(first_link_ids + large_link_ids)
            )
        )
        session.execute(
            delete(Signal).where(
                Signal.id.in_(first_signal_ids + large_signal_ids)
            )
        )


def test_p1b_v2_confidence_changes_are_chronological_not_uuid_sorted(
    session_factory: sessionmaker[Session],
    snapshot_store: SnapshotStore,
    rw3_fixture: Fixture,
) -> None:
    _, created = _create_task(session_factory, rw3_fixture)
    _admit_fixture_task(session_factory, created.task_id)
    hypothesis_id, evidence_id = _seed_hypothesis_and_link(
        session_factory, rw3_fixture
    )
    older_at = datetime(2026, 1, 1, tzinfo=timezone.utc)
    newer_at = datetime(2026, 1, 2, tzinfo=timezone.utc)
    older_id = UUID(int=9_000)
    newer_id = UUID(int=1_000)
    with session_factory.begin() as session:
        session.add_all(
            [
                ConfidenceChange(
                    id=older_id,
                    team_id=rw3_fixture.team_id,
                    hypothesis_id=hypothesis_id,
                    from_confidence="low",
                    to_confidence="moderate",
                    cause_kind="evidence",
                    evidence_link_id=evidence_id,
                    created_by_task_id=rw3_fixture.source_task_id,
                    idempotency_key="p1b-older-confidence",
                    team_revision=0,
                    epoch_id=None,
                    accepted_at=None,
                    transition_ordinal=None,
                    created_at=older_at,
                ),
                ConfidenceChange(
                    id=newer_id,
                    team_id=rw3_fixture.team_id,
                    hypothesis_id=hypothesis_id,
                    from_confidence="moderate",
                    to_confidence="high",
                    cause_kind="evidence",
                    evidence_link_id=evidence_id,
                    created_by_task_id=rw3_fixture.source_task_id,
                    idempotency_key="p1b-newer-confidence",
                    team_revision=0,
                    epoch_id=None,
                    accepted_at=None,
                    transition_ordinal=None,
                    created_at=newer_at,
                ),
            ]
        )
    context = UpdateThreadContextAssembler(
        session_factory, snapshot_store, context_version="v2"
    ).assemble(created.task_id, 1)
    changes = context.document["confidence_changes"]
    assert [item["id"] for item in changes] == [str(older_id), str(newer_id)]
    assert [item["created_at"] for item in changes] == sorted(
        item["created_at"] for item in changes
    )
    assert context.manifest["confidence_change_ids"] == [
        str(older_id), str(newer_id)
    ]
    assert context.manifest["total_confidence_change_count"] == 2
    assert context.manifest["confidence_changes_truncated"] is False


def test_p1b_v2_team_experience_filtering_and_replay_skip_retrieval(
    session_factory: sessionmaker[Session],
    snapshot_store: SnapshotStore,
    rw3_fixture: Fixture,
) -> None:
    class StubRetriever:
        def __init__(self) -> None:
            self.calls = 0
            self.queries: list[str] = []

        def retrieve(self, team_id: UUID, query: str):
            self.calls += 1
            self.queries.append(query)
            return (SimpleNamespace(logical_core="domain_knowledge"),)

    retriever = StubRetriever()
    _, created = _create_task(session_factory, rw3_fixture)
    _admit_fixture_task(session_factory, created.task_id)
    assembler = UpdateThreadContextAssembler(
        session_factory,
        snapshot_store,
        team_experience_retriever=retriever,
    )
    first = assembler.assemble(created.task_id, 1)
    assert retriever.calls == 1
    assert retriever.queries == ["Supply conditions"]
    assert first.document["team_experience"] == []
    assert first.manifest["team_experience_query_hash"] is not None
    replayed = assembler.assemble(created.task_id, 1)
    assert replayed.replayed is True
    assert replayed.snapshot_ref == first.snapshot_ref
    assert retriever.calls == 1


def test_p1b_v2_rejects_stale_team_experience_passages(
    session_factory: sessionmaker[Session],
    snapshot_store: SnapshotStore,
    rw3_fixture: Fixture,
) -> None:
    class StaleRetriever:
        def retrieve(self, team_id: UUID, query: str):
            space = EmbeddingSpace(
                provider="p1b-test",
                model="p1b-model",
                revision="p1b-r1",
                dimensions=4,
                configuration="p1b-test-v1",
            )
            return (
                SimpleNamespace(
                    logical_core="team_experience",
                    signal_id=None,
                    source_url=None,
                    source_type=None,
                    snapshot_ref=None,
                    content_hash="sha256:" + "a" * 64,
                    chunk_id=uuid4(),
                    chunk_index=0,
                    text="A stale retained-experience passage.",
                    chunk_hash="sha256:" + "b" * 64,
                    score=0.8,
                    embedding_space_key=space.key,
                    embedding_provider=space.provider,
                    embedding_model=space.model,
                    embedding_revision=space.revision,
                    embedding_configuration=space.configuration,
                    embedding_dimensions=space.dimensions,
                    truncated=False,
                    knowledge_item_id=uuid4(),
                    knowledge_item_version=1,
                    origin_learning_change_id=uuid4(),
                    current_learning_change_id=uuid4(),
                    content_hash_scheme="watch.r7b.knowledge-content.v2",
                ),
            )

    _, created = _create_task(session_factory, rw3_fixture)
    _admit_fixture_task(session_factory, created.task_id)
    with pytest.raises(
        UpdateThreadContextError,
        match="team_experience_item_not_current_or_eligible",
    ):
        UpdateThreadContextAssembler(
            session_factory,
            snapshot_store,
            team_experience_retriever=StaleRetriever(),
        ).assemble(created.task_id, 1)
    with session_factory() as session:
        assert session.scalar(
            select(Event.id).where(
                Event.task_id == created.task_id,
                Event.type == CONTEXT_EVENT_TYPE,
            )
        ) is None


def test_p1b_v1_context_replays_through_v2_configured_assembler(
    session_factory: sessionmaker[Session],
    snapshot_store: SnapshotStore,
    rw3_fixture: Fixture,
) -> None:
    _, created = _create_task(session_factory, rw3_fixture)
    _admit_fixture_task(session_factory, created.task_id)
    v1_assembler = UpdateThreadContextAssembler(session_factory, snapshot_store)
    original = v1_assembler.assemble(created.task_id, 1)
    assert original.document["schema_version"] == "rw3-update-thread-context-v1"

    v2_assembler = UpdateThreadContextAssembler(
        session_factory, snapshot_store, context_version="v2"
    )
    replayed = v2_assembler.assemble(created.task_id, 1)
    assert replayed.replayed is True
    assert replayed.snapshot_ref == original.snapshot_ref
    assert replayed.content_hash == original.content_hash
    assert replayed.document["schema_version"] == "rw3-update-thread-context-v1"
    with session_factory() as session:
        task = session.get(Task, created.task_id)
        assert task is not None
        verified = v2_assembler.verify_context_in_session(
            session, task, original
        )
        assert verified.replayed is True
    with pytest.raises(
        UpdateThreadContextError,
        match="update_thread_context_v1_disallows_team_experience",
    ):
        UpdateThreadContextAssembler(
            session_factory,
            snapshot_store,
            context_version="v1",
            team_experience_retriever=SimpleNamespace(),
        )


def test_p1b_v2_validates_canonical_team_experience_and_skips_retrieval_on_replay(
    session_factory: sessionmaker[Session],
    snapshot_store: SnapshotStore,
    rw3_fixture: Fixture,
) -> None:
    experience = TeamExperienceEnv(
        session_factory=session_factory,
        snapshot_store=snapshot_store,
        team_id=rw3_fixture.team_id,
        policy_version=2,
        schema_version=2,
    )
    with session_factory.begin() as session:
        session.add(
            TeamPolicy(
                id=experience.policy_id,
                team_id=rw3_fixture.team_id,
                version=2,
                schema_version=2,
                rules={
                    "sources": [],
                    "review": {"knowledge_item_interval_days": 30},
                },
            )
        )
    item_id = experience.add_accepted_item(
        title="P1b retained source review",
        statement="Use the retained checklist to review incoming science sources.",
        body="Preserve provenance, limitations, and counterexamples in every review.",
    )
    TeamExperienceIndexer(
        session_factory, FakeEmbeddingProvider()
    ).index_knowledge_item(item_id)
    with session_factory() as session:
        chunk = session.scalar(
            select(TeamExperienceChunk).where(
                TeamExperienceChunk.knowledge_item_id == item_id
            )
        )
        assert chunk is not None
        passage = SimpleNamespace(
            signal_id=None,
            source_url=None,
            source_type=None,
            snapshot_ref=None,
            content_hash=chunk.item_content_hash,
            chunk_id=chunk.id,
            chunk_index=chunk.chunk_index,
            text=chunk.chunk_text,
            chunk_hash=chunk.chunk_hash,
            score=0.91,
            lexical_rank=1,
            vector_rank=1,
            embedding_space_key=chunk.embedding_space_key,
            embedding_provider=chunk.embedding_provider,
            embedding_model=chunk.embedding_model,
            embedding_revision=chunk.embedding_revision,
            embedding_configuration=chunk.embedding_configuration,
            embedding_dimensions=chunk.embedding_dimensions,
            truncated=False,
            logical_core="team_experience",
            knowledge_item_id=chunk.knowledge_item_id,
            knowledge_item_version=chunk.item_version,
            origin_learning_change_id=chunk.origin_learning_change_id,
            current_learning_change_id=chunk.current_learning_change_id,
            content_hash_scheme=chunk.content_hash_scheme,
        )

    class StubRetriever:
        def __init__(self) -> None:
            self.calls = 0

        def retrieve(self, team_id: UUID, query: str):
            self.calls += 1
            return (
                SimpleNamespace(logical_core="domain_knowledge"),
                passage,
            )

    retriever = StubRetriever()
    _, created = _create_task(session_factory, rw3_fixture)
    _admit_fixture_task(session_factory, created.task_id)
    assembler = UpdateThreadContextAssembler(
        session_factory,
        snapshot_store,
        context_version="v2",
        team_experience_retriever=retriever,
    )
    first = assembler.assemble(created.task_id, 1)
    assert retriever.calls == 1
    assert len(first.document["team_experience"]) == 1
    entry = first.document["team_experience"][0]
    assert entry["knowledge_item_id"] == str(item_id)
    assert entry["knowledge_item_version"] == chunk.item_version
    assert entry["content_hash"] == chunk.item_content_hash
    assert entry["origin_learning_change_id"] == str(
        chunk.origin_learning_change_id
    )
    assert entry["current_learning_change_id"] == str(
        chunk.current_learning_change_id
    )
    assert entry["chunk_id"] == str(chunk.id)
    assert entry["chunk_hash"] == chunk.chunk_hash
    assert entry["text"] == chunk.chunk_text
    assert entry["score"] == 0.91
    assert first.manifest["team_experience_chunk_ids"] == [str(chunk.id)]
    assert first.manifest["team_experience_item_ids"] == [str(item_id)]

    # Replay is authoritative and must not re-run retrieval or revalidate an
    # index projection that has since become unavailable.
    with session_factory.begin() as session:
        index_state = session.scalar(
            select(TeamExperienceIndexState).where(
                TeamExperienceIndexState.knowledge_item_id == item_id
            )
        )
        assert index_state is not None
        index_state.status = "ineligible"
    replayed = assembler.assemble(created.task_id, 1)
    assert replayed.replayed is True
    assert replayed.snapshot_ref == first.snapshot_ref
    assert retriever.calls == 1



def test_p1b_v2_rejects_cross_team_team_experience_projection(
    session_factory: sessionmaker[Session],
    snapshot_store: SnapshotStore,
    rw3_fixture: Fixture,
) -> None:
    foreign = TeamExperienceEnv(
        session_factory=session_factory,
        snapshot_store=snapshot_store,
    )
    foreign.create()
    item_id = foreign.add_accepted_item()
    TeamExperienceIndexer(
        session_factory, FakeEmbeddingProvider()
    ).index_knowledge_item(item_id)
    with session_factory() as session:
        chunk = session.scalar(
            select(TeamExperienceChunk).where(
                TeamExperienceChunk.knowledge_item_id == item_id
            )
        )
        assert chunk is not None
        passage = SimpleNamespace(
            signal_id=None,
            source_url=None,
            source_type=None,
            snapshot_ref=None,
            content_hash=chunk.item_content_hash,
            chunk_id=chunk.id,
            chunk_index=chunk.chunk_index,
            text=chunk.chunk_text,
            chunk_hash=chunk.chunk_hash,
            score=0.85,
            lexical_rank=1,
            vector_rank=1,
            embedding_space_key=chunk.embedding_space_key,
            embedding_provider=chunk.embedding_provider,
            embedding_model=chunk.embedding_model,
            embedding_revision=chunk.embedding_revision,
            embedding_configuration=chunk.embedding_configuration,
            embedding_dimensions=chunk.embedding_dimensions,
            truncated=False,
            logical_core="team_experience",
            knowledge_item_id=chunk.knowledge_item_id,
            knowledge_item_version=chunk.item_version,
            origin_learning_change_id=chunk.origin_learning_change_id,
            current_learning_change_id=chunk.current_learning_change_id,
            content_hash_scheme=chunk.content_hash_scheme,
        )

    class ForeignRetriever:
        def retrieve(self, team_id: UUID, query: str):
            return (passage,)

    _, created = _create_task(session_factory, rw3_fixture)
    _admit_fixture_task(session_factory, created.task_id)
    with pytest.raises(
        UpdateThreadContextError,
        match="team_experience_item_not_current_or_eligible",
    ):
        UpdateThreadContextAssembler(
            session_factory,
            snapshot_store,
            context_version="v2",
            team_experience_retriever=ForeignRetriever(),
        ).assemble(created.task_id, 1)
    with session_factory() as session:
        assert session.scalar(
            select(Event.id).where(
                Event.task_id == created.task_id,
                Event.type == CONTEXT_EVENT_TYPE,
            )
        ) is None


def test_p1b_v1_mode_rejects_request_signal_id(
    session_factory: sessionmaker[Session],
    snapshot_store: SnapshotStore,
    rw3_fixture: Fixture,
) -> None:
    request = UpdateThreadTaskRequest(
        thread_id=rw3_fixture.thread_id,
        idempotency_key=uuid4(),
        signal_id=rw3_fixture.signal_id,
    )
    created = OperatorApplicationAdapter(session_factory).create_update_thread_task(
        _principal(rw3_fixture.team_id), request
    )
    _admit_fixture_task(session_factory, created.task_id)
    with pytest.raises(
        UpdateThreadContextError,
        match="update_thread_context_v1_disallows_signal_id",
    ):
        UpdateThreadContextAssembler(
            session_factory, snapshot_store, context_version="v1"
        ).assemble(created.task_id, 1)


def test_p1b_operator_boundary_rejects_invalid_request_budget(
    session_factory: sessionmaker[Session],
    rw3_fixture: Fixture,
) -> None:
    request = UpdateThreadTaskRequest(
        thread_id=rw3_fixture.thread_id,
        idempotency_key=uuid4(),
        budget={
            "max_tool_calls": 1,
            "max_cost_usd": 0.05,
            "deadline_seconds": 120,
        },
    )
    with pytest.raises(
        OperatorApplicationError,
        match="invalid_update_thread_budget",
    ):
        OperatorApplicationAdapter(session_factory).create_update_thread_task(
            _principal(rw3_fixture.team_id), request
        )



def test_update_thread_system_prompt_has_kind_first_schemas_and_preserves_rules(
) -> None:
    prompt = " ".join(worker_module.SYSTEM_PROMPT.split())
    skeletons = (
        (
            '{"kind":"hypothesis_create","key":"<unique-slug>",'
            '"hypothesis_id":"<new-uuidv4>","statement":"...","confidence":"low"}'
        ),
        (
            '{"kind":"evidence_link_add","key":"<unique-slug>",'
            '"hypothesis_id":"<uuid>","source_kind":"signal","signal_id":"<uuid>",'
            '"stance":"supports|challenges|mentions","quote_text":"..."}'
        ),
        (
            '{"kind":"evidence_link_add","key":"<unique-slug>",'
            '"hypothesis_id":"<uuid>","source_kind":"outcome","outcome_id":"<uuid>",'
            '"stance":"supports|challenges|mentions","quote_text":"..."}'
        ),
        (
            '{"kind":"confidence_change","key":"<unique-slug>",'
            '"hypothesis_id":"<uuid>","evidence_link_id":"<existing-committed-uuid>",'
            '"to_confidence":"low|moderate|high"}'
        ),
        (
            '{"kind":"hypothesis_transition","key":"<unique-slug>",'
            '"hypothesis_id":"<uuid>","action":"reject|supersede","reason":"..."}'
        ),
    )
    for skeleton in skeletons:
        assert skeleton in prompt
    assert 'Never place "key" before "kind"' in prompt
    assert "never repeat any field name" in prompt
    assert "never add extra fields" in prompt
    assert '"key_note"' in prompt and '"kind_note"' in prompt
    assert "Never paraphrase quote_text" in prompt
    assert (
        "quote_text must be one exact contiguous verbatim sentence or clause"
        in prompt
    )
    assert "When reviewing a new Signal with substantive findings" in prompt
    assert "up to 2-3 concise evidence_link_add quotes" in prompt
    assert "methodology/evidence class" in prompt
    assert "primary datasets or instruments named" in prompt
    assert "main quantitative results with units/uncertainties" in prompt
    assert "explicit limitations, caveats, or scope conditions" in prompt
    assert "Skip boilerplate background sentences that carry no findings" in prompt
    assert "Omit snapshot_ref, snapshot_hash, quote_start, and quote_end" in prompt
    assert "existing committed EvidenceLink" in prompt
    assert "A supports link may not lower confidence" in prompt
    assert "a challenges link may not raise confidence" in prompt
    assert "successor_hypothesis_id must reference" in prompt
    assert "json_decode_error" in worker_module.RETRYABLE_MODEL_OUTPUT_CATEGORIES


@pytest.mark.parametrize(
    ("raw_completion", "expected_category"),
    [
        (
            '{"proposals":[{"key":"p1","kind":"evidence_link_add",'
            '"key":"p1","hypothesis_id":"00000000-0000-4000-8000-000000000001"}]}',
            "duplicate_json_object_key",
        ),
        (
            json.dumps(
                {
                    "proposals": [
                        {
                            "kind": "hypothesis_create",
                            "key": "p1",
                            "key_note": "forbidden",
                            "kind_note": "forbidden",
                            "hypothesis_id": str(UUID(int=4)),
                            "statement": "Extra keys remain forbidden.",
                            "confidence": "low",
                        }
                    ]
                }
            ),
            "pydantic_validation_error",
        ),
    ],
)
def test_update_thread_default_invalid_output_is_terminal_on_attempt_one(
    session_factory: sessionmaker[Session],
    snapshot_store: SnapshotStore,
    rw3_fixture: Fixture,
    raw_completion: str,
    expected_category: str,
) -> None:
    _, created = _create_task(session_factory, rw3_fixture)
    provider = _FakeUpdateThreadProvider(raw_completion)
    worker = UpdateThreadWorker(session_factory, snapshot_store, provider)
    with pytest.raises(UpdateThreadWorkerError) as caught:
        worker.run(created.task_id)
    assert caught.value.reason == "update_thread_model_output_invalid"
    assert caught.value.retryable is False
    assert caught.value.diagnostic is not None
    assert caught.value.diagnostic["category"] == expected_category
    assert provider.calls == 1
    with session_factory() as session:
        task = session.get(Task, created.task_id)
        charge = session.scalar(
            select(TaskGenerationCharge).where(
                TaskGenerationCharge.task_id == created.task_id
            )
        )
        assert task is not None and task.status == "failed"
        assert task.attempt_count == 1
        assert charge is not None and charge.status == "reconciled"


def test_update_thread_opt_in_recovers_duplicate_key_with_content_free_feedback(
    session_factory: sessionmaker[Session],
    snapshot_store: SnapshotStore,
    rw3_fixture: Fixture,
) -> None:
    hypothesis_id, _ = _seed_hypothesis_and_link(session_factory, rw3_fixture)
    _, created = _create_task(session_factory, rw3_fixture)
    raw_attempt_one = (
        '{"proposals":[{"key":"p1","kind":"evidence_link_add","key":"p1",'
        '"quote_text":"RAW_COMPLETION_MUST_NEVER_ENTER_A_PROMPT"}]}'
    )
    raw_attempt_two = json.dumps(
        {
            "proposals": [
                {
                    "kind": "evidence_link_add",
                    "key": "retry-evidence-link",
                    "hypothesis_id": str(hypothesis_id),
                    "source_kind": "signal",
                    "signal_id": str(rw3_fixture.signal_id),
                    "stance": "mentions",
                    "quote_text": _CONTENT.decode("utf-8"),
                }
            ]
        },
        separators=(",", ":"),
    )

    class _TwoAttemptProvider(_FakeUpdateThreadProvider):
        def __init__(self) -> None:
            super().__init__(raw_attempt_one)
            self.completions = [raw_attempt_one, raw_attempt_two]
            self.system_prompts: list[str] = []
            self.user_prompts: list[str] = []
            self.quoted_system_prompts: list[str] = []

        def maximum_request_cost(
            self, *, system_prompt: str, user_prompt: str
        ) -> GenerationCostQuote:
            self.quoted_system_prompts.append(system_prompt)
            return super().maximum_request_cost(
                system_prompt=system_prompt, user_prompt=user_prompt
            )

        def generate_raw(
            self,
            *,
            system_prompt: str,
            user_prompt: str,
            temperature: float = 0.1,
            timeout_seconds: float | None = None,
            deadline_monotonic: float | None = None,
        ) -> GenerationResult:
            self.raw_completion = self.completions[self.calls]
            self.system_prompts.append(system_prompt)
            self.user_prompts.append(user_prompt)
            self.finish_reason = None
            return super().generate_raw(
                system_prompt=system_prompt,
                user_prompt=user_prompt,
                temperature=temperature,
                timeout_seconds=timeout_seconds,
                deadline_monotonic=deadline_monotonic,
            )

    provider = _TwoAttemptProvider()
    worker = UpdateThreadWorker(
        session_factory,
        snapshot_store,
        provider,
        retry_invalid_model_output=True,
    )
    with pytest.raises(UpdateThreadWorkerError) as first_failure:
        worker.run(created.task_id)
    assert first_failure.value.retryable is True
    assert first_failure.value.diagnostic == {
        "category": "duplicate_json_object_key",
        "proposal_index": None,
        "proposal_key": None,
        "detail": "key=key",
    }
    with session_factory() as session:
        task = session.get(Task, created.task_id)
        failed_event = session.scalar(
            select(Event).where(
                Event.task_id == created.task_id,
                Event.type == "task_attempt_failed",
            )
        )
        scheduled_event = session.scalar(
            select(Event).where(
                Event.task_id == created.task_id,
                Event.type == "task_retry_scheduled",
            )
        )
        rejected_event = session.scalar(
            select(Event).where(
                Event.task_id == created.task_id,
                Event.type == OUTPUT_REJECTED_EVENT_TYPE,
            )
        )
        first_charge = session.scalar(
            select(TaskGenerationCharge).where(
                TaskGenerationCharge.task_id == created.task_id,
                TaskGenerationCharge.attempt_count == 1,
            )
        )
        assert task is not None and task.status == "pending"
        assert task.attempt_count == 1
        assert failed_event is not None and scheduled_event is not None
        assert failed_event.payload["failure_reason"] == (
            "update_thread_model_output_invalid"
        )
        assert rejected_event is not None
        assert rejected_event.payload["category"] == "duplicate_json_object_key"
        assert rejected_event.payload["detail"] == "key=key"
        assert raw_attempt_one not in json.dumps(rejected_event.payload)
        assert first_charge is not None and first_charge.status == "reconciled"

    result = worker.run(created.task_id)
    assert provider.calls == 2
    assert len(provider.system_prompts) == len(provider.quoted_system_prompts) == 2
    assert provider.system_prompts == provider.quoted_system_prompts
    second_system_prompt = provider.system_prompts[1]
    assert "Attempt 2" in second_system_prompt
    assert "duplicate_json_object_key" in second_system_prompt
    assert "key=key" in second_system_prompt
    assert '"kind" followed by "key"' in second_system_prompt
    assert "snapshot_ref" in second_system_prompt
    assert "quote_start" in second_system_prompt
    assert raw_attempt_one not in second_system_prompt
    assert all(raw_attempt_one not in value for value in provider.user_prompts)
    assert all(set(json.loads(value)) == {"context"} for value in provider.user_prompts)
    assert json.loads(provider.user_prompts[1])["context"] == result.context.document
    assert "RAW_COMPLETION_MUST_NEVER_ENTER_A_PROMPT" not in (
        provider.user_prompts[1] + second_system_prompt
    )

    from core.world_memory import (
        load_model_update_thread_envelope,
        validate_model_update_thread_marker,
    )

    with session_factory() as session:
        task = session.get(Task, created.task_id)
        charges = list(
            session.scalars(
                select(TaskGenerationCharge)
                .where(TaskGenerationCharge.task_id == created.task_id)
                .order_by(TaskGenerationCharge.attempt_count)
            )
        )
        linked_evidence = session.scalar(
            select(EvidenceLink).where(
                EvidenceLink.originating_task_id == created.task_id
            )
        )
        marker = session.scalar(
            select(Event).where(
                Event.task_id == created.task_id,
                Event.type == "update_thread_committed",
            )
        )
        assert task is not None and task.status == "done"
        assert task.attempt_count == 2
        assert [charge.attempt_count for charge in charges] == [1, 2]
        assert [charge.status for charge in charges] == ["reconciled", "reconciled"]
        assert linked_evidence is not None
        assert linked_evidence.hypothesis_id == hypothesis_id
        assert linked_evidence.snapshot_ref == rw3_fixture.snapshot_ref
        assert linked_evidence.snapshot_hash == rw3_fixture.snapshot_hash
        assert linked_evidence.quote_text == _CONTENT.decode("utf-8")
        assert linked_evidence.quote_start == 0
        assert linked_evidence.quote_end == len(_CONTENT.decode("utf-8"))
        assert marker is not None
        envelope = load_model_update_thread_envelope(
            session, task, result.attempt, snapshot_store
        )
        replayed = validate_model_update_thread_marker(
            session, task, envelope, marker, snapshot_store
        )
        assert replayed.replayed is True


@pytest.mark.parametrize(
    ("finish_reason", "expected_category"),
    [
        ("length", "generation_truncated_length"),
        ("content_filter", "generation_incomplete"),
    ],
)
def test_update_thread_opt_in_never_retries_incomplete_generation(
    session_factory: sessionmaker[Session],
    snapshot_store: SnapshotStore,
    rw3_fixture: Fixture,
    finish_reason: str,
    expected_category: str,
) -> None:
    _, created = _create_task(session_factory, rw3_fixture)
    provider = _FakeUpdateThreadProvider(
        '{"proposals":[]}', finish_reason=finish_reason
    )
    worker = UpdateThreadWorker(
        session_factory,
        snapshot_store,
        provider,
        retry_invalid_model_output=True,
    )
    with pytest.raises(UpdateThreadWorkerError) as caught:
        worker.run(created.task_id)
    assert caught.value.reason == "update_thread_model_output_invalid"
    assert caught.value.retryable is False
    assert caught.value.diagnostic is not None
    assert caught.value.diagnostic["category"] == expected_category
    assert provider.calls == 1
    with session_factory() as session:
        task = session.get(Task, created.task_id)
        retry_events = list(
            session.scalars(
                select(Event).where(
                    Event.task_id == created.task_id,
                    Event.type == "task_retry_scheduled",
                )
            )
        )
        assert task is not None and task.status == "failed"
        assert task.attempt_count == 1
        assert retry_events == []


def test_update_thread_opt_in_fails_closed_when_reconciled_attempt_exhausts_budget(
    session_factory: sessionmaker[Session],
    snapshot_store: SnapshotStore,
    rw3_fixture: Fixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    test_budget = {**TASK_BUDGET, "max_cost_usd": 0.006}
    monkeypatch.setattr("core.update_thread.TASK_BUDGET", test_budget)
    _, created = _create_task(session_factory, rw3_fixture)
    with session_factory.begin() as session:
        task = session.get(Task, created.task_id)
        assert task is not None
        task.budget = test_budget

    raw_duplicate = (
        '{"proposals":[{"key":"p1","kind":"hypothesis_create","key":"p1"}]}'
    )

    class _HighCostInvalidProvider(_FakeUpdateThreadProvider):
        def maximum_request_cost(
            self, *, system_prompt: str, user_prompt: str
        ) -> GenerationCostQuote:
            return GenerationCostQuote(
                provider=self.provider_name,
                model=self.model,
                maximum_input_tokens=30_000,
                maximum_output_tokens=1_024,
                input_usd_per_million_tokens=Decimal("0.152"),
                output_usd_per_million_tokens=Decimal("0.287"),
                pricing_revision="watch-rw3-update-thread-fake-v1",
            )

        def generate_raw(
            self,
            *,
            system_prompt: str,
            user_prompt: str,
            temperature: float = 0.1,
            timeout_seconds: float | None = None,
            deadline_monotonic: float | None = None,
        ) -> GenerationResult:
            self.calls += 1
            return GenerationResult(
                content={},
                model=self.model,
                usage=GenerationUsage(
                    input_tokens=30_000,
                    output_tokens=1_024,
                    estimated_cost_usd=Decimal("0.004853888"),
                ),
                elapsed_seconds=0.001,
                request_id=f"retry-budget-attempt-{self.calls}",
                raw_content=raw_duplicate,
            )

    provider = _HighCostInvalidProvider(raw_duplicate)
    worker = UpdateThreadWorker(
        session_factory,
        snapshot_store,
        provider,
        retry_invalid_model_output=True,
    )
    with pytest.raises(UpdateThreadWorkerError) as first:
        worker.run(created.task_id)
    assert first.value.retryable is True
    with pytest.raises(
        UpdateThreadWorkerError, match="task_generation_budget_exhausted"
    ):
        worker.run(created.task_id)
    assert provider.calls == 1
    with session_factory() as session:
        task = session.get(Task, created.task_id)
        charges = list(
            session.scalars(
                select(TaskGenerationCharge).where(
                    TaskGenerationCharge.task_id == created.task_id
                )
            )
        )
        failed = session.scalar(
            select(Event).where(
                Event.task_id == created.task_id,
                Event.type == "task_failed",
            )
        )
        assert task is not None and task.status == "failed"
        assert task.attempt_count == 2
        assert len(charges) == 1
        assert charges[0].attempt_count == 1
        assert charges[0].status == "reconciled"
        assert failed is not None
        assert failed.payload["failure_reason"] == "task_generation_budget_exhausted"


def test_update_thread_opt_in_final_attempt_uses_task_runtime_terminalization(
    session_factory: sessionmaker[Session],
    snapshot_store: SnapshotStore,
    rw3_fixture: Fixture,
) -> None:
    _, created = _create_task(session_factory, rw3_fixture)
    duplicate = (
        '{"proposals":[{"key":"p1","kind":"hypothesis_create","key":"p1"}]}'
    )
    provider = _FakeUpdateThreadProvider(duplicate)
    worker = UpdateThreadWorker(
        session_factory,
        snapshot_store,
        provider,
        retry_invalid_model_output=True,
    )
    for attempt in range(1, 4):
        with pytest.raises(UpdateThreadWorkerError) as caught:
            worker.run(created.task_id)
        assert caught.value.retryable is True
        with session_factory() as session:
            task = session.get(Task, created.task_id)
            assert task is not None
            assert task.attempt_count == attempt
            if attempt < 3:
                assert task.status == "pending"
            else:
                assert task.status == "failed"
    assert provider.calls == 3
    with session_factory() as session:
        charges = list(
            session.scalars(
                select(TaskGenerationCharge)
                .where(TaskGenerationCharge.task_id == created.task_id)
                .order_by(TaskGenerationCharge.attempt_count)
            )
        )
        terminal = session.scalar(
            select(Event).where(
                Event.task_id == created.task_id,
                Event.type == "task_failed",
            )
        )
        assert [charge.status for charge in charges] == [
            "reconciled",
            "reconciled",
            "reconciled",
        ]
        assert terminal is not None
        assert terminal.payload["failure_reason"] == (
            "update_thread_model_output_invalid"
        )



def test_update_thread_worker_rejects_non_boolean_retry_configuration(
    session_factory: sessionmaker[Session],
    snapshot_store: SnapshotStore,
) -> None:
    with pytest.raises(UpdateThreadWorkerError) as caught:
        UpdateThreadWorker(
            session_factory,
            snapshot_store,
            _FakeUpdateThreadProvider('{"proposals":[]}'),
            retry_invalid_model_output=1,  # type: ignore[arg-type]
        )
    assert caught.value.reason == "update_thread_worker_config_invalid"
