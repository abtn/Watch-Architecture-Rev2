"""RW-2 deterministic Operator world-memory commit proofs."""

from __future__ import annotations

import json
import os
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from threading import Barrier
from types import SimpleNamespace
from typing import Iterator
from uuid import UUID, uuid4

import pytest
from pydantic import ValidationError
from sqlalchemy import delete, select, update
from sqlalchemy import event as sqlalchemy_event
from sqlalchemy.orm import Session, sessionmaker

from core.models import (
    ConfidenceChange,
    Event,
    EvidenceLink,
    Hypothesis,
    Outcome,
    Signal,
    Task,
    Team,
    TeamExperienceChunk,
    TeamPolicy,
    Thread,
)
from core.operator_application import (
    OperatorApplicationAdapter,
    OperatorGrant,
    OperatorNotAuthorized,
    OperatorTaskRequestConflict,
    TrustedOperatorPrincipal,
)
from core.operator_approval import canonical_operator_identity
from core.snapshot_store import SnapshotStore
from core.task_runtime import TaskNotEligible, TaskRuntime, TerminalObservation
from core.world_memory import (
    ConfidenceChangeProposal,
    EvidenceLinkProposal,
    HypothesisCreateProposal,
    HypothesisTransitionProposal,
    OperatorUpdateRequest,
    WorldMemoryCommitService,
    WorldMemoryError,
    build_request_event_payload,
    task_id_for_request,
    validate_operator_update_terminal,
)

_CONTENT = b"Market report: supply increased by 5 percent."
_QUOTE = "supply increased by 5 percent"


@dataclass(frozen=True)
class WorldMemoryContext:
    team_id: UUID
    policy_id: UUID
    source_task_id: UUID
    signal_id: UUID
    thread_id: UUID
    snapshot_ref: str
    snapshot_hash: str
    content: bytes


