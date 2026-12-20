"""PostgreSQL proofs for immutable typed KnowledgeUseAssessment attribution."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import datetime, timezone
from threading import Barrier
from typing import Any
from uuid import UUID, uuid4

import pytest
from sqlalchemy import Engine, func, select, text
from sqlalchemy.exc import DBAPIError

from core.context_assembly import TaskContextAssembler
from core.knowledge_index import (
    HybridKnowledgeRetriever,
    TeamExperienceIndexer,
)
from core.knowledge_use import (
    USE_CLASSIFICATIONS,
    KnowledgeUseAssessmentRequest,
    KnowledgeUseAttributionService,
    KnowledgeUseConflictError,
    KnowledgeUseValidationError,
    TaskKnowledgeReferenceRequest,
)
from core.models import (
    Event,
    KnowledgeItem,
    KnowledgeUseAssessment,
    LearningChange,
    Outcome,
    Task,
    TaskKnowledgeReference,
    Team,
    TeamPolicy,
)
from tests.test_team_experience import FakeEmbeddingProvider, TeamExperienceEnv

pytestmark = pytest.mark.isolated_db


@pytest.fixture
def assessment_env(session_factory: Any, snapshot_store: Any) -> Any:
    env = TeamExperienceEnv(session_factory, snapshot_store)
    env.create()
    # Isolated DB disposal removes the fixture rows after each test. Skipping
    # row-by-row cleanup is required because immutable FK evidence is retained.
    return env


def _prepare_reference(env: Any) -> tuple[Any, UUID, UUID]:
    item_id = env.add_accepted_item()
    provider = FakeEmbeddingProvider()
    assert (
        TeamExperienceIndexer(env.session_factory, provider)
        .index_knowledge_item(item_id)
        .outcome
        == "indexed"
    )
    task_id = env.add_strategy_task(
        "Alpha practice for repeatable source review"
    )
    context = TaskContextAssembler(
        env.session_factory,
        env.snapshot_store,
        HybridKnowledgeRetriever(
            env.session_factory, env.snapshot_store, provider
        ),
    ).assemble(task_id)
    entry = next(
        value
        for value in context.manifest["selected"]
        if value.get("logical_core") == "team_experience"
        and value.get("knowledge_item_id") == str(item_id)
    )
    request = TaskKnowledgeReferenceRequest(
        task_id=task_id,
        team_id=env.team_id,
        claim_id="claim-alpha-01",
        claim_text_hash="sha256:" + "a" * 64,
        knowledge_item_id=item_id,
        knowledge_item_version=entry["knowledge_item_version"],
        knowledge_item_content_hash=entry["knowledge_item_content_hash"],
        content_hash_scheme=entry["content_hash_scheme"],
        origin_learning_change_id=UUID(entry["origin_learning_change_id"]),
        current_learning_change_id=UUID(entry["current_learning_change_id"]),
        chunk_id=UUID(entry["chunk_id"]),
        chunk_hash=entry["chunk_hash"],
        context_event_id=context.event_id,
    )
    service = KnowledgeUseAttributionService(
        env.session_factory, env.snapshot_store
    )
    reference = service.record_task_knowledge_reference(request)
    with env.session_factory() as session:
        row = session.get(TaskKnowledgeReference, reference.reference_id)
        assert row is not None
        reference_binding = {
            "content_hash_scheme": row.content_hash_scheme,
            "origin_learning_change_id": row.origin_learning_change_id,
            "current_learning_change_id": row.current_learning_change_id,
            "chunk_id": row.chunk_id,
            "chunk_hash": row.chunk_hash,
            "claim_id": row.claim_id,
            "claim_text_hash": row.claim_text_hash,
        }
    reference = (reference, reference_binding)
    return reference, task_id, item_id


def _add_outcome(
    env: Any,
    task_id: UUID,
    *,
    terminal: bool = True,
    outcome_type: str = "task_execution",
    team_id: UUID | None = None,
) -> UUID:
    observed_at = datetime.now(timezone.utc)
    snapshot_ref, snapshot_hash = env.snapshot_store.put(
        b'{"execution":"terminal observation"}'
    )
    outcome_id = uuid4()
    with env.session_factory.begin() as session:
        task = session.get(Task, task_id)
        assert task is not None
        if terminal:
            task.status = "done"
            task.completed_at = observed_at
        session.add(
            Outcome(
                id=outcome_id,
                team_id=team_id or task.team_id,
                subject_kind="task",
                subject_id=task_id,
                outcome_type=outcome_type,
                expected=None,
                observation_snapshot_ref=snapshot_ref,
                observation_hash=snapshot_hash,
                observed_at=observed_at,
                recorded_by_task_id=task_id,
            )
        )
    return outcome_id


def _assessment_request(
    env: Any,
    reference: Any,
    outcome_id: UUID,
    *,
    key: str = "assessment-alpha-01",
    classification: str = "qualifying_applied",
) -> KnowledgeUseAssessmentRequest:
    result, binding = reference
    return KnowledgeUseAssessmentRequest(
        task_knowledge_reference_id=result.reference_id,
        outcome_id=outcome_id,
        team_id=env.team_id,
        assessor_id="newsroom-reviewer:test",
        idempotency_key=key,
        use_classification=classification,
        rationale="The claim was compared with the cited Team Experience evidence.",
        evidence_notes={"review": "manual", "claim_checked": True},
        task_id=result.task_id,
        context_event_id=result.context_event_id,
        context_snapshot_ref=result.context_snapshot_ref,
        context_content_hash=result.context_content_hash,
        knowledge_item_id=result.knowledge_item_id,
        knowledge_item_version=result.knowledge_item_version,
        knowledge_item_content_hash=result.knowledge_item_content_hash,
        **binding,
    )


def _service(env: Any) -> KnowledgeUseAttributionService:
    return KnowledgeUseAttributionService(
        env.session_factory, env.snapshot_store
    )


def _sqlstate(error: DBAPIError) -> str | None:
    return getattr(error.orig, "sqlstate", None) or getattr(
        error.orig, "pgcode", None
    )


def test_all_typed_classifications_bind_exact_terminal_outcome_and_replay(
    assessment_env: Any,
) -> None:
    env = assessment_env
    reference, task_id, item_id = _prepare_reference(env)
    outcome_id = _add_outcome(env, task_id)
    service = _service(env)

    with env.session_factory() as session:
        before_item = session.get(KnowledgeItem, item_id)
        before_task = session.get(Task, task_id)
        before_team = session.get(Team, env.team_id)
        before_outcome = session.get(Outcome, outcome_id)
        before_changes = session.scalars(
            select(LearningChange).where(
                LearningChange.team_id == env.team_id
            )
        ).all()
        before_events = session.scalars(
            select(Event).where(Event.task_id == task_id)
        ).all()
        assert (
            before_item is not None
            and before_task is not None
            and before_team is not None
            and before_outcome is not None
        )
        team_state = (
            before_team.id,
            before_team.domain,
            before_team.status,
            before_team.world_memory_revision,
        )
        outcome_state = (
            before_outcome.id,
            before_outcome.team_id,
            before_outcome.subject_kind,
            before_outcome.subject_id,
            before_outcome.outcome_type,
            before_outcome.observation_snapshot_ref,
            before_outcome.observation_hash,
            before_outcome.recorded_by_task_id,
        )
        item_state = (
            before_item.id,
            before_item.team_id,
            before_item.status,
            before_item.version,
            before_item.origin_learning_change_id,
            before_item.current_learning_change_id,
        )
        task_state = (
            before_task.id,
            before_task.team_id,
            before_task.status,
            before_task.attempt_count,
            before_task.completed_at,
        )
        change_state = tuple(
            (row.id, row.status, row.operation, row.target_id, row.committed_state)
            for row in before_changes
        )
        event_ids = tuple(row.id for row in before_events)

    results = []
    for classification in sorted(USE_CLASSIFICATIONS):
        request = _assessment_request(
            env,
            reference,
            outcome_id,
            key=f"assessment-{classification}",
            classification=classification,
        )
        result = service.record_knowledge_use_assessment(request)
        replay = service.record_knowledge_use_assessment(request)
        assert result.assessment_id == replay.assessment_id
        assert result.replayed is False
        assert replay.replayed is True
        with pytest.raises(
            KnowledgeUseConflictError,
            match="knowledge_use_assessment_conflict",
        ):
            service.record_knowledge_use_assessment(
                replace(request, rationale="different assessment text")
            )
        results.append(result)

    assert len({result.assessment_id for result in results}) == 4
    with env.session_factory() as session:
        item = session.get(KnowledgeItem, item_id)
        task = session.get(Task, task_id)
        team = session.get(Team, env.team_id)
        outcome = session.get(Outcome, outcome_id)
        assert (
            item is not None
            and task is not None
            and team is not None
            and outcome is not None
        )
        assert (
            team.id, team.domain, team.status, team.world_memory_revision
        ) == team_state
        assert (
            outcome.id,
            outcome.team_id,
            outcome.subject_kind,
            outcome.subject_id,
            outcome.outcome_type,
            outcome.observation_snapshot_ref,
            outcome.observation_hash,
            outcome.recorded_by_task_id,
        ) == outcome_state
        assert (
            item.id,
            item.team_id,
            item.status,
            item.version,
            item.origin_learning_change_id,
            item.current_learning_change_id,
        ) == item_state
        assert (
            task.id,
            task.team_id,
            task.status,
            task.attempt_count,
            task.completed_at,
        ) == task_state
        assert tuple(
            (row.id, row.status, row.operation, row.target_id, row.committed_state)
            for row in session.scalars(
                select(LearningChange).where(
                    LearningChange.team_id == env.team_id
                )
            ).all()
        ) == change_state
        assert tuple(
            row.id
            for row in session.scalars(
                select(Event).where(Event.task_id == task_id)
            ).all()
        ) == event_ids
        assert session.scalar(
            select(func.count()).select_from(KnowledgeUseAssessment).where(
                KnowledgeUseAssessment.task_knowledge_reference_id
                == reference[0].reference_id
            )
        ) == 4


def test_assessment_concurrent_idempotency_race_creates_one_row(
    assessment_env: Any,
) -> None:
    env = assessment_env
    reference, task_id, _ = _prepare_reference(env)
    outcome_id = _add_outcome(env, task_id)
    service = _service(env)
    request = _assessment_request(env, reference, outcome_id)
    barrier = Barrier(2)

    def record():
        barrier.wait(timeout=20)
        return service.record_knowledge_use_assessment(request)

    with ThreadPoolExecutor(max_workers=2) as executor:
        results = list(executor.map(lambda _: record(), range(2)))
    assert results[0].assessment_id == results[1].assessment_id
    assert sorted(result.replayed for result in results) == [False, True]
    with env.session_factory() as session:
        assert session.scalar(
            select(func.count()).select_from(KnowledgeUseAssessment).where(
                KnowledgeUseAssessment.task_knowledge_reference_id
                == reference[0].reference_id,
                KnowledgeUseAssessment.outcome_id == outcome_id,
            )
        ) == 1


def test_assessment_rejects_invalid_enum_text_and_evidence_json(
    assessment_env: Any,
) -> None:
    env = assessment_env
    reference, task_id, _ = _prepare_reference(env)
    outcome_id = _add_outcome(env, task_id)
    service = _service(env)
    base = _assessment_request(env, reference, outcome_id)
    invalid = (
        ({"use_classification": "causal"}, "knowledge_use_classification_invalid"),
        ({"assessor_id": " "}, "assessor_id_invalid"),
        ({"assessor_id": "a" * 129}, "assessor_id_invalid"),
        ({"idempotency_key": " "}, "idempotency_key_invalid"),
        ({"idempotency_key": "k" * 129}, "idempotency_key_invalid"),
        ({"rationale": " "}, "rationale_invalid"),
        ({"rationale": "r" * 4001}, "rationale_invalid"),
        ({"evidence_notes": []}, "knowledge_use_evidence_notes_invalid"),
        (
            {"evidence_notes": {"score": float("nan")}},
            "knowledge_use_evidence_notes_invalid",
        ),
        (
            {"evidence_notes": {"score": float("inf")}},
            "knowledge_use_evidence_notes_invalid",
        ),
        (
            {"evidence_notes": {"details": "x" * 8100}},
            "knowledge_use_evidence_notes_oversized",
        ),
    )
    for changes, reason in invalid:
        with pytest.raises(KnowledgeUseValidationError, match=reason):
            service.record_knowledge_use_assessment(
                replace(base, **changes)
            )


def test_assessment_rejects_nonterminal_task_and_outcome_mismatches(
    assessment_env: Any,
) -> None:
    env = assessment_env
    reference, task_id, _ = _prepare_reference(env)
    service = _service(env)

    nonterminal_outcome = _add_outcome(env, task_id, terminal=False)
    request = _assessment_request(
        env, reference, nonterminal_outcome, key="nonterminal"
    )
    with pytest.raises(
        KnowledgeUseValidationError,
        match="knowledge_use_task_not_terminal",
    ):
        service.record_knowledge_use_assessment(request)

    with env.session_factory.begin() as session:
        task = session.get(Task, task_id)
        assert task is not None
        task.status = "done"
        task.completed_at = datetime.now(timezone.utc)

    other_task_id = env.add_strategy_task("An unrelated task outcome.")
    other_task_outcome = _add_outcome(env, other_task_id)
    mismatch = _assessment_request(
        env, reference, other_task_outcome, key="other-task"
    )
    with pytest.raises(
        KnowledgeUseValidationError, match="knowledge_use_outcome_mismatch"
    ):
        service.record_knowledge_use_assessment(mismatch)

    wrong_type_id = _add_outcome(
        env, task_id, outcome_type="task_observation"
    )
    wrong_type = _assessment_request(
        env, reference, wrong_type_id, key="wrong-type"
    )
    with pytest.raises(
        KnowledgeUseValidationError, match="knowledge_use_outcome_mismatch"
    ):
        service.record_knowledge_use_assessment(wrong_type)

    other_team_id = uuid4()
    foreign_task_id = uuid4()
    with env.session_factory.begin() as session:
        session.add(
            Team(id=other_team_id, domain="science", status="active")
        )
        session.flush()
        session.add(
            TeamPolicy(
                id=uuid4(),
                team_id=other_team_id,
                version=1,
                rules={},
                schema_version=1,
            )
        )
        session.flush()
        session.add(
            Task(
                id=foreign_task_id,
                team_id=other_team_id,
                task_type="propose_strategy",
                status="done",
                attempt_count=1,
                policy_version=1,
                allowed_writes=[],
                budget={"max_tool_calls": 0, "max_cost_usd": 0.0},
                completed_at=datetime.now(timezone.utc),
            )
        )
    foreign_outcome = _add_outcome(
        env,
        foreign_task_id,
        team_id=other_team_id,
    )
    cross_team = _assessment_request(
        env, reference, foreign_outcome, key="cross-team"
    )
    with pytest.raises(
        KnowledgeUseValidationError, match="knowledge_use_outcome_mismatch"
    ):
        service.record_knowledge_use_assessment(cross_team)


def test_assessment_rejects_reference_binding_and_snapshot_tampering(
    assessment_env: Any,
) -> None:
    env = assessment_env
    reference, task_id, _ = _prepare_reference(env)
    outcome_id = _add_outcome(env, task_id)
    service = _service(env)
    request = _assessment_request(env, reference, outcome_id)

    with pytest.raises(
        KnowledgeUseValidationError,
        match="knowledge_use_reference_binding_mismatch",
    ):
        service.record_knowledge_use_assessment(
            replace(request, claim_id="different-claim")
        )

    with env.session_factory() as session:
        event = session.get(Event, reference[0].context_event_id)
        assert event is not None
        snapshot_ref = event.payload["snapshot_ref"]
    digest = snapshot_ref.rsplit("/", 1)[1]
    snapshot_path = env.snapshot_store._path_for_digest(digest)
    original_bytes = snapshot_path.read_bytes()
    snapshot_path.write_bytes(b"tampered Context Snapshot bytes")
    with pytest.raises(
        KnowledgeUseValidationError,
        match="context_snapshot_integrity_failure",
    ):
        service.record_knowledge_use_assessment(request)
    snapshot_path.write_bytes(original_bytes)


def test_assessment_remains_valid_after_knowledge_item_retirement(
    assessment_env: Any,
) -> None:
    env = assessment_env
    reference, task_id, item_id = _prepare_reference(env)
    outcome_id = _add_outcome(env, task_id)
    with env.session_factory.begin() as session:
        item = session.get(KnowledgeItem, item_id)
        assert item is not None
        item.status = "retired"
    service = _service(env)
    request = _assessment_request(env, reference, outcome_id, key="after-retire")
    result = service.record_knowledge_use_assessment(request)
    replay = service.record_knowledge_use_assessment(request)
    assert result.assessment_id == replay.assessment_id
    assert result.replayed is False
    assert replay.replayed is True


def test_assessment_db_triggers_reject_update_delete_and_truncate(
    assessment_env: Any,
    database_engine: Engine,
) -> None:
    env = assessment_env
    reference, task_id, _ = _prepare_reference(env)
    outcome_id = _add_outcome(env, task_id)
    result = _service(env).record_knowledge_use_assessment(
        _assessment_request(env, reference, outcome_id)
    )
    statements = (
        (
            "UPDATE public.knowledge_use_assessments "
            "SET rationale = 'changed' WHERE id = :id",
            {"id": result.assessment_id},
        ),
        (
            "DELETE FROM public.knowledge_use_assessments WHERE id = :id",
            {"id": result.assessment_id},
        ),
        ("TRUNCATE public.knowledge_use_assessments CASCADE", {}),
    )
    for statement, parameters in statements:
        with pytest.raises(DBAPIError) as raised:
            with database_engine.begin() as connection:
                connection.execute(text(statement), parameters)
        assert _sqlstate(raised.value) == "55000"