@pytest.fixture
def world_memory_context(
    session_factory: sessionmaker[Session],
    snapshot_store: SnapshotStore,
) -> Iterator[WorldMemoryContext]:
    team_id, policy_id, source_task_id, signal_id, thread_id = (
        uuid4() for _ in range(5)
    )
    snapshot_ref, snapshot_hash = snapshot_store.put(_CONTENT)
    now = datetime.now(timezone.utc)
    context = WorldMemoryContext(
        team_id=team_id,
        policy_id=policy_id,
        source_task_id=source_task_id,
        signal_id=signal_id,
        thread_id=thread_id,
        snapshot_ref=snapshot_ref,
        snapshot_hash=snapshot_hash,
        content=_CONTENT,
    )
    with session_factory.begin() as session:
        session.add(Team(id=team_id, domain="world_memory_test", status="active"))
        session.flush()
        session.add(
            TeamPolicy(id=policy_id, team_id=team_id, version=1, rules={})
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
        session.flush()
        session.add(
            Signal(
                id=signal_id,
                domain="world_memory_test",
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
                domain="world_memory_test",
                title="Supply conditions",
                status="active",
            )
        )
        session.flush()

    try:
        yield context
    finally:
        with session_factory.begin() as session:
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
            session.execute(delete(Outcome).where(Outcome.team_id == team_id))
            session.execute(delete(Signal).where(Signal.id == signal_id))
            task_ids = select(Task.id).where(Task.team_id == team_id)
            session.execute(delete(Event).where(Event.task_id.in_(task_ids)))
            session.execute(delete(Task).where(Task.team_id == team_id))
            session.execute(
                delete(TeamPolicy).where(TeamPolicy.team_id == team_id)
            )
            session.execute(delete(Team).where(Team.id == team_id))


@pytest.fixture
def r8_control_group(
    session_factory: sessionmaker[Session],
    world_memory_context: WorldMemoryContext,
) -> WorldMemoryContext:
    """Provide the no-retained-experience baseline for R8 internal tests."""
    with session_factory() as session:
        assert list(
            session.scalars(
                select(TeamExperienceChunk).where(
                    TeamExperienceChunk.team_id == world_memory_context.team_id
                )
            )
        ) == []
    return world_memory_context


def _principal(team_id: UUID) -> TrustedOperatorPrincipal:
    return TrustedOperatorPrincipal(
        issuer="https://host.example/identity",
        subject="operator-rw2",
        grants=frozenset({OperatorGrant(team_id, "operator_update")}),
    )


def _quote_proposal(
    context: WorldMemoryContext,
    hypothesis_id: UUID,
    *,
    key: str = "evidence-1",
    stance: str = "supports",
    quote: str = _QUOTE,
    signal_id: UUID | None = None,
    snapshot_ref: str | None = None,
    snapshot_hash: str | None = None,
) -> EvidenceLinkProposal:
    content = context.content.decode("utf-8")
    try:
        start = content.index(quote)
    except ValueError:
        start = content.index(_QUOTE)
    return EvidenceLinkProposal(
        kind="evidence_link_add",
        key=key,
        hypothesis_id=hypothesis_id,
        source_kind="signal",
        signal_id=signal_id or context.signal_id,
        snapshot_ref=snapshot_ref,
        snapshot_hash=snapshot_hash,
        stance=stance,
        quote_text=quote,
        quote_start=start,
        quote_end=start + len(quote),
    )


def _seed_hypothesis_and_evidence(
    session_factory: sessionmaker[Session],
    context: WorldMemoryContext,
    *,
    stance: str = "supports",
    confidence: str = "low",
) -> tuple[UUID, UUID]:
    hypothesis_id, evidence_id = uuid4(), uuid4()
    now = datetime.now(timezone.utc)
    with session_factory.begin() as session:
        session.add(
            Hypothesis(
                id=hypothesis_id,
                team_id=context.team_id,
                thread_id=context.thread_id,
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
                team_id=context.team_id,
                subject_kind="hypothesis",
                evaluation_id=None,
                hypothesis_id=hypothesis_id,
                originating_task_id=context.source_task_id,
                source_kind="signal",
                signal_id=context.signal_id,
                outcome_id=None,
                snapshot_ref=context.snapshot_ref,
                snapshot_hash=context.snapshot_hash,
                stance=stance,
                quote_text=_QUOTE,
                quote_start=context.content.decode("utf-8").index(_QUOTE),
                quote_end=(
                    context.content.decode("utf-8").index(_QUOTE) + len(_QUOTE)
                ),
                reference_key="sha256:" + "a" * 64,
                created_at=now,
            )
        )
    return hypothesis_id, evidence_id




def _create_pending_task(
    session_factory: sessionmaker[Session],
    context: WorldMemoryContext,
    request: OperatorUpdateRequest,
    operator_id: str,
    *,
    initial_attempt_count: int = 0,
) -> UUID:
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
                status="pending",
                attempt_count=initial_attempt_count,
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
    return task_id

def test_operator_update_creates_low_hypothesis_and_verified_evidence(
    session_factory, snapshot_store, r8_control_group, request
):
    context = r8_control_group
    with session_factory() as session:
        experience_before = len(
            list(
                session.scalars(
                    select(TeamExperienceChunk).where(
                        TeamExperienceChunk.team_id == context.team_id
                    )
                )
            )
        )
    assert experience_before == 0
    expected_snapshot_digest = (
        "3a2402cdd06ea69a99d6cd7eb0bf258114f73ba8369e38b10e5d665641f4cee7"
    )
    assert context.snapshot_ref == f"snap://sha256/{expected_snapshot_digest}"
    assert context.snapshot_hash == f"sha256:{expected_snapshot_digest}"
    assert snapshot_store.read(context.snapshot_ref) == context.content
    hypothesis_id = uuid4()
    evidence_proposal = _quote_proposal(context, hypothesis_id)
    operator_request = OperatorUpdateRequest(
        thread_id=context.thread_id,
        idempotency_key=uuid4(),
        proposals=[
            HypothesisCreateProposal(
                kind="hypothesis_create",
                key="create-hypothesis",
                hypothesis_id=hypothesis_id,
                statement="Supply is increasing.",
            ),
            evidence_proposal,
        ],
    )
    operator_session_factory = session_factory
    if os.environ.get("WATCH_CG01_USE_APPLICATION_TEST_IDENTITY") == "1":
        operator_session_factory = request.getfixturevalue(
            "application_session_factory"
        )
    adapter = OperatorApplicationAdapter(operator_session_factory, snapshot_store)

    result = adapter.operator_update(_principal(context.team_id), operator_request)

    assert result.task_status == "done"
    assert result.committed_count == 2
    assert result.rejected_count == 0
    assert result.attempt_count == 1
    with session_factory() as session:
        hypothesis = session.get(Hypothesis, hypothesis_id)
        assert hypothesis is not None
        assert hypothesis.confidence == "low"
        assert hypothesis.status == "active"
        link = session.scalar(
            select(EvidenceLink).where(
                EvidenceLink.originating_task_id == result.task_id
            )
        )
        assert link is not None
        expected_evidence = evidence_proposal
        assert link.hypothesis_id == hypothesis_id
        assert link.source_kind == expected_evidence.source_kind == "signal"
        assert link.signal_id == expected_evidence.signal_id == context.signal_id
        assert link.snapshot_ref == context.snapshot_ref
        assert link.snapshot_hash == context.snapshot_hash
        assert link.stance == "supports"
        assert link.quote_text == expected_evidence.quote_text == _QUOTE
        assert link.quote_start == expected_evidence.quote_start
        assert link.quote_end == expected_evidence.quote_end
        assert (
            context.content[link.quote_start : link.quote_end].decode("utf-8")
            == link.quote_text
        )
        commit_event = session.scalar(
            select(Event).where(
                Event.task_id == result.task_id,
                Event.type == "operator_update_committed",
            )
        )
        assert commit_event is not None
        assert hypothesis.last_touched_at == commit_event.created_at
        assert session.scalar(
            select(Outcome.id).where(
                Outcome.recorded_by_task_id == result.task_id,
                Outcome.outcome_type == "task_execution",
            )
        ) is not None
        experience_after_commit = len(
            list(
                session.scalars(
                    select(TeamExperienceChunk).where(
                        TeamExperienceChunk.team_id == context.team_id
                    )
                )
            )
        )
        assert experience_after_commit == 0

    replay = adapter.operator_update(_principal(context.team_id), operator_request)
    assert replay.replayed
    assert replay.task_id == result.task_id
    assert replay.outcome_id == result.outcome_id
    with session_factory() as session:
        assert session.scalar(
            select(ConfidenceChange.id).where(
                ConfidenceChange.created_by_task_id == result.task_id
            )
        ) is None
        assert len(
            list(
                session.scalars(
                    select(EvidenceLink).where(
                        EvidenceLink.originating_task_id == result.task_id
                    )
                )
            )
        ) == 1
        assert list(
            session.scalars(
                select(TeamExperienceChunk).where(
                    TeamExperienceChunk.team_id == context.team_id
                )
            )
        ) == []
        request_events = list(
            session.scalars(
                select(Event).where(
                    Event.task_id == result.task_id,
                    Event.type == "operator_update_requested",
                )
            )
        )
        commit_events = list(
            session.scalars(
                select(Event).where(
                    Event.task_id == result.task_id,
                    Event.type == "operator_update_committed",
                )
            )
        )
        completion_events = list(
            session.scalars(
                select(Event).where(
                    Event.task_id == result.task_id,
                    Event.type == "task_completed",
                )
            )
        )
        outcome_ids = list(
            session.scalars(
                select(Outcome.id).where(
                    Outcome.recorded_by_task_id == result.task_id,
                    Outcome.outcome_type == "task_execution",
                )
            )
        )
        evidence_ids = list(
            session.scalars(
                select(EvidenceLink.id).where(
                    EvidenceLink.originating_task_id == result.task_id
                )
            )
        )
        confidence_change_ids = list(
            session.scalars(
                select(ConfidenceChange.id).where(
                    ConfidenceChange.created_by_task_id == result.task_id
                )
            )
        )
        experience_count = len(
            list(
                session.scalars(
                    select(TeamExperienceChunk).where(
                        TeamExperienceChunk.team_id == context.team_id
                    )
                )
            )
        )
        assert len(request_events) == 1
        assert len(commit_events) == 1
        assert len(completion_events) == 1
        assert len(outcome_ids) == 1
        assert len(evidence_ids) == 1
        assert len(confidence_change_ids) == 0
    print(
        "R8_IDENTITY_MANIFEST="
        + json.dumps(
            {
                "scenario": "CG-01",
                "identities": {
                    "team_id": str(context.team_id),
                    "team_policy_id": str(context.policy_id),
                    "preexisting_thread_id": str(context.thread_id),
                    "source_task_id": str(context.source_task_id),
                    "signal_id": str(context.signal_id),
                    "snapshot_ref": context.snapshot_ref,
                    "snapshot_hash": context.snapshot_hash,
                    "operator_request_idempotency_key": str(
                        operator_request.idempotency_key
                    ),
                    "operator_task_id": str(result.task_id),
                    "hypothesis_id": str(hypothesis_id),
                    "evidence_link_id": str(link.id),
                    "evidence_link": {
                        "source_kind": link.source_kind,
                        "signal_id": str(link.signal_id),
                        "snapshot_ref": link.snapshot_ref,
                        "snapshot_hash": link.snapshot_hash,
                        "quote_text": link.quote_text,
                        "quote_start": link.quote_start,
                        "quote_end": link.quote_end,
                    },
                    "outcome_id": str(result.outcome_id),
                    "request_event_ids": [str(event.id) for event in request_events],
                    "commit_event_ids": [str(event.id) for event in commit_events],
                    "completion_event_ids": [
                        str(event.id) for event in completion_events
                    ],
                    "durable_outcome_ids": [str(value) for value in outcome_ids],
                },
                "observations": {
                    "first_result_status": result.task_status,
                    "first_result_committed_count": result.committed_count,
                    "rejected_count": result.rejected_count,
                    "attempt_count": result.attempt_count,
                    "replay": replay.replayed,
                    "replay_task_id": str(replay.task_id),
                    "replay_outcome_id": str(replay.outcome_id),
                    "request_event_count": len(request_events),
                    "commit_event_count": len(commit_events),
                    "completion_event_count": len(completion_events),
                    "evidence_link_count": len(evidence_ids),
                    "confidence_change_count": len(confidence_change_ids),
                    "team_experience_before": experience_before,
                    "team_experience_after_commit": experience_after_commit,
                    "team_experience_after_replay": experience_count,
                },
            },
            sort_keys=True,
        )
    )



def test_created_hypothesis_can_change_confidence_before_creator_finalizes(
    session_factory, snapshot_store, world_memory_context, monkeypatch
):
    context = world_memory_context
    hypothesis_id = uuid4()
    first_request = OperatorUpdateRequest(
        thread_id=context.thread_id,
        idempotency_key=uuid4(),
        proposals=[
            HypothesisCreateProposal(
                kind="hypothesis_create",
                key="create-hypothesis",
                hypothesis_id=hypothesis_id,
                statement="Supply is increasing.",
            ),
            _quote_proposal(
                context, hypothesis_id, key="initial-supporting-evidence"
            ),
        ],
    )
    first_task_id = task_id_for_request(
        context.team_id, first_request.idempotency_key
    )
    adapter = OperatorApplicationAdapter(session_factory, snapshot_store)
    original_finalize = TaskRuntime.finalize
    interleaved = False
    second_result = None

    def finalize_after_concurrent_update(runtime, observation):
        nonlocal interleaved, second_result
        if observation.task_id == first_task_id and not interleaved:
            interleaved = True
            with session_factory() as session:
                evidence = session.scalar(
                    select(EvidenceLink).where(
                        EvidenceLink.originating_task_id == first_task_id
                    )
                )
                assert evidence is not None
                evidence_id = evidence.id
            second_request = OperatorUpdateRequest(
                thread_id=context.thread_id,
                idempotency_key=uuid4(),
                proposals=[
                    ConfidenceChangeProposal(
                        kind="confidence_change",
                        key="raise-confidence",
                        hypothesis_id=hypothesis_id,
                        evidence_link_id=evidence_id,
                        to_confidence="moderate",
                    )
                ],
            )
            second_result = adapter.operator_update(
                _principal(context.team_id), second_request
            )
            assert second_result.task_status == "done"
        return original_finalize(runtime, observation)

    monkeypatch.setattr(TaskRuntime, "finalize", finalize_after_concurrent_update)
    first_result = adapter.operator_update(
        _principal(context.team_id), first_request
    )

    assert interleaved
    assert second_result is not None
    assert first_result.task_status == "done"
    with session_factory() as session:
        hypothesis = session.get(Hypothesis, hypothesis_id)
        assert hypothesis is not None and hypothesis.confidence == "moderate"
        created = session.scalar(
            select(Event).where(
                Event.task_id == first_task_id,
                Event.type == "hypothesis_created",
            )
        )
        assert created is not None
        assert created.payload["confidence"] == "low"
        creator_task = session.get(Task, first_task_id)
        updater_task = session.get(Task, second_result.task_id)
        assert creator_task is not None and creator_task.status == "done"
        assert updater_task is not None and updater_task.status == "done"


def test_invalid_quote_is_rejected_without_discarding_valid_proposal(
    session_factory, snapshot_store, world_memory_context
):
    context = world_memory_context
    hypothesis_id = uuid4()
    request = OperatorUpdateRequest(
        thread_id=context.thread_id,
        idempotency_key=uuid4(),
        proposals=[
            HypothesisCreateProposal(
                kind="hypothesis_create",
                key="create-hypothesis",
                hypothesis_id=hypothesis_id,
                statement="Supply is increasing.",
            ),
            _quote_proposal(
                context, hypothesis_id, key="bad-evidence", quote="fabricated quote"
            ),
        ],
    )

    result = OperatorApplicationAdapter(
        session_factory, snapshot_store
    ).operator_update(_principal(context.team_id), request)

    assert result.task_status == "done"
    assert result.committed_count == 1
    assert result.rejected_count == 1
    with session_factory() as session:
        hypothesis = session.get(Hypothesis, hypothesis_id)
        assert hypothesis is not None and hypothesis.confidence == "low"
        assert session.scalar(
            select(EvidenceLink.id).where(
                EvidenceLink.originating_task_id == result.task_id
            )
        ) is None
        rejection = session.scalar(
            select(Event).where(
                Event.task_id == result.task_id,
                Event.type == "proposal_rejected",
            )
        )
        assert rejection is not None
        assert rejection.payload["reason"] == "quote_text_offset_mismatch"


def test_all_invalid_proposals_fail_task_and_write_no_business_state(
    session_factory, snapshot_store, world_memory_context
):
    context = world_memory_context
    hypothesis_id = uuid4()
    request = OperatorUpdateRequest(
        thread_id=context.thread_id,
        idempotency_key=uuid4(),
        proposals=[
            HypothesisCreateProposal(
                kind="hypothesis_create",
                key="elevated-initial-confidence",
                hypothesis_id=hypothesis_id,
                statement="Unsupported high-confidence claim.",
                confidence="high",
            )
        ],
    )

    result = OperatorApplicationAdapter(
        session_factory, snapshot_store
    ).operator_update(_principal(context.team_id), request)

    assert result.task_status == "failed"
    assert result.committed_count == 0
    assert result.rejected_count == 1
    with session_factory() as session:
        assert session.get(Hypothesis, hypothesis_id) is None
        assert session.scalar(
            select(Event.id).where(
                Event.task_id == result.task_id,
                Event.type == "operator_update_rejected",
            )
        ) is not None
        assert session.scalar(
            select(Outcome.id).where(
                Outcome.recorded_by_task_id == result.task_id,
                Outcome.outcome_type == "task_execution",
            )
        ) is not None


def test_mentions_evidence_cannot_anchor_confidence_change(
    session_factory, snapshot_store, world_memory_context
):
    context = world_memory_context
    hypothesis_id, evidence_id = _seed_hypothesis_and_evidence(
        session_factory, context, stance="mentions"
    )
    request = OperatorUpdateRequest(
        thread_id=context.thread_id,
        idempotency_key=uuid4(),
        proposals=[
            ConfidenceChangeProposal(
                kind="confidence_change",
                key="mentions-cause",
                hypothesis_id=hypothesis_id,
                evidence_link_id=evidence_id,
                to_confidence="moderate",
            )
        ],
    )

    result = OperatorApplicationAdapter(
        session_factory, snapshot_store
    ).operator_update(_principal(context.team_id), request)

    assert result.task_status == "failed"
    with session_factory() as session:
        hypothesis = session.get(Hypothesis, hypothesis_id)
        assert hypothesis is not None and hypothesis.confidence == "low"
        assert session.scalar(
            select(ConfidenceChange.id).where(
                ConfidenceChange.created_by_task_id == result.task_id
            )
        ) is None
        rejection = session.scalar(
            select(Event).where(
                Event.task_id == result.task_id,
                Event.type == "proposal_rejected",
            )
        )
        assert rejection is not None
        assert rejection.payload["reason"] == (
            "mentions_evidence_cannot_change_confidence"
        )


def test_later_confidence_change_uses_one_valid_evidence_cause(
    session_factory, snapshot_store, world_memory_context
):
    context = world_memory_context
    hypothesis_id, evidence_id = _seed_hypothesis_and_evidence(
        session_factory, context, stance="supports"
    )
    with session_factory() as session:
        existing_hypothesis = session.get(Hypothesis, hypothesis_id)
        assert existing_hypothesis is not None
        original_touch = existing_hypothesis.last_touched_at
    request = OperatorUpdateRequest(
        thread_id=context.thread_id,
        idempotency_key=uuid4(),
        proposals=[
            ConfidenceChangeProposal(
                kind="confidence_change",
                key="supported-confidence-change",
                hypothesis_id=hypothesis_id,
                evidence_link_id=evidence_id,
                to_confidence="moderate",
            )
        ],
    )

    result = OperatorApplicationAdapter(
        session_factory, snapshot_store
    ).operator_update(_principal(context.team_id), request)

    assert result.task_status == "done"
    with session_factory() as session:
        hypothesis = session.get(Hypothesis, hypothesis_id)
        change = session.scalar(
            select(ConfidenceChange).where(
                ConfidenceChange.created_by_task_id == result.task_id
            )
        )
        assert hypothesis is not None and hypothesis.confidence == "moderate"
        assert change is not None
        assert change.from_confidence == "low"
        assert change.to_confidence == "moderate"
        assert change.cause_kind == "evidence"
        assert change.evidence_link_id == evidence_id
        assert hypothesis.last_touched_at == original_touch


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
            "low",
            "challenges",
            "high",
            "challenges_evidence_cannot_raise_confidence",
        ),
        (
            "moderate",
            "challenges",
            "high",
            "challenges_evidence_cannot_raise_confidence",
        ),
        (
            "high",
            "supports",
            "moderate",
            "supports_evidence_cannot_lower_confidence",
        ),
        (
            "moderate",
            "supports",
            "low",
            "supports_evidence_cannot_lower_confidence",
        ),
        (
            "high",
            "supports",
            "low",
            "supports_evidence_cannot_lower_confidence",
        ),
    ],
)
def test_confidence_change_rejects_evidence_polarity_mismatch(
    session_factory: sessionmaker[Session],
    snapshot_store: SnapshotStore,
    world_memory_context: WorldMemoryContext,
    initial_confidence: str,
    stance: str,
    to_confidence: str,
    expected_reason: str,
) -> None:
    context = world_memory_context
    hypothesis_id, evidence_id = _seed_hypothesis_and_evidence(
        session_factory,
        context,
        stance=stance,
        confidence=initial_confidence,
    )
    with session_factory() as session:
        revision_before = session.scalar(
            select(Team.world_memory_revision).where(Team.id == context.team_id)
        )
    request = OperatorUpdateRequest(
        thread_id=context.thread_id,
        idempotency_key=uuid4(),
        proposals=[
            ConfidenceChangeProposal(
                kind="confidence_change",
                key="wrong-confidence-polarity",
                hypothesis_id=hypothesis_id,
                evidence_link_id=evidence_id,
                to_confidence=to_confidence,
            )
        ],
    )

    result = OperatorApplicationAdapter(
        session_factory, snapshot_store
    ).operator_update(_principal(context.team_id), request)

    assert result.task_status == "failed"
    with session_factory() as session:
        task = session.get(Task, result.task_id)
        hypothesis = session.get(Hypothesis, hypothesis_id)
        rejection = session.scalar(
            select(Event).where(
                Event.task_id == result.task_id,
                Event.type == "proposal_rejected",
            )
        )
        assert task is not None and task.status == "failed"
        assert hypothesis is not None
        assert hypothesis.confidence == initial_confidence
        assert rejection is not None
        assert rejection.payload["reason"] == expected_reason
        assert session.scalar(
            select(ConfidenceChange.id).where(
                ConfidenceChange.created_by_task_id == result.task_id
            )
        ) is None
        assert session.scalar(
            select(Team.world_memory_revision).where(Team.id == context.team_id)
        ) == revision_before


def test_confidence_change_allows_valid_two_band_polarity_jumps(
    session_factory: sessionmaker[Session],
    snapshot_store: SnapshotStore,
    world_memory_context: WorldMemoryContext,
) -> None:
    context = world_memory_context
    supporting_id, supporting_evidence_id = _seed_hypothesis_and_evidence(
        session_factory, context, stance="supports", confidence="low"
    )
    challenging_id, challenging_evidence_id = _seed_hypothesis_and_evidence(
        session_factory, context, stance="challenges", confidence="high"
    )
    request = OperatorUpdateRequest(
        thread_id=context.thread_id,
        idempotency_key=uuid4(),
        proposals=[
            ConfidenceChangeProposal(
                kind="confidence_change",
                key="supports-two-band-increase",
                hypothesis_id=supporting_id,
                evidence_link_id=supporting_evidence_id,
                to_confidence="high",
            ),
            ConfidenceChangeProposal(
                kind="confidence_change",
                key="challenges-two-band-decrease",
                hypothesis_id=challenging_id,
                evidence_link_id=challenging_evidence_id,
                to_confidence="low",
            ),
        ],
    )

    result = OperatorApplicationAdapter(
        session_factory, snapshot_store
    ).operator_update(_principal(context.team_id), request)

    assert result.task_status == "done"
    assert result.committed_count == 2
    assert result.rejected_count == 0
    with session_factory() as session:
        supporting = session.get(Hypothesis, supporting_id)
        challenging = session.get(Hypothesis, challenging_id)
        changes = list(
            session.scalars(
                select(ConfidenceChange).where(
                    ConfidenceChange.created_by_task_id == result.task_id
                )
            )
        )
        assert supporting is not None and supporting.confidence == "high"
        assert challenging is not None and challenging.confidence == "low"
        assert {
            (change.from_confidence, change.to_confidence) for change in changes
        } == {("low", "high"), ("high", "low")}


def test_confidence_change_partial_batch_keeps_current_band_after_rejection(
    session_factory: sessionmaker[Session],
    snapshot_store: SnapshotStore,
    world_memory_context: WorldMemoryContext,
) -> None:
    context = world_memory_context
    hypothesis_id, evidence_id = _seed_hypothesis_and_evidence(
        session_factory, context, stance="supports", confidence="low"
    )
    request = OperatorUpdateRequest(
        thread_id=context.thread_id,
        idempotency_key=uuid4(),
        proposals=[
            ConfidenceChangeProposal(
                kind="confidence_change",
                key="first-step",
                hypothesis_id=hypothesis_id,
                evidence_link_id=evidence_id,
                to_confidence="moderate",
            ),
            ConfidenceChangeProposal(
                kind="confidence_change",
                key="rejected-reverse-step",
                hypothesis_id=hypothesis_id,
                evidence_link_id=evidence_id,
                to_confidence="low",
            ),
            ConfidenceChangeProposal(
                kind="confidence_change",
                key="final-step",
                hypothesis_id=hypothesis_id,
                evidence_link_id=evidence_id,
                to_confidence="high",
            ),
        ],
    )

    result = OperatorApplicationAdapter(
        session_factory, snapshot_store
    ).operator_update(_principal(context.team_id), request)

    assert result.task_status == "done"
    assert result.committed_count == 2
    assert result.rejected_count == 1
    with session_factory() as session:
        hypothesis = session.get(Hypothesis, hypothesis_id)
        changes = list(
            session.scalars(
                select(ConfidenceChange).where(
                    ConfidenceChange.created_by_task_id == result.task_id
                )
            )
        )
        rejection = session.scalar(
            select(Event).where(
                Event.task_id == result.task_id,
                Event.type == "proposal_rejected",
            )
        )
        assert hypothesis is not None and hypothesis.confidence == "high"
        assert {
            (item.from_confidence, item.to_confidence) for item in changes
        } == {("low", "moderate"), ("moderate", "high")}
        assert rejection is not None
        assert rejection.payload["proposal_key"] == "rejected-reverse-step"
        assert rejection.payload["reason"] == (
            "supports_evidence_cannot_lower_confidence"
        )


def test_confidence_change_same_band_rejection_precedes_polarity_validation(
    session_factory: sessionmaker[Session],
    snapshot_store: SnapshotStore,
    world_memory_context: WorldMemoryContext,
) -> None:
    context = world_memory_context
    hypothesis_id, evidence_id = _seed_hypothesis_and_evidence(
        session_factory, context, stance="challenges", confidence="low"
    )
    request = OperatorUpdateRequest(
        thread_id=context.thread_id,
        idempotency_key=uuid4(),
        proposals=[
            ConfidenceChangeProposal(
                kind="confidence_change",
                key="same-band-challenge",
                hypothesis_id=hypothesis_id,
                evidence_link_id=evidence_id,
                to_confidence="low",
            )
        ],
    )

    result = OperatorApplicationAdapter(
        session_factory, snapshot_store
    ).operator_update(_principal(context.team_id), request)

    assert result.task_status == "failed"
    with session_factory() as session:
        rejection = session.scalar(
            select(Event).where(
                Event.task_id == result.task_id,
                Event.type == "proposal_rejected",
            )
        )
        assert rejection is not None
        assert rejection.payload["reason"] == "confidence_change_must_change_band"


def test_operator_terminal_validator_rejects_tampered_confidence_polarity(
    session_factory: sessionmaker[Session],
    snapshot_store: SnapshotStore,
    world_memory_context: WorldMemoryContext,
) -> None:
    context = world_memory_context
    hypothesis_id, evidence_id = _seed_hypothesis_and_evidence(
        session_factory, context, stance="supports", confidence="low"
    )
    request = OperatorUpdateRequest(
        thread_id=context.thread_id,
        idempotency_key=uuid4(),
        proposals=[
            ConfidenceChangeProposal(
                kind="confidence_change",
                key="valid-supporting-step",
                hypothesis_id=hypothesis_id,
                evidence_link_id=evidence_id,
                to_confidence="moderate",
            )
        ],
    )
    result = OperatorApplicationAdapter(
        session_factory, snapshot_store
    ).operator_update(_principal(context.team_id), request)
    assert result.task_status == "done"
    with session_factory() as session:
        marker = session.scalar(
            select(Event).where(
                Event.task_id == result.task_id,
                Event.type == "operator_update_committed",
            )
        )
        assert marker is not None
        observed_at = marker.created_at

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

    observation = TerminalObservation(
        task_id=result.task_id,
        attempt=1,
        result_category="success_operator_update_committed",
        observed_at=observed_at,
    )
    with session_factory() as session:
        task = session.get(Task, result.task_id)
        assert task is not None and task.status == "done"
        with pytest.raises(
            WorldMemoryError,
            match="operator_update_confidence_cause_invalid",
        ):
            validate_operator_update_terminal(
                session, task, observation, allow_completed=True
            )


def test_hypothesis_supersession_requires_successor_and_reason(
    session_factory, snapshot_store, world_memory_context
):
    context = world_memory_context
    target_id, successor_id = uuid4(), uuid4()
    now = datetime.now(timezone.utc)
    with session_factory.begin() as session:
        session.add_all(
            [
                Hypothesis(
                    id=target_id,
                    team_id=context.team_id,
                    thread_id=context.thread_id,
                    statement="Earlier explanation.",
                    status="active",
                    confidence="low",
                    created_at=now,
                    last_touched_at=now,
                ),
                Hypothesis(
                    id=successor_id,
                    team_id=context.team_id,
                    thread_id=context.thread_id,
                    statement="Surviving explanation.",
                    status="active",
                    confidence="low",
                    created_at=now,
                    last_touched_at=now,
                ),
            ]
        )
    request = OperatorUpdateRequest(
        thread_id=context.thread_id,
        idempotency_key=uuid4(),
        proposals=[
            HypothesisTransitionProposal(
                kind="hypothesis_transition",
                key="supersede-earlier",
                hypothesis_id=target_id,
                action="supersede",
                successor_hypothesis_id=successor_id,
                reason="The successor explains the same observations more completely.",
            )
        ],
    )

    adapter = OperatorApplicationAdapter(session_factory, snapshot_store)
    result = adapter.operator_update(_principal(context.team_id), request)

    assert result.task_status == "done"
    replay = adapter.operator_update(_principal(context.team_id), request)
    assert replay.replayed
    with session_factory() as session:
        target = session.get(Hypothesis, target_id)
        successor = session.get(Hypothesis, successor_id)
        event = session.scalar(
            select(Event).where(
                Event.task_id == result.task_id,
                Event.type == "hypothesis_superseded",
            )
        )
        assert target is not None and target.status == "superseded"
        assert successor is not None and successor.status == "active"
        assert event is not None
        assert event.payload["successor_hypothesis_id"] == str(successor_id)
        assert len(
            list(
                session.scalars(
                    select(Event).where(
                        Event.task_id == result.task_id,
                        Event.type == "hypothesis_superseded",
                    )
                )
            )
        ) == 1



def test_supersession_rejects_successor_from_another_thread(
    session_factory, snapshot_store, world_memory_context
):
    context = world_memory_context
    target_id, successor_id, other_thread_id = uuid4(), uuid4(), uuid4()
    now = datetime.now(timezone.utc)
    with session_factory.begin() as session:
        session.add(
            Thread(
                id=other_thread_id,
                team_id=context.team_id,
                domain="world_memory_test",
                title="Different thread",
                status="active",
            )
        )
        session.flush()
        session.add_all(
            [
                Hypothesis(
                    id=target_id,
                    team_id=context.team_id,
                    thread_id=context.thread_id,
                    statement="Target explanation.",
                    status="active",
                    confidence="low",
                    created_at=now,
                    last_touched_at=now,
                ),
                Hypothesis(
                    id=successor_id,
                    team_id=context.team_id,
                    thread_id=other_thread_id,
                    statement="Foreign successor.",
                    status="active",
                    confidence="low",
                    created_at=now,
                    last_touched_at=now,
                ),
            ]
        )
    request = OperatorUpdateRequest(
        thread_id=context.thread_id,
        idempotency_key=uuid4(),
        proposals=[
            HypothesisTransitionProposal(
                kind="hypothesis_transition",
                key="cross-thread-supersession",
                hypothesis_id=target_id,
                action="supersede",
                successor_hypothesis_id=successor_id,
                reason="The proposed successor is from another thread.",
            )
        ],
    )

    result = OperatorApplicationAdapter(
        session_factory, snapshot_store
    ).operator_update(_principal(context.team_id), request)

    assert result.task_status == "failed"
    with session_factory() as session:
        target = session.get(Hypothesis, target_id)
        successor = session.get(Hypothesis, successor_id)
        assert target is not None and target.status == "active"
        assert successor is not None and successor.status == "active"
        assert session.scalar(
            select(Event.id).where(
                Event.task_id == result.task_id,
                Event.type == "hypothesis_superseded",
            )
        ) is None
        rejection = session.scalar(
            select(Event).where(
                Event.task_id == result.task_id,
                Event.type == "proposal_rejected",
            )
        )
        assert rejection is not None
        assert rejection.payload["reason"] == (
            "hypothesis_successor_not_in_task_thread"
        )


def test_concurrent_operator_updates_serialize_competing_transitions(
    session_factory, snapshot_store, world_memory_context
):
    context = world_memory_context
    hypothesis_id, _ = _seed_hypothesis_and_evidence(session_factory, context)
    operator_id = canonical_operator_identity(
        "https://host.example/identity", "operator-rw2"
    )
    requests = [
        OperatorUpdateRequest(
            thread_id=context.thread_id,
            idempotency_key=uuid4(),
            proposals=[
                HypothesisTransitionProposal(
                    kind="hypothesis_transition",
                    key=f"reject-{index}",
                    hypothesis_id=hypothesis_id,
                    action="reject",
                    reason=f"Operator review {index}.",
                )
            ],
        )
        for index in range(2)
    ]
    task_ids: list[UUID] = []
    for request in requests:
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
                    status="pending",
                    attempt_count=0,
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
        TaskRuntime(session_factory, snapshot_store).admit(task_id)
        task_ids.append(task_id)

    barrier = Barrier(2)

    def commit_one(index: int):
        barrier.wait(timeout=10)
        return WorldMemoryCommitService(
            session_factory, snapshot_store
        ).commit(task_ids[index], 1, operator_id)

    with ThreadPoolExecutor(max_workers=2) as executor:
        results = list(executor.map(commit_one, range(2)))

    assert sorted(result.status for result in results) == ["committed", "rejected"]
    runtime = TaskRuntime(session_factory, snapshot_store)
    for task_id, result in zip(task_ids, results, strict=True):
        runtime.finalize(
            TerminalObservation(
                task_id=task_id,
                attempt=1,
                result_category=(
                    "success_operator_update_committed"
                    if result.status == "committed"
                    else "terminal_failure"
                ),
                observed_at=result.committed_at,
                failure_reason=(
                    None
                    if result.status == "committed"
                    else "all_operator_update_proposals_rejected"
                ),
            )
        )
    with session_factory() as session:
        target = session.get(Hypothesis, hypothesis_id)
        assert target is not None and target.status == "rejected"
        transitions = list(
            session.scalars(
                select(Event).where(
                    Event.task_id.in_(task_ids),
                    Event.type == "hypothesis_rejected",
                )
            )
        )
        rejections = list(
            session.scalars(
                select(Event).where(
                    Event.task_id.in_(task_ids),
                    Event.type == "proposal_rejected",
                )
            )
        )
        assert len(transitions) == 1
        assert len(rejections) == 1


def test_competing_hypotheses_can_coexist_without_implicit_demotion(
    session_factory, snapshot_store, world_memory_context
):
    context = world_memory_context
    first_id, second_id = uuid4(), uuid4()
    request = OperatorUpdateRequest(
        thread_id=context.thread_id,
        idempotency_key=uuid4(),
        proposals=[
            HypothesisCreateProposal(
                kind="hypothesis_create",
                key="rival-a",
                hypothesis_id=first_id,
                statement="Supply growth is temporary.",
            ),
            HypothesisCreateProposal(
                kind="hypothesis_create",
                key="rival-b",
                hypothesis_id=second_id,
                statement="Supply growth is structural.",
            ),
        ],
    )
    result = OperatorApplicationAdapter(
        session_factory, snapshot_store
    ).operator_update(_principal(context.team_id), request)

    assert result.task_status == "done"
    with session_factory() as session:
        first = session.get(Hypothesis, first_id)
        second = session.get(Hypothesis, second_id)
        assert first is not None and first.status == "active"
        assert second is not None and second.status == "active"


def test_hypothesis_from_another_thread_is_rejected(
    session_factory, snapshot_store, world_memory_context
):
    context = world_memory_context
    other_thread_id, hypothesis_id = uuid4(), uuid4()
    now = datetime.now(timezone.utc)
    with session_factory.begin() as session:
        session.add(
            Thread(
                id=other_thread_id,
                team_id=context.team_id,
                domain="world_memory_test",
                title="Unrelated thread",
                status="active",
            )
        )
        session.flush()
        session.add(
            Hypothesis(
                id=hypothesis_id,
                team_id=context.team_id,
                thread_id=other_thread_id,
                statement="An unrelated claim.",
                status="active",
                confidence="low",
                created_at=now,
                last_touched_at=now,
            )
        )
    request = OperatorUpdateRequest(
        thread_id=context.thread_id,
        idempotency_key=uuid4(),
        proposals=[_quote_proposal(context, hypothesis_id)],
    )

    result = OperatorApplicationAdapter(
        session_factory, snapshot_store
    ).operator_update(_principal(context.team_id), request)

    assert result.task_status == "failed"
    with session_factory() as session:
        assert session.scalar(
            select(EvidenceLink.id).where(
                EvidenceLink.originating_task_id == result.task_id
            )
        ) is None
        rejection = session.scalar(
            select(Event).where(
                Event.task_id == result.task_id,
                Event.type == "proposal_rejected",
            )
        )
        assert rejection is not None
        assert rejection.payload["reason"] == (
            "evidence_hypothesis_not_in_task_thread"
        )


def test_host_grant_is_team_and_action_scoped(
    session_factory, snapshot_store, world_memory_context
):
    context = world_memory_context
    request = OperatorUpdateRequest(
        thread_id=context.thread_id,
        idempotency_key=uuid4(),
        proposals=[
            HypothesisCreateProposal(
                kind="hypothesis_create",
                key="create",
                hypothesis_id=uuid4(),
                statement="A claim.",
            )
        ],
    )
    wrong_principal = TrustedOperatorPrincipal(
        issuer="https://host.example/identity",
        subject="operator-rw2",
        grants=frozenset(
            {OperatorGrant(context.team_id, "approve_learning_change")}
        ),
    )

    with pytest.raises(OperatorNotAuthorized):
        OperatorApplicationAdapter(
            session_factory, snapshot_store
        ).operator_update(wrong_principal, request)
    with session_factory() as session:
        assert session.scalar(
            select(Task.id).where(Task.task_type == "operator_update")
        ) is None


def test_reusing_idempotency_key_with_different_request_is_rejected(
    session_factory, snapshot_store, world_memory_context
):
    context = world_memory_context
    key = uuid4()
    first = OperatorUpdateRequest(
        thread_id=context.thread_id,
        idempotency_key=key,
        proposals=[
            HypothesisCreateProposal(
                kind="hypothesis_create",
                key="create",
                hypothesis_id=uuid4(),
                statement="First request.",
            )
        ],
    )
    adapter = OperatorApplicationAdapter(session_factory, snapshot_store)
    result = adapter.operator_update(_principal(context.team_id), first)
    second = OperatorUpdateRequest(
        thread_id=context.thread_id,
        idempotency_key=key,
        proposals=[
            HypothesisCreateProposal(
                kind="hypothesis_create",
                key="create",
                hypothesis_id=uuid4(),
                statement="Different request.",
            )
        ],
    )

    with pytest.raises(OperatorTaskRequestConflict):
        adapter.operator_update(_principal(context.team_id), second)
    with session_factory() as session:
        assert len(
            list(
                session.scalars(
                    select(Hypothesis).where(Hypothesis.team_id == context.team_id)
                )
            )
        ) == 1
    assert result.task_status == "done"


def test_database_failure_rolls_back_the_entire_valid_proposal_set(
    session_factory, snapshot_store, world_memory_context
):
    context = world_memory_context
    hypothesis_id = uuid4()
    request = OperatorUpdateRequest(
        thread_id=context.thread_id,
        idempotency_key=uuid4(),
        proposals=[
            HypothesisCreateProposal(
                kind="hypothesis_create",
                key="create",
                hypothesis_id=hypothesis_id,
                statement="Atomicity fixture.",
            ),
            _quote_proposal(context, hypothesis_id),
        ],
    )

    def fail_when_hypothesis_is_flushed(session, flush_context, instances):
        if any(isinstance(item, Hypothesis) for item in session.new):
            raise RuntimeError("injected_world_memory_commit_failure")

    sqlalchemy_event.listen(Session, "before_flush", fail_when_hypothesis_is_flushed)
    try:
        with pytest.raises(
            RuntimeError, match="injected_world_memory_commit_failure"
        ):
            OperatorApplicationAdapter(
                session_factory, snapshot_store
            ).operator_update(_principal(context.team_id), request)
    finally:
        sqlalchemy_event.remove(
            Session, "before_flush", fail_when_hypothesis_is_flushed
        )

    task_id = task_id_for_request(context.team_id, request.idempotency_key)
    with session_factory() as session:
        task = session.get(Task, task_id)
        assert task is not None and task.status == "running"
        assert session.get(Hypothesis, hypothesis_id) is None
        assert session.scalar(
            select(EvidenceLink.id).where(
                EvidenceLink.originating_task_id == task_id
            )
        ) is None
        assert session.scalar(
            select(Event.id).where(
                Event.task_id == task_id,
                Event.type.in_(
                    (
                        "hypothesis_created",
                        "evidence_link_added",
                        "proposal_rejected",
                        "operator_update_committed",
                        "operator_update_rejected",
                    )
                ),
            )
        ) is None


def test_committed_operator_update_is_recovered_without_replaying_writes(
    session_factory, snapshot_store, world_memory_context
):
    context = world_memory_context
    hypothesis_id = uuid4()
    request = OperatorUpdateRequest(
        thread_id=context.thread_id,
        idempotency_key=uuid4(),
        proposals=[
            HypothesisCreateProposal(
                kind="hypothesis_create",
                key="create",
                hypothesis_id=hypothesis_id,
                statement="Recover after durable commit.",
            )
        ],
    )
    operator_id = canonical_operator_identity(
        "https://host.example/identity", "operator-rw2"
    )
    task_id = _create_pending_task(
        session_factory, context, request, operator_id
    )
    runtime = TaskRuntime(session_factory, snapshot_store)
    runtime.admit(task_id)
    WorldMemoryCommitService(
        session_factory, snapshot_store
    ).commit(task_id, 1, operator_id)
    with session_factory() as session:
        started = session.scalar(
            select(Event.created_at).where(
                Event.task_id == task_id,
                Event.type == "task_started",
            )
        )
    assert started is not None

    recovery = runtime._recover_candidate(
        SimpleNamespace(task_id=task_id, attempt=1),
        started + timedelta(seconds=61),
    )

    assert recovery == "completed"
    with session_factory() as session:
        task = session.get(Task, task_id)
        assert task is not None and task.status == "done"
        assert session.scalar(
            select(Hypothesis.id).where(Hypothesis.id == hypothesis_id)
        ) == hypothesis_id
        assert len(
            list(
                session.scalars(
                    select(Event).where(
                        Event.task_id == task_id,
                        Event.type == "hypothesis_created",
                    )
                )
            )
        ) == 1


def test_exhausted_interrupted_operator_update_fails_with_attributed_rejections(
    session_factory, snapshot_store, world_memory_context
):
    context = world_memory_context
    hypothesis_id = uuid4()
    request = OperatorUpdateRequest(
        thread_id=context.thread_id,
        idempotency_key=uuid4(),
        proposals=[
            HypothesisCreateProposal(
                kind="hypothesis_create",
                key="create",
                hypothesis_id=hypothesis_id,
                statement="Never committed.",
            )
        ],
    )
    operator_id = canonical_operator_identity(
        "https://host.example/identity", "operator-rw2"
    )
    task_id = _create_pending_task(
        session_factory,
        context,
        request,
        operator_id,
        initial_attempt_count=2,
    )
    runtime = TaskRuntime(session_factory, snapshot_store)
    runtime.admit(task_id)
    with session_factory() as session:
        started = session.scalar(
            select(Event.created_at).where(
                Event.task_id == task_id,
                Event.type == "task_started",
            )
        )
    assert started is not None

    recovery = runtime._recover_candidate(
        SimpleNamespace(task_id=task_id, attempt=3),
        started + timedelta(seconds=61),
    )

    assert recovery == "failed"
    with session_factory() as session:
        task = session.get(Task, task_id)
        assert task is not None and task.status == "failed"
        assert session.get(Hypothesis, hypothesis_id) is None
        rejection = session.scalar(
            select(Event).where(
                Event.task_id == task_id,
                Event.type == "operator_update_rejected",
            )
        )
        assert rejection is not None
        assert rejection.payload["failure_reason"] == "interrupted_execution"
        proposal_rejection = session.scalar(
            select(Event).where(
                Event.task_id == task_id,
                Event.type == "proposal_rejected",
            )
        )
        assert proposal_rejection is not None
        assert proposal_rejection.payload["reason"] == "interrupted_execution"


def test_cross_team_hypothesis_signal_and_snapshot_references_fail_closed(
    session_factory, snapshot_store, world_memory_context
):
    context = world_memory_context
    hypothesis_id, _ = _seed_hypothesis_and_evidence(session_factory, context)
    other_team_id, other_thread_id, foreign_hypothesis_id, foreign_signal_id = (
        uuid4() for _ in range(4)
    )
    now = datetime.now(timezone.utc)
    foreign_domain = f"foreign_{other_team_id.hex}"
    with session_factory.begin() as session:
        session.add(
            Team(
                id=other_team_id,
                domain=foreign_domain,
                status="active",
            )
        )
        session.flush()
        session.add(
            Thread(
                id=other_thread_id,
                team_id=other_team_id,
                domain=foreign_domain,
                title="Foreign thread",
                status="active",
            )
        )
        session.flush()
        session.add(
            Hypothesis(
                id=foreign_hypothesis_id,
                team_id=other_team_id,
                thread_id=other_thread_id,
                statement="Foreign Team hypothesis.",
                status="active",
                confidence="low",
                created_at=now,
                last_touched_at=now,
            )
        )
        session.add(
            Signal(
                id=foreign_signal_id,
                domain=foreign_domain,
                source_type="fixture",
                origin_url=f"https://example.test/{foreign_signal_id}",
                fetched_at=now,
                content_hash=context.snapshot_hash,
                snapshot_ref=context.snapshot_ref,
            )
        )
    foreign_snapshot_ref, foreign_snapshot_hash = snapshot_store.put(
        b"Foreign snapshot content."
    )
    request = OperatorUpdateRequest(
        thread_id=context.thread_id,
        idempotency_key=uuid4(),
        proposals=[
            _quote_proposal(
                context,
                foreign_hypothesis_id,
                key="foreign-hypothesis",
            ),
            _quote_proposal(
                context,
                hypothesis_id,
                key="foreign-signal",
                signal_id=foreign_signal_id,
            ),
            _quote_proposal(
                context,
                hypothesis_id,
                key="foreign-snapshot",
                snapshot_ref=foreign_snapshot_ref,
                snapshot_hash=foreign_snapshot_hash,
            ),
            _quote_proposal(
                context,
                hypothesis_id,
                key="foreign-snapshot-hash",
                snapshot_ref=context.snapshot_ref,
                snapshot_hash="sha256:" + "f" * 64,
            ),
        ],
    )

    try:
        result = OperatorApplicationAdapter(
            session_factory, snapshot_store
        ).operator_update(_principal(context.team_id), request)
        assert result.task_status == "failed"
        with session_factory() as session:
            assert session.scalar(
                select(EvidenceLink.id).where(
                    EvidenceLink.originating_task_id == result.task_id
                )
            ) is None
            reasons = {
                event.payload["proposal_key"]: event.payload["reason"]
                for event in session.scalars(
                    select(Event).where(
                        Event.task_id == result.task_id,
                        Event.type == "proposal_rejected",
                    )
                )
            }
            assert reasons == {
                "foreign-hypothesis": "evidence_hypothesis_not_owned_by_task_thread",
                "foreign-signal": "evidence_signal_team_domain_mismatch",
                "foreign-snapshot": "source_snapshot_reference_mismatch",
                "foreign-snapshot-hash": "source_snapshot_reference_mismatch",
            }
    finally:
        with session_factory.begin() as session:
            session.execute(
                delete(Hypothesis).where(Hypothesis.id == foreign_hypothesis_id)
            )
            session.execute(delete(Thread).where(Thread.id == other_thread_id))
            session.execute(delete(Signal).where(Signal.id == foreign_signal_id))
            session.execute(delete(Team).where(Team.id == other_team_id))


def test_cross_team_thread_reference_is_rejected_at_task_admission(
    session_factory, snapshot_store, world_memory_context
):
    context = world_memory_context
    other_team_id, other_thread_id = uuid4(), uuid4()
    foreign_domain = f"foreign_{other_team_id.hex}"
    with session_factory.begin() as session:
        session.add(
            Team(
                id=other_team_id,
                domain=foreign_domain,
                status="active",
            )
        )
        session.flush()
        session.add(
            Thread(
                id=other_thread_id,
                team_id=other_team_id,
                domain=foreign_domain,
                title="Foreign thread",
                status="active",
            )
        )
    request = OperatorUpdateRequest(
        thread_id=other_thread_id,
        idempotency_key=uuid4(),
        proposals=[
            HypothesisCreateProposal(
                kind="hypothesis_create",
                key="create",
                hypothesis_id=uuid4(),
                statement="Must not be admitted.",
            )
        ],
    )
    task_id = _create_pending_task(
        session_factory,
        context,
        request,
        canonical_operator_identity(
            "https://host.example/identity", "operator-rw2"
        ),
    )
    try:
        with pytest.raises(TaskNotEligible):
            TaskRuntime(session_factory, snapshot_store).admit(task_id)
        with session_factory() as session:
            task = session.get(Task, task_id)
            assert task is not None and task.status == "pending"
            assert session.scalar(
                select(Event.id).where(
                    Event.task_id == task_id,
                    Event.type == "task_started",
                )
            ) is None
    finally:
        with session_factory.begin() as session:
            session.execute(delete(Thread).where(Thread.id == other_thread_id))
            session.execute(delete(Team).where(Team.id == other_team_id))


def test_mentions_rejections_and_replay_do_not_touch_hypothesis(
    session_factory, snapshot_store, world_memory_context
):
    context = world_memory_context
    hypothesis_id, _ = _seed_hypothesis_and_evidence(
        session_factory, context, stance="mentions"
    )
    with session_factory() as session:
        hypothesis = session.get(Hypothesis, hypothesis_id)
        assert hypothesis is not None
        original_touch = hypothesis.last_touched_at

    mention_request = OperatorUpdateRequest(
        thread_id=context.thread_id,
        idempotency_key=uuid4(),
        proposals=[
            _quote_proposal(
                context,
                hypothesis_id,
                key="mention",
                stance="mentions",
                quote="Market report",
            )
        ],
    )
    adapter = OperatorApplicationAdapter(session_factory, snapshot_store)
    mention_result = adapter.operator_update(
        _principal(context.team_id), mention_request
    )
    assert mention_result.task_status == "done"
    with session_factory() as session:
        hypothesis = session.get(Hypothesis, hypothesis_id)
        assert hypothesis is not None
        assert hypothesis.last_touched_at == original_touch

    replay = adapter.operator_update(_principal(context.team_id), mention_request)
    assert replay.replayed
    rejected_request = OperatorUpdateRequest(
        thread_id=context.thread_id,
        idempotency_key=uuid4(),
        proposals=[
            _quote_proposal(
                context,
                hypothesis_id,
                key="bad-quote",
                quote="fabricated quote",
            )
        ],
    )
    rejected = adapter.operator_update(
        _principal(context.team_id), rejected_request
    )
    assert rejected.task_status == "failed"
    with session_factory() as session:
        hypothesis = session.get(Hypothesis, hypothesis_id)
        assert hypothesis is not None
        assert hypothesis.last_touched_at == original_touch


def test_supersession_requires_successor_and_reason():
    hypothesis_id = uuid4()
    with pytest.raises(ValidationError):
        HypothesisTransitionProposal(
            kind="hypothesis_transition",
            key="missing-successor",
            hypothesis_id=hypothesis_id,
            action="supersede",
            reason="A successor is required.",
        )
    with pytest.raises(ValidationError):
        HypothesisTransitionProposal(
            kind="hypothesis_transition",
            key="missing-reason",
            hypothesis_id=hypothesis_id,
            action="reject",
            reason="   ",
        )


def test_stale_hypothesis_transition_is_rejected(
    session_factory, snapshot_store, world_memory_context
):
    context = world_memory_context
    hypothesis_id, _ = _seed_hypothesis_and_evidence(session_factory, context)
    with session_factory.begin() as session:
        hypothesis = session.get(Hypothesis, hypothesis_id)
        assert hypothesis is not None
        hypothesis.status = "rejected"
    request = OperatorUpdateRequest(
        thread_id=context.thread_id,
        idempotency_key=uuid4(),
        proposals=[
            HypothesisTransitionProposal(
                kind="hypothesis_transition",
                key="reject-stale",
                hypothesis_id=hypothesis_id,
                action="reject",
                reason="Already rejected.",
            )
        ],
    )

    result = OperatorApplicationAdapter(
        session_factory, snapshot_store
    ).operator_update(_principal(context.team_id), request)

    assert result.task_status == "failed"
    with session_factory() as session:
        hypothesis = session.get(Hypothesis, hypothesis_id)
        assert hypothesis is not None and hypothesis.status == "rejected"
        rejection = session.scalar(
            select(Event).where(
                Event.task_id == result.task_id,
                Event.type == "proposal_rejected",
            )
        )
        assert rejection is not None
        assert rejection.payload["reason"] == (
            "hypothesis_transition_precondition_failed"
        )


def test_outcome_snapshot_can_be_used_as_hypothesis_evidence(
    session_factory, snapshot_store, world_memory_context
):
    context = world_memory_context
    outcome_id, hypothesis_id = uuid4(), uuid4()
    now = datetime.now(timezone.utc)
    with session_factory.begin() as session:
        session.add(
            Outcome(
                id=outcome_id,
                team_id=context.team_id,
                subject_kind="task",
                subject_id=context.source_task_id,
                outcome_type="task_execution",
                expected=None,
                observation_snapshot_ref=context.snapshot_ref,
                observation_hash=context.snapshot_hash,
                observed_at=now,
                recorded_by_task_id=context.source_task_id,
            )
        )
    start = context.content.decode("utf-8").index(_QUOTE)
    request = OperatorUpdateRequest(
        thread_id=context.thread_id,
        idempotency_key=uuid4(),
        proposals=[
            HypothesisCreateProposal(
                kind="hypothesis_create",
                key="create",
                hypothesis_id=hypothesis_id,
                statement="The Outcome confirms the supply report.",
            ),
            EvidenceLinkProposal(
                kind="evidence_link_add",
                key="outcome-evidence",
                hypothesis_id=hypothesis_id,
                source_kind="outcome",
                outcome_id=outcome_id,
                stance="supports",
                quote_text=_QUOTE,
                quote_start=start,
                quote_end=start + len(_QUOTE),
            ),
        ],
    )

    result = OperatorApplicationAdapter(
        session_factory, snapshot_store
    ).operator_update(_principal(context.team_id), request)

    assert result.task_status == "done"
    with session_factory() as session:
        link = session.scalar(
            select(EvidenceLink).where(
                EvidenceLink.originating_task_id == result.task_id
            )
        )
        assert link is not None
        assert link.source_kind == "outcome"
        assert link.outcome_id == outcome_id
        assert link.signal_id is None


def test_exact_quote_with_wrong_offsets_is_rejected(
    session_factory, snapshot_store, world_memory_context
):
    context = world_memory_context
    hypothesis_id, _ = _seed_hypothesis_and_evidence(session_factory, context)
    proposal = EvidenceLinkProposal(
        kind="evidence_link_add",
        key="wrong-offsets",
        hypothesis_id=hypothesis_id,
        source_kind="signal",
        signal_id=context.signal_id,
        stance="supports",
        quote_text=_QUOTE,
        quote_start=0,
        quote_end=len(_QUOTE),
    )
    request = OperatorUpdateRequest(
        thread_id=context.thread_id,
        idempotency_key=uuid4(),
        proposals=[proposal],
    )

    result = OperatorApplicationAdapter(
        session_factory, snapshot_store
    ).operator_update(_principal(context.team_id), request)

    assert result.task_status == "failed"
    with session_factory() as session:
        assert session.scalar(
            select(EvidenceLink.id).where(
                EvidenceLink.originating_task_id == result.task_id
            )
        ) is None
        rejection = session.scalar(
            select(Event).where(
                Event.task_id == result.task_id,
                Event.type == "proposal_rejected",
            )
        )
        assert rejection is not None
        assert rejection.payload["reason"] == "quote_text_offset_mismatch"


def test_accepted_evidence_touches_preexisting_hypothesis_at_commit_time(
    session_factory, snapshot_store, world_memory_context
):
    context = world_memory_context
    hypothesis_id, _ = _seed_hypothesis_and_evidence(session_factory, context)
    original_touch = datetime(2020, 1, 2, 3, 4, 5, tzinfo=timezone.utc)
    with session_factory.begin() as session:
        hypothesis = session.get(Hypothesis, hypothesis_id)
        assert hypothesis is not None
        hypothesis.last_touched_at = original_touch

    request = OperatorUpdateRequest(
        thread_id=context.thread_id,
        idempotency_key=uuid4(),
        proposals=[
            _quote_proposal(
                context,
                hypothesis_id,
                key="accepted-evidence-touches-existing-hypothesis",
                stance="supports",
            )
        ],
    )
    result = OperatorApplicationAdapter(
        session_factory, snapshot_store
    ).operator_update(_principal(context.team_id), request)

    assert result.task_status == "done"
    assert result.committed_count == 1
    with session_factory() as session:
        hypothesis = session.get(Hypothesis, hypothesis_id)
        assert hypothesis is not None
        marker = session.scalar(
            select(Event).where(
                Event.task_id == result.task_id,
                Event.type == "operator_update_committed",
            )
        )
        assert marker is not None
        assert hypothesis.last_touched_at == marker.created_at
        assert hypothesis.last_touched_at > original_touch
        accepted = session.scalar(
            select(EvidenceLink).where(
                EvidenceLink.originating_task_id == result.task_id,
                EvidenceLink.hypothesis_id == hypothesis_id,
                EvidenceLink.stance == "supports",
            )
        )
        assert accepted is not None


def test_operator_terminal_validator_rejects_model_event_family(
    session_factory: sessionmaker[Session],
    world_memory_context: WorldMemoryContext,
) -> None:
    context = world_memory_context
    request = OperatorUpdateRequest(
        thread_id=context.thread_id,
        idempotency_key=uuid4(),
        proposals=[
            HypothesisCreateProposal(
                kind="hypothesis_create",
                key="operator-family",
                hypothesis_id=uuid4(),
                statement="Operator terminal validation must reject model markers.",
                confidence="low",
            )
        ],
    )
    task_id = _create_pending_task(
        session_factory,
        context,
        request,
        canonical_operator_identity("test-host", "operator-1"),
    )
    admission = TaskRuntime(session_factory).admit(task_id)
    assert admission.attempt_count == 1
    marker_time = datetime.now(timezone.utc)

    with session_factory.begin() as session:
        session.add(
            Event(
                id=uuid4(),
                task_id=task_id,
                type="update_thread_committed",
                payload={},
                created_at=marker_time,
            )
        )

    observation = TerminalObservation(
        task_id=task_id,
        attempt=1,
        result_category="success_operator_update_committed",
        observed_at=marker_time,
    )
    with session_factory() as session:
        task = session.get(Task, task_id)
        assert task is not None
        with pytest.raises(
            WorldMemoryError,
            match="operator_update_commit_marker_count_invalid",
        ):
            validate_operator_update_terminal(session, task, observation)


def test_evidence_proposal_rejects_inactive_and_same_batch_transitioned_hypothesis(
    session_factory, snapshot_store, world_memory_context
):
    import hashlib

    from sqlalchemy import delete

    from core.models import Signal

    context = world_memory_context
    active_id, evidence_id = _seed_hypothesis_and_evidence(session_factory, context)
    inactive_id, _ = _seed_hypothesis_and_evidence(session_factory, context)
    original_touched_at = None
    with session_factory.begin() as session:
        inactive = session.get(Hypothesis, inactive_id)
        active = session.get(Hypothesis, active_id)
        assert inactive is not None and active is not None
        inactive.status = "rejected"
        original_touched_at = active.last_touched_at
        team = session.get(Team, context.team_id)
        assert team is not None
        raw = b"Evidence payload for Slice 2A inactive/transition check."
        snap_ref = snapshot_store.put(raw)
        snap_hash = "sha256:" + hashlib.sha256(raw).hexdigest()
        signal_id = uuid4()
        session.add(
            Signal(
                id=signal_id,
                domain=team.domain,
                source_type="test_feed",
                origin_url=f"https://example.test/signals/{signal_id}",
                fetched_at=datetime.now(timezone.utc),
                content_hash=snap_hash,
                snapshot_ref=snap_ref,
            )
        )

    try:
        principal = TrustedOperatorPrincipal(
            issuer="https://host.example/identity",
            subject="operator-rw5-slice2a",
            grants=frozenset({OperatorGrant(context.team_id, "operator_update")}),
        )
        adapter = OperatorApplicationAdapter(session_factory, snapshot_store)

        # 1) Already-inactive Hypothesis rejects EvidenceLinkProposal
        # while valid create commits.
        created_id = uuid4()
        res_inactive = adapter.operator_update(
            principal,
            OperatorUpdateRequest(
                thread_id=context.thread_id,
                idempotency_key=uuid4(),
                proposals=[
                    EvidenceLinkProposal(
                        kind="evidence_link_add",
                        key="ev-on-inactive",
                        hypothesis_id=inactive_id,
                        source_kind="signal",
                        signal_id=signal_id,
                        stance="supports",
                    ),
                    HypothesisCreateProposal(
                        kind="hypothesis_create",
                        key="create-alongside-inactive-ev",
                        hypothesis_id=created_id,
                        statement="Valid alongside rejected evidence on inactive.",
                        confidence="low",
                    ),
                ],
            ),
        )
        assert res_inactive.task_status == "done"
        assert res_inactive.committed_count == 1
        assert res_inactive.rejected_count == 1
        with session_factory() as session:
            rej = session.scalar(
                select(Event).where(
                    Event.task_id == res_inactive.task_id,
                    Event.type == "proposal_rejected",
                )
            )
            assert rej is not None
            assert rej.payload["proposal_key"] == "ev-on-inactive"
            assert rej.payload["reason"] == "hypothesis_not_active"

        # 2) Same-batch transition rejects confidence change and evidence add/touch.
        res_batch = adapter.operator_update(
            principal,
            OperatorUpdateRequest(
                thread_id=context.thread_id,
                idempotency_key=uuid4(),
                proposals=[
                    ConfidenceChangeProposal(
                        kind="confidence_change",
                        key="conf-same-batch",
                        hypothesis_id=active_id,
                        evidence_link_id=evidence_id,
                        to_confidence="moderate",
                    ),
                    EvidenceLinkProposal(
                        kind="evidence_link_add",
                        key="ev-same-batch",
                        hypothesis_id=active_id,
                        source_kind="signal",
                        signal_id=signal_id,
                        stance="supports",
                    ),
                    HypothesisTransitionProposal(
                        kind="hypothesis_transition",
                        key="reject-same-batch",
                        hypothesis_id=active_id,
                        action="reject",
                        reason="Superseded by direct operator rejection.",
                    ),
                ],
            ),
        )
        assert res_batch.task_status == "done"
        assert res_batch.committed_count == 1
        assert res_batch.rejected_count == 2
        with session_factory() as session:
            h_after = session.get(Hypothesis, active_id)
            assert h_after is not None
            assert h_after.status == "rejected"
            assert h_after.confidence == "low"
            assert h_after.last_touched_at == original_touched_at
            rejs = {
                ev.payload["proposal_key"]: ev.payload["reason"]
                for ev in session.scalars(
                    select(Event).where(
                        Event.task_id == res_batch.task_id,
                        Event.type == "proposal_rejected",
                    )
                )
            }
            assert rejs == {
                "conf-same-batch": "hypothesis_not_active",
                "ev-same-batch": "hypothesis_not_active",
            }
    finally:
        with session_factory.begin() as session:
            session.execute(
                delete(EvidenceLink).where(EvidenceLink.signal_id == signal_id)
            )
            session.execute(delete(Signal).where(Signal.id == signal_id))


def test_operator_update_replay_flag_when_creator_admission_is_delayed(
    session_factory, snapshot_store, world_memory_context, monkeypatch
):
    from threading import Event as ThreadEvent
    from threading import Lock

    context = world_memory_context
    principal = TrustedOperatorPrincipal(
        issuer="https://host.example/identity",
        subject="operator-replay-owner-delayed-admit",
        grants=frozenset({OperatorGrant(context.team_id, "operator_update")}),
    )
    hypothesis_id = uuid4()
    request = OperatorUpdateRequest(
        thread_id=context.thread_id,
        idempotency_key=uuid4(),
        proposals=[
            HypothesisCreateProposal(
                kind="hypothesis_create",
                key="delayed-creator",
                hypothesis_id=hypothesis_id,
                statement="The competing caller owns the canonical commit.",
                confidence="low",
            )
        ],
    )
    adapter = OperatorApplicationAdapter(session_factory, snapshot_store)
    creator_paused = ThreadEvent()
    release_creator = ThreadEvent()
    admission_lock = Lock()
    admission_count = 0
    original_admit = TaskRuntime.admit

    def pause_creator_before_admission(runtime, task_id):
        nonlocal admission_count
        with admission_lock:
            is_creator = admission_count == 0
            admission_count += 1
        if is_creator:
            creator_paused.set()
            assert release_creator.wait(timeout=20)
        return original_admit(runtime, task_id)

    monkeypatch.setattr(TaskRuntime, "admit", pause_creator_before_admission)
    with ThreadPoolExecutor(max_workers=2) as executor:
        creator_future = executor.submit(adapter.operator_update, principal, request)
        assert creator_paused.wait(timeout=10)
        competing_future = executor.submit(
            adapter.operator_update, principal, request
        )
        competing_result = competing_future.result(timeout=30)
        release_creator.set()
        creator_result = creator_future.result(timeout=30)

    assert competing_result.replayed is False
    assert creator_result.replayed is True
    assert sorted([creator_result.replayed, competing_result.replayed]) == [
        False,
        True,
    ]
    assert creator_result.task_id == competing_result.task_id
    assert creator_result.task_status == competing_result.task_status == "done"

    with session_factory() as session:
        task_rows = list(
            session.scalars(
                select(Task).where(Task.id == creator_result.task_id)
            )
        )
        request_events = list(
            session.scalars(
                select(Event).where(
                    Event.task_id == creator_result.task_id,
                    Event.type == "operator_update_requested",
                )
            )
        )
        commit_markers = list(
            session.scalars(
                select(Event).where(
                    Event.task_id == creator_result.task_id,
                    Event.type == "operator_update_committed",
                )
            )
        )
        hypotheses = list(
            session.scalars(
                select(Hypothesis).where(Hypothesis.id == hypothesis_id)
            )
        )
        execution_outcomes = list(
            session.scalars(
                select(Outcome).where(
                    Outcome.recorded_by_task_id == creator_result.task_id,
                    Outcome.outcome_type == "task_execution",
                )
            )
        )
        assert len(task_rows) == 1
        assert len(request_events) == 1
        assert len(commit_markers) == 1
        assert len(hypotheses) == 1
        assert len(execution_outcomes) == 1


def test_operator_update_replay_flag_ignores_reverse_finalization_race(
    session_factory, snapshot_store, world_memory_context, monkeypatch
):
    from threading import Event as ThreadEvent
    from threading import Lock

    context = world_memory_context
    principal = TrustedOperatorPrincipal(
        issuer="https://host.example/identity",
        subject="operator-replay-owner-finalize-race",
        grants=frozenset({OperatorGrant(context.team_id, "operator_update")}),
    )
    request = OperatorUpdateRequest(
        thread_id=context.thread_id,
        idempotency_key=uuid4(),
        proposals=[
            HypothesisCreateProposal(
                kind="hypothesis_create",
                key="reverse-finalize",
                hypothesis_id=uuid4(),
                statement="The creator owns the commit despite replayed finalization.",
                confidence="low",
            )
        ],
    )
    adapter = OperatorApplicationAdapter(session_factory, snapshot_store)
    creator_committed = ThreadEvent()
    release_creator = ThreadEvent()
    commit_lock = Lock()
    commit_count = 0
    original_commit = WorldMemoryCommitService.commit

    def commit_then_pause_creator(service, task_id, attempt, operator_id):
        nonlocal commit_count
        result = original_commit(service, task_id, attempt, operator_id)
        with commit_lock:
            is_creator = commit_count == 0
            commit_count += 1
        if is_creator:
            creator_committed.set()
            assert release_creator.wait(timeout=20)
        return result

    monkeypatch.setattr(
        WorldMemoryCommitService, "commit", commit_then_pause_creator
    )
    with ThreadPoolExecutor(max_workers=2) as executor:
        creator_future = executor.submit(adapter.operator_update, principal, request)
        assert creator_committed.wait(timeout=20)
        competing_future = executor.submit(
            adapter.operator_update, principal, request
        )
        competing_result = competing_future.result(timeout=30)
        release_creator.set()
        creator_result = creator_future.result(timeout=30)

    assert creator_result.replayed is False
    assert competing_result.replayed is True
    assert sorted([creator_result.replayed, competing_result.replayed]) == [
        False,
        True,
    ]
    assert creator_result.task_id == competing_result.task_id
    assert creator_result.task_status == competing_result.task_status == "done"


def test_p2_08_09_concurrent_duplicate_operator_update_and_conflict(
    session_factory, snapshot_store, world_memory_context
):
    from core.operator_application import OperatorTaskRequestConflict

    context = world_memory_context
    principal = TrustedOperatorPrincipal(
        issuer="https://host.example/identity",
        subject="operator-rw5-p2-08",
        grants=frozenset({OperatorGrant(context.team_id, "operator_update")}),
    )
    adapter = OperatorApplicationAdapter(session_factory, snapshot_store)
    idem_key = uuid4()
    hypothesis_id = uuid4()
    request = OperatorUpdateRequest(
        thread_id=context.thread_id,
        idempotency_key=idem_key,
        proposals=[
            HypothesisCreateProposal(
                kind="hypothesis_create",
                key="concurrent-dup-create",
                hypothesis_id=hypothesis_id,
                statement="Concurrent duplicate operator update request.",
                confidence="low",
            )
        ],
    )
    barrier = Barrier(2)

    def invoke(_):
        barrier.wait(timeout=10)
        return adapter.operator_update(principal, request)

    with ThreadPoolExecutor(max_workers=2) as executor:
        results = list(executor.map(invoke, range(2)))

    assert results[0].task_id == results[1].task_id
    assert all(r.task_status == "done" for r in results)
    assert all(r.committed_count == 1 for r in results)
    assert sorted(r.replayed for r in results) == [False, True]

    with session_factory() as session:
        tasks = list(
            session.scalars(select(Task).where(Task.id == results[0].task_id))
        )
        req_events = list(
            session.scalars(
                select(Event).where(
                    Event.task_id == results[0].task_id,
                    Event.type == "operator_update_requested",
                )
            )
        )
        assert len(tasks) == 1
        assert len(req_events) == 1

    # P2-09: Same key with different payload conflicts cleanly.
    with pytest.raises(OperatorTaskRequestConflict):
        adapter.operator_update(
            principal,
            OperatorUpdateRequest(
                thread_id=context.thread_id,
                idempotency_key=idem_key,
                proposals=[
                    HypothesisCreateProposal(
                        kind="hypothesis_create",
                        key="different-create",
                        hypothesis_id=uuid4(),
                        statement="Different payload reusing key.",
                        confidence="low",
                    )
                ],
            ),
        )


def test_p2_06_opposite_hypothesis_order_serializes_without_deadlock(
    session_factory, snapshot_store, world_memory_context
):
    context = world_memory_context
    h_low, h_high = sorted((uuid4(), uuid4()))
    now = datetime.now(timezone.utc)
    with session_factory.begin() as session:
        session.add_all(
            [
                Hypothesis(
                    id=h_low,
                    team_id=context.team_id,
                    thread_id=context.thread_id,
                    statement="Lower UUID hypothesis.",
                    status="active",
                    confidence="low",
                    created_at=now,
                    last_touched_at=now,
                ),
                Hypothesis(
                    id=h_high,
                    team_id=context.team_id,
                    thread_id=context.thread_id,
                    statement="Higher UUID hypothesis.",
                    status="active",
                    confidence="low",
                    created_at=now,
                    last_touched_at=now,
                ),
            ]
        )

    principal = TrustedOperatorPrincipal(
        issuer="https://host.example/identity",
        subject="operator-rw5-p2-06",
        grants=frozenset({OperatorGrant(context.team_id, "operator_update")}),
    )
    adapter = OperatorApplicationAdapter(session_factory, snapshot_store)
    req_asc = OperatorUpdateRequest(
        thread_id=context.thread_id,
        idempotency_key=uuid4(),
        proposals=[
            HypothesisTransitionProposal(
                kind="hypothesis_transition",
                key="rej-low",
                hypothesis_id=h_low,
                action="reject",
                reason="Order A.",
            ),
            HypothesisTransitionProposal(
                kind="hypothesis_transition",
                key="rej-high",
                hypothesis_id=h_high,
                action="reject",
                reason="Order A.",
            ),
        ],
    )
    req_desc = OperatorUpdateRequest(
        thread_id=context.thread_id,
        idempotency_key=uuid4(),
        proposals=[
            HypothesisTransitionProposal(
                kind="hypothesis_transition",
                key="rej-high",
                hypothesis_id=h_high,
                action="reject",
                reason="Order B.",
            ),
            HypothesisTransitionProposal(
                kind="hypothesis_transition",
                key="rej-low",
                hypothesis_id=h_low,
                action="reject",
                reason="Order B.",
            ),
        ],
    )
    barrier = Barrier(2)

    def run_req(req):
        barrier.wait(timeout=10)
        return adapter.operator_update(principal, req)

    with ThreadPoolExecutor(max_workers=2) as executor:
        results = list(executor.map(run_req, [req_asc, req_desc]))

    assert sorted(r.task_status for r in results) == ["done", "failed"]


def test_p2_07_concurrent_confidence_update_race_does_not_overwrite(
    session_factory, snapshot_store, world_memory_context
):
    context = world_memory_context
    hypothesis_id, evidence_id = _seed_hypothesis_and_evidence(session_factory, context)
    principal = TrustedOperatorPrincipal(
        issuer="https://host.example/identity",
        subject="operator-rw5-p2-07",
        grants=frozenset({OperatorGrant(context.team_id, "operator_update")}),
    )
    adapter = OperatorApplicationAdapter(session_factory, snapshot_store)
    reqs = [
        OperatorUpdateRequest(
            thread_id=context.thread_id,
            idempotency_key=uuid4(),
            proposals=[
                ConfidenceChangeProposal(
                    kind="confidence_change",
                    key=f"bump-{idx}",
                    hypothesis_id=hypothesis_id,
                    evidence_link_id=evidence_id,
                    to_confidence="moderate",
                )
            ],
        )
        for idx in range(2)
    ]
    barrier = Barrier(2)

    def run_req(req):
        barrier.wait(timeout=10)
        return adapter.operator_update(principal, req)

    with ThreadPoolExecutor(max_workers=2) as executor:
        results = list(executor.map(run_req, reqs))

    assert sorted(r.task_status for r in results) == ["done", "failed"]
    loser = next(r for r in results if r.task_status == "failed")
    with session_factory() as session:
        changes = list(
            session.scalars(
                select(ConfidenceChange).where(
                    ConfidenceChange.hypothesis_id == hypothesis_id
                )
            )
        )
        assert len(changes) == 1
        rej = session.scalar(
            select(Event).where(
                Event.task_id == loser.task_id,
                Event.type == "proposal_rejected",
            )
        )
        assert rej is not None
        assert rej.payload["reason"] == "confidence_change_must_change_band"


def test_p2_01_operator_update_serializes_with_team_lock_and_pg_locks_evidence(
    session_factory, snapshot_store, world_memory_context
):
    from queue import Queue
    from threading import Thread as PyThread
    from time import monotonic, sleep

    from sqlalchemy import event as sqlalchemy_event
    from sqlalchemy import text

    from core.database_locking import CanonicalLockCoordinator

    context = world_memory_context

    class ObservedSession(Session):
        pass

    worker_pid_q: Queue[int] = Queue()
    worker_result_q: Queue[object] = Queue()

    def on_begin(session, transaction, connection):
        if transaction.parent is None:
            worker_pid_q.put(
                connection.exec_driver_sql("SELECT pg_backend_pid()").scalar_one()
            )

    sqlalchemy_event.listen(ObservedSession, "after_begin", on_begin)
    worker_factory = sessionmaker(
        bind=session_factory.kw["bind"],
        class_=ObservedSession,
        expire_on_commit=False,
    )
    principal = TrustedOperatorPrincipal(
        issuer="https://host.example/identity",
        subject="operator-rw5-p2-01",
        grants=frozenset({OperatorGrant(context.team_id, "operator_update")}),
    )
    req = OperatorUpdateRequest(
        thread_id=context.thread_id,
        idempotency_key=uuid4(),
        proposals=[
            HypothesisCreateProposal(
                kind="hypothesis_create",
                key="p2-01-create",
                hypothesis_id=uuid4(),
                statement="Serialized behind Team NO KEY UPDATE lock.",
                confidence="low",
            )
        ],
    )

    def invoke_worker():
        try:
            adapter = OperatorApplicationAdapter(worker_factory, snapshot_store)
            worker_result_q.put(adapter.operator_update(principal, req))
        except BaseException as error:
            worker_result_q.put(error)

    worker = PyThread(target=invoke_worker)
    try:
        with session_factory.begin() as blocker:
            blocker_pid = blocker.scalar(text("SELECT pg_backend_pid()"))
            CanonicalLockCoordinator(blocker).lock_team(context.team_id)
            worker.start()
            waiter_pid = worker_pid_q.get(timeout=5)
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
                    if blocking_pids:
                        locks = monitor.execute(
                            text(
                                "SELECT locktype, mode, granted "
                                "FROM pg_locks "
                                "WHERE pid = :waiter AND NOT granted"
                            ),
                            {"waiter": waiter_pid},
                        ).all()
                        assert locks, "expected waiting ungranted pg_locks row"
                        break
                sleep(0.01)
            assert blocker_pid in blocking_pids
        worker.join(timeout=10)
        assert not worker.is_alive()
        outcome = worker_result_q.get(timeout=2)
        assert not isinstance(outcome, BaseException), outcome
        assert outcome.task_status == "done"
    finally:
        if worker.is_alive():
            worker.join(timeout=5)
        sqlalchemy_event.remove(ObservedSession, "after_begin", on_begin)
