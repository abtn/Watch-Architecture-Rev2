"""PostgreSQL proofs for RW4-3 TaskRuntime triage execution and replay."""

from __future__ import annotations

import hashlib
import json
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from uuid import UUID, uuid4

import pytest
from conftest import make_proposal
from sqlalchemy import Engine, event, func, select, text, update
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session, sessionmaker

from core.ingestion import IngestionService
from core.knowledge_index import SignalIndexer
from core.models import (
    Event,
    EvidenceLink,
    Hypothesis,
    KnowledgeChunk,
    Outcome,
    Signal,
    SignalDisposition,
    Task,
    Team,
    TeamPolicy,
    Thread,
)
from core.state_assessment import _timestamp
from core.task_runtime import (
    SignalTriageObservation,
    TaskNotFinalizable,
    TaskRuntime,
    TerminalObservation,
    TriageAssessmentStaleError,
)
from core.triage_receipt import record_triage_assessment_receipt


pytestmark = pytest.mark.isolated_db


def _load_matcher_helpers():
    import test_rw4_3_matcher_and_receipt as helpers

    return helpers


_MATCHER_HELPERS = _load_matcher_helpers()
SPACE_KEY = _MATCHER_HELPERS.SPACE_KEY

_COMPLETED_KEYS = {
    "schema_version",
    "from_status",
    "to_status",
    "attempt_count",
    "result_category",
    "failure_reason",
    "outcome_id",
    "observation_snapshot_ref",
    "observation_hash",
    "signal_id",
    "disposition",
    "completed_at",
}
_TRIAGE_KEYS = {
    "schema_version",
    "signal_id",
    "disposition",
    "thread_id",
    "duplicate_of_signal_id",
    "reason_code",
    "explanation",
}


def _prepare_runtime(
    session_factory: sessionmaker[Session],
    snapshot_store,
    task_id: UUID,
    *,
    runtime_factory: sessionmaker[Session] | None = None,
) -> TaskRuntime:
    with session_factory.begin() as session:
        task = session.get(Task, task_id)
        assert task is not None
        task.status = "pending"
        task.attempt_count = 0
        task.completed_at = None
    runtime = TaskRuntime(runtime_factory or session_factory, snapshot_store)
    admission = runtime.admit(task_id)
    assert admission.attempt_count == 1
    return runtime


def _duplicate_case(session_factory, snapshot_store, prerequisites) -> UUID:
    content = b"RW4-3 incoming canonical signal"
    IngestionService(session_factory, snapshot_store).ingest(
        make_proposal(prerequisites, content=content)
    )
    second_origin = f"https://example.test/duplicate/{uuid4()}"
    second_signal = _MATCHER_HELPERS._seed_attested_signal(
        snapshot_store,
        session_factory,
        team_id=prerequisites.team_id,
        ingest_task_id=prerequisites.task_id,
        content=content,
        origin_url=second_origin,
    )
    with session_factory.begin() as session:
        session.add(
            TeamPolicy(
                id=uuid4(),
                team_id=prerequisites.team_id,
                version=2,
                rules={
                    "sources": [
                        {
                            "origin_url": prerequisites.origin_url,
                            "source_type": prerequisites.source_type,
                        },
                        {"origin_url": second_origin, "source_type": "test_feed"},
                    ]
                },
            )
        )
    return _MATCHER_HELPERS._create_triage_task(
        session_factory,
        team_id=prerequisites.team_id,
        signal_id=second_signal.id,
    )


def _observation_from_receipt(
    task_id: UUID, payload: dict[str, object]
) -> TerminalObservation:
    selected = payload["selected_result"]
    assert isinstance(selected, dict)
    return TerminalObservation(
        task_id=task_id,
        attempt=1,
        result_category="success_signal_triaged",
        observed_at=datetime.now(timezone.utc),
        signal_triage=SignalTriageObservation(
            signal_id=UUID(str(payload["signal_id"])),
            disposition=selected["disposition"],
            thread_id=(
                UUID(selected["thread_id"])
                if selected["thread_id"] is not None
                else None
            ),
            duplicate_of_signal_id=(
                UUID(selected["duplicate_of_signal_id"])
                if selected["duplicate_of_signal_id"] is not None
                else None
            ),
            reason_code=selected["reason_code"],
            explanation="Fixture explanation preserved verbatim. ",
        ),
    )


def _receipt(
    session_factory: sessionmaker[Session], task_id: UUID
) -> dict[str, object]:
    result = record_triage_assessment_receipt(
        session_factory,
        task_id=task_id,
        attempt=1,
        expected_embedding_space_key=SPACE_KEY,
    )
    assert result.payload is not None
    return result.payload


@pytest.mark.parametrize("runtime_identity", ["watch_owner", "watch_test_app"])
@pytest.mark.parametrize("disposition", ["matched", "duplicate", "deferred"])
def test_all_dispositions_finalize_and_replay_exactly(
    runtime_identity,
    disposition,
    session_factory,
    application_session_factory,
    snapshot_store,
    prerequisites,
) -> None:
    if disposition == "matched":
        task_id, _, thread_id, _ = _MATCHER_HELPERS._base_case(
            session_factory, snapshot_store, prerequisites
        )
    elif disposition == "deferred":
        task_id, _, thread_id, _ = _MATCHER_HELPERS._base_case(
            session_factory,
            snapshot_store,
            prerequisites,
            thread_status=None,
            evidence_vector=None,
        )
        assert thread_id is None
    else:
        task_id = _duplicate_case(session_factory, snapshot_store, prerequisites)

    runtime_factory = (
        application_session_factory
        if runtime_identity == "watch_test_app"
        else session_factory
    )
    runtime = _prepare_runtime(
        session_factory,
        snapshot_store,
        task_id,
        runtime_factory=runtime_factory,
    )
    result = runtime.execute_triage_signal(
        task_id, expected_embedding_space_key=SPACE_KEY
    )
    assert result.status == "done"
    with session_factory() as session:
        task = session.get(Task, task_id)
        outcome = session.scalar(
            select(Outcome).where(
                Outcome.recorded_by_task_id == task_id,
                Outcome.outcome_type == "task_execution",
            )
        )
        disposition_row = session.scalar(
            select(SignalDisposition).where(
                SignalDisposition.decided_by_task_id == task_id
            )
        )
        completed = session.scalar(
            select(Event).where(
                Event.task_id == task_id, Event.type == "task_completed"
            )
        )
        database_now = session.scalar(select(func.clock_timestamp()))
        assert task is not None and task.status == "done"
        assert outcome is not None and outcome.observed_at is not None
        assert disposition_row is not None
        assert completed is not None
        assert task.completed_at == outcome.observed_at
        assert disposition_row.disposition == disposition
        assert disposition_row.created_at <= database_now
        assert (database_now - disposition_row.created_at).total_seconds() < 5
        assert set(completed.payload) == _COMPLETED_KEYS
        assert type(completed.payload["schema_version"]) is int
        assert completed.payload["result_category"] == "success_signal_triaged"
        assert completed.payload["completed_at"] == _timestamp(task.completed_at)
        assert completed.payload["signal_id"] == str(disposition_row.signal_id)
        assert completed.payload["disposition"] == disposition
        snapshot = json.loads(
            snapshot_store.read(outcome.observation_snapshot_ref).decode("utf-8")
        )
        assert set(snapshot["signal_triage"]) == _TRIAGE_KEYS
        assert snapshot["signal_triage"]["disposition"] == disposition
        assert snapshot["signal_triage"]["explanation"] == (
            "Matched an eligible active Thread."
            if disposition == "matched"
            else (
                "Duplicate of the canonical Team Signal."
                if disposition == "duplicate"
                else "Triage deferred: no_eligible_thread."
            )
        )

    if disposition == "matched":
        assert thread_id is not None
        with session_factory.begin() as session:
            session.execute(
                update(Thread)
                .where(Thread.id == thread_id)
                .values(status="resolved")
            )
    replay = runtime.execute_triage_signal(task_id)
    assert replay.replayed is True
    assert replay.outcome_id == result.outcome_id


def test_finalization_without_committed_receipt_fails_closed(
    session_factory, snapshot_store, prerequisites
) -> None:
    task_id, _, thread_id, _ = _MATCHER_HELPERS._base_case(
        session_factory, snapshot_store, prerequisites
    )
    assert thread_id is not None
    runtime = _prepare_runtime(session_factory, snapshot_store, task_id)
    observation = TerminalObservation(
        task_id=task_id,
        attempt=1,
        result_category="success_signal_triaged",
        observed_at=datetime.now(timezone.utc),
        signal_triage=SignalTriageObservation(
            signal_id=_signal_id(session_factory, task_id),
            disposition="matched",
            thread_id=thread_id,
            explanation="No receipt must not finalize.",
        ),
    )
    with pytest.raises(TaskNotFinalizable, match="triage_assessment_receipt_missing"):
        runtime.finalize(observation)
    with session_factory() as session:
        task = session.get(Task, task_id)
        assert task is not None and task.status == "running"
        assert session.scalar(
            select(func.count(SignalDisposition.id)).where(
                SignalDisposition.decided_by_task_id == task_id
            )
        ) == 0
        assert session.scalar(
            select(func.count(Outcome.id)).where(
                Outcome.recorded_by_task_id == task_id
            )
        ) == 0
        assert session.scalar(
            select(func.count(Event.id)).where(
                Event.task_id == task_id, Event.type == "task_completed"
            )
        ) == 0


def _signal_id(session_factory: sessionmaker[Session], task_id: UUID) -> UUID:
    with session_factory() as session:
        task = session.get(Task, task_id)
        assert task is not None and task.signal_id is not None
        return task.signal_id


def test_matching_pins_superseded_is_terminal_and_writes_no_disposition(
    session_factory, snapshot_store, prerequisites
) -> None:
    task_id, _, _, _ = _MATCHER_HELPERS._base_case(
        session_factory, snapshot_store, prerequisites
    )
    runtime = _prepare_runtime(session_factory, snapshot_store, task_id)
    result = runtime.execute_triage_signal(
        task_id, expected_embedding_space_key="sha256:" + "0" * 64
    )
    assert result.status == "failed"
    with session_factory() as session:
        task = session.get(Task, task_id)
        failed = session.scalar(
            select(Event).where(
                Event.task_id == task_id, Event.type == "task_failed"
            )
        )
        assert task is not None and task.status == "failed"
        assert failed is not None
        assert failed.payload["failure_reason"] == "matching_pins_superseded"
        assert session.scalar(
            select(func.count(SignalDisposition.id)).where(
                SignalDisposition.decided_by_task_id == task_id
            )
        ) == 0


def test_incoming_projection_unavailable_is_technical_failure(
    session_factory, snapshot_store, prerequisites
) -> None:
    task_id, _, _, _ = _MATCHER_HELPERS._base_case(
        session_factory,
        snapshot_store,
        prerequisites,
        incoming_chunks=False,
    )
    runtime = _prepare_runtime(session_factory, snapshot_store, task_id)
    result = runtime.execute_triage_signal(
        task_id, expected_embedding_space_key=SPACE_KEY
    )
    assert result.status == "failed"
    with session_factory() as session:
        task = session.get(Task, task_id)
        assert task is not None and task.status == "failed"
        assert session.scalar(
            select(func.count(SignalDisposition.id)).where(
                SignalDisposition.decided_by_task_id == task_id
            )
        ) == 0


def test_interrupted_task_recovers_from_receipt_without_rescoring(
    session_factory, snapshot_store, prerequisites, monkeypatch
) -> None:
    task_id, _, _, _ = _MATCHER_HELPERS._base_case(
        session_factory, snapshot_store, prerequisites
    )
    runtime = _prepare_runtime(session_factory, snapshot_store, task_id)
    _receipt(session_factory, task_id)
    with session_factory() as session:
        started = session.scalar(
            select(Event.created_at).where(
                Event.task_id == task_id, Event.type == "task_started"
            )
        )
    assert isinstance(started, datetime)

    def fail_if_scored(*args, **kwargs):
        raise AssertionError("recovery reran similarity instead of using receipt")

    monkeypatch.setattr(
        "core.triage_receipt.cosine_similarity_decimal", fail_if_scored
    )
    recovered = runtime.recover_interrupted(
        now=started + timedelta(seconds=61)
    )
    assert recovered.completed == (task_id,)
    with session_factory() as session:
        task = session.get(Task, task_id)
        assert task is not None and task.status == "done"
        assert session.scalar(
            select(func.count(SignalDisposition.id)).where(
                SignalDisposition.decided_by_task_id == task_id
            )
        ) == 1


def test_membership_drift_aborts_before_signal_lock_or_projection_read(
    session_factory,
    snapshot_store,
    prerequisites,
    database_engine: Engine,
    monkeypatch,
) -> None:
    task_id, _, _, _ = _MATCHER_HELPERS._base_case(
        session_factory, snapshot_store, prerequisites
    )
    runtime = _prepare_runtime(session_factory, snapshot_store, task_id)
    original = __import__(
        "core.triage_receipt", fromlist=["record_triage_assessment_receipt"]
    ).record_triage_assessment_receipt
    transaction_two = False
    observed = {"signal_share": 0, "knowledge_chunks": 0}

    def receipt_then_add_thread(*args, **kwargs):
        nonlocal transaction_two
        result = original(*args, **kwargs)
        transaction_two = True
        with session_factory() as session:
            request_event = session.scalar(
                select(Event).where(
                    Event.task_id == task_id,
                    Event.type == "triage_signal_requested",
                )
            )
            hypothesis = session.scalar(select(Hypothesis))
            assert request_event is not None and hypothesis is not None
            as_of_value = request_event.payload["as_of"]
        as_of = datetime.fromisoformat(as_of_value)
        backdated_at = as_of - timedelta(seconds=1)
        snapshot_ref, content_hash = snapshot_store.put(
            b"RW4-3 S3 evidence added after receipt commit"
        )
        signal_id = uuid4()
        origin_url = prerequisites.origin_url
        with session_factory.begin() as session:
            session.scalar(
                select(Task)
                .where(Task.id == prerequisites.task_id)
                .with_for_update()
            )
            session.scalar(
                select(Team)
                .where(Team.id == prerequisites.team_id)
                .with_for_update()
            )
            session.add(
                Signal(
                    id=signal_id,
                    domain="test_domain",
                    source_type=prerequisites.source_type,
                    origin_url=origin_url,
                    fetched_at=backdated_at,
                    content_hash=content_hash,
                    snapshot_ref=snapshot_ref,
                )
            )
            session.flush()
            session.add(
                Event(
                    id=uuid4(),
                    task_id=prerequisites.task_id,
                    type="signal_ingested",
                    payload={
                        "origin_url": origin_url,
                        "source_type": prerequisites.source_type,
                        "content_hash": content_hash,
                        "signal_id": str(signal_id),
                        "snapshot_ref": snapshot_ref,
                    },
                    created_at=backdated_at,
                )
            )
            session.flush()
            session.add(
                EvidenceLink(
                    id=uuid4(),
                    team_id=prerequisites.team_id,
                    subject_kind="hypothesis",
                    hypothesis_id=hypothesis.id,
                    originating_task_id=prerequisites.task_id,
                    source_kind="signal",
                    signal_id=signal_id,
                    snapshot_ref=snapshot_ref,
                    snapshot_hash=content_hash,
                    stance="supports",
                    reference_key=f"rw4-3-late-evidence:{signal_id}",
                    created_at=backdated_at,
                )
            )
        return result

    def observe_fence(
        conn, cursor, statement, parameters, context, executemany
    ) -> None:
        if not transaction_two:
            return
        sql = statement.lower()
        if "from signals" in sql and "for share" in sql:
            observed["signal_share"] += 1
        if "from knowledge_chunks" in sql:
            observed["knowledge_chunks"] += 1

    monkeypatch.setattr(
        "core.triage_receipt.record_triage_assessment_receipt",
        receipt_then_add_thread,
    )
    event.listen(database_engine, "before_cursor_execute", observe_fence)
    try:
        result = runtime.execute_triage_signal(
            task_id, expected_embedding_space_key=SPACE_KEY
        )
    finally:
        event.remove(database_engine, "before_cursor_execute", observe_fence)
    assert result.status == "failed"
    assert observed == {"signal_share": 0, "knowledge_chunks": 0}
    with session_factory() as session:
        task = session.get(Task, task_id)
        failed = session.scalar(
            select(Event).where(
                Event.task_id == task_id, Event.type == "task_failed"
            )
        )
        assert task is not None and task.status == "failed"
        assert failed is not None
        assert failed.payload["failure_reason"] == "assessment_receipt_stale"
        assert session.scalar(
            select(func.count(SignalDisposition.id)).where(
                SignalDisposition.decided_by_task_id == task_id
            )
        ) == 0
        assert session.scalar(
            select(func.count(Event.id)).where(
                Event.task_id == task_id, Event.type == "task_completed"
            )
        ) == 0


def test_confidence_only_decay_does_not_stale_receipt(
    session_factory, snapshot_store, prerequisites
) -> None:
    task_id, _, thread_id, _ = _MATCHER_HELPERS._base_case(
        session_factory, snapshot_store, prerequisites
    )
    assert thread_id is not None
    runtime = _prepare_runtime(session_factory, snapshot_store, task_id)
    payload = _receipt(session_factory, task_id)
    with session_factory.begin() as session:
        task = session.get(Task, task_id)
        assert task is not None
        session.scalar(
            select(Task).where(Task.id == task_id).with_for_update()
        )
        session.scalar(
            select(Team).where(Team.id == task.team_id).with_for_update()
        )
        session.scalar(
            select(Thread).where(Thread.id == thread_id).with_for_update()
        )
        hypothesis = session.scalar(
            select(Hypothesis)
            .where(Hypothesis.thread_id == thread_id)
            .with_for_update()
        )
        assert hypothesis is not None
        hypothesis.confidence = "low"
        hypothesis.last_touched_at = datetime.now(timezone.utc)
    result = runtime.finalize(_observation_from_receipt(task_id, payload))
    assert result.status == "done"


@pytest.mark.parametrize("projection_drift", ["vector", "text"])
def test_projection_vector_or_text_drift_maps_to_assessment_receipt_stale(
    projection_drift, session_factory, snapshot_store, prerequisites
) -> None:
    task_id, _, _, _ = _MATCHER_HELPERS._base_case(
        session_factory, snapshot_store, prerequisites
    )
    runtime = _prepare_runtime(session_factory, snapshot_store, task_id)
    _receipt(session_factory, task_id)
    with session_factory.begin() as session:
        task = session.get(Task, task_id)
        assert task is not None and task.signal_id is not None
        signal_id = task.signal_id
        session.scalar(
            select(Signal)
            .where(Signal.id == signal_id)
            .with_for_update()
        )
        chunk = session.scalar(
            select(KnowledgeChunk).where(
                KnowledgeChunk.signal_id == signal_id
            )
        )
        assert chunk is not None
        if projection_drift == "vector":
            chunk.embedding = [0.0, 1.0]
        else:
            changed_text = "RW4-3 changed projection text"
            chunk.chunk_text = changed_text
            chunk.chunk_hash = "sha256:" + hashlib.sha256(
                changed_text.encode("utf-8")
            ).hexdigest()
    result = runtime.execute_triage_signal(
        task_id, expected_embedding_space_key=SPACE_KEY
    )
    assert result.status == "failed"
    with session_factory() as session:
        failed = session.scalar(
            select(Event).where(
                Event.task_id == task_id, Event.type == "task_failed"
            )
        )
        assert failed is not None
        assert failed.payload["failure_reason"] == "assessment_receipt_stale"


def test_snapshot_tampering_fails_closed_on_replay(
    session_factory, snapshot_store, prerequisites, monkeypatch
) -> None:
    task_id, _, _, _ = _MATCHER_HELPERS._base_case(
        session_factory, snapshot_store, prerequisites
    )
    runtime = _prepare_runtime(session_factory, snapshot_store, task_id)
    result = runtime.execute_triage_signal(
        task_id, expected_embedding_space_key=SPACE_KEY
    )
    assert result.status == "done"
    original_read = snapshot_store.read

    def tampered_read(snapshot_ref: str) -> bytes:
        return original_read(snapshot_ref) + b" "

    monkeypatch.setattr(snapshot_store, "read", tampered_read)
    with pytest.raises(TaskNotFinalizable):
        runtime.execute_triage_signal(task_id)


def test_receipt_then_indexer_projection_rebuild_is_stale(
    session_factory, snapshot_store, prerequisites
) -> None:
    task_id, _, _, evidence_id = _MATCHER_HELPERS._base_case(
        session_factory, snapshot_store, prerequisites
    )
    assert evidence_id is not None
    runtime = _prepare_runtime(session_factory, snapshot_store, task_id)
    _receipt(session_factory, task_id)
    with session_factory.begin() as session:
        session.scalar(
            select(Signal).where(Signal.id == evidence_id).with_for_update()
        )
        session.execute(
            update(KnowledgeChunk)
            .where(KnowledgeChunk.signal_id == evidence_id)
            .values(chunking_version="old-fixture-version")
        )
    SignalIndexer(
        session_factory, snapshot_store, _MATCHER_HELPERS._FixedEmbeddingProvider()
    ).index_signal(evidence_id)
    result = runtime.execute_triage_signal(
        task_id, expected_embedding_space_key=SPACE_KEY
    )
    assert result.status == "failed"
    with session_factory() as session:
        failed = session.scalar(
            select(Event).where(
                Event.task_id == task_id, Event.type == "task_failed"
            )
        )
        assert failed is not None
        assert failed.payload["failure_reason"] == "assessment_receipt_stale"


def test_finalizer_signal_share_blocks_indexer_until_commit(
    session_factory,
    snapshot_store,
    prerequisites,
    database_engine: Engine,
) -> None:
    task_id, incoming_id, _, evidence_id = _MATCHER_HELPERS._base_case(
        session_factory, snapshot_store, prerequisites
    )
    assert evidence_id is not None
    trailing_signal_id = max(incoming_id, evidence_id)
    runtime = _prepare_runtime(session_factory, snapshot_store, task_id)
    payload = _receipt(session_factory, task_id)
    observation = _observation_from_receipt(task_id, payload)
    finalizer_locked = threading.Event()
    release_finalizer = threading.Event()
    indexer_waiting = threading.Event()

    def hold_finalizer_share(
        conn, cursor, statement, parameters, context, executemany
    ) -> None:
        if (
            threading.current_thread().name.startswith("rw43-finalizer")
            and "from signals" in statement.lower()
            and "for share" in statement.lower()
            and str(trailing_signal_id) in str(parameters)
        ):
            finalizer_locked.set()
            assert release_finalizer.wait(10)

    def observe_indexer_update(
        conn, cursor, statement, parameters, context, executemany
    ) -> None:
        if (
            threading.current_thread().name.startswith("rw43-indexer")
            and "from signals" in statement.lower()
            and "for update" in statement.lower()
            and str(trailing_signal_id) in str(parameters)
        ):
            indexer_waiting.set()

    event.listen(database_engine, "after_cursor_execute", hold_finalizer_share)
    event.listen(database_engine, "before_cursor_execute", observe_indexer_update)
    try:
        with ThreadPoolExecutor(
            max_workers=1, thread_name_prefix="rw43-finalizer"
        ) as finalizer_pool:
            finalizer_future = finalizer_pool.submit(runtime.finalize, observation)
            assert finalizer_locked.wait(10)
            with ThreadPoolExecutor(
                max_workers=1, thread_name_prefix="rw43-indexer"
            ) as indexer_pool:
                indexer_future = indexer_pool.submit(
                    SignalIndexer(
                        session_factory,
                        snapshot_store,
                        _MATCHER_HELPERS._FixedEmbeddingProvider(),
                    ).index_signal,
                    trailing_signal_id,
                )
                waiting = indexer_waiting.wait(5)
                if not waiting and indexer_future.done():
                    indexer_future.result()
                assert waiting
                time.sleep(0.15)
                assert not indexer_future.done()
                release_finalizer.set()
                assert finalizer_future.result(timeout=10).status == "done"
                indexer_future.result(timeout=10)
    finally:
        release_finalizer.set()
        event.remove(database_engine, "after_cursor_execute", hold_finalizer_share)
        event.remove(database_engine, "before_cursor_execute", observe_indexer_update)


def test_thread_domain_update_before_finalizer_lock_refreshes_and_stales(
    session_factory,
    snapshot_store,
    prerequisites,
    database_engine: Engine,
) -> None:
    task_id, _, thread_id, _ = _MATCHER_HELPERS._base_case(
        session_factory, snapshot_store, prerequisites
    )
    assert thread_id is not None
    runtime = _prepare_runtime(session_factory, snapshot_store, task_id)
    payload = _receipt(session_factory, task_id)
    observation = _observation_from_receipt(task_id, payload)
    finalizer_at_thread_lock = threading.Event()
    allow_thread_lock = threading.Event()

    def pause_before_thread_lock(
        conn, cursor, statement, parameters, context, executemany
    ) -> None:
        if (
            threading.current_thread().name.startswith("rw43-finalizer")
            and "from threads" in statement.lower()
            and "for no key update" in statement.lower()
            and str(thread_id) in str(parameters)
        ):
            finalizer_at_thread_lock.set()
            assert allow_thread_lock.wait(10)

    event.listen(database_engine, "before_cursor_execute", pause_before_thread_lock)
    try:
        with ThreadPoolExecutor(
            max_workers=1, thread_name_prefix="rw43-finalizer"
        ) as pool:
            future = pool.submit(runtime.finalize, observation)
            assert finalizer_at_thread_lock.wait(10)
            with session_factory.begin() as session:
                session.execute(
                    update(Thread)
                    .where(Thread.id == thread_id)
                    .values(domain="changed-before-finalizer-lock")
                )
            allow_thread_lock.set()
            with pytest.raises(TriageAssessmentStaleError):
                future.result(timeout=10)
    finally:
        allow_thread_lock.set()
        event.remove(database_engine, "before_cursor_execute", pause_before_thread_lock)
    with session_factory() as session:
        assert session.scalar(
            select(func.count(SignalDisposition.id)).where(
                SignalDisposition.decided_by_task_id == task_id
            )
        ) == 0


def test_thread_domain_update_after_finalizer_lock_fails_23514(
    session_factory,
    snapshot_store,
    prerequisites,
    database_engine: Engine,
) -> None:
    task_id, _, thread_id, _ = _MATCHER_HELPERS._base_case(
        session_factory, snapshot_store, prerequisites
    )
    assert thread_id is not None
    runtime = _prepare_runtime(session_factory, snapshot_store, task_id)
    payload = _receipt(session_factory, task_id)
    observation = _observation_from_receipt(task_id, payload)
    finalizer_locked_thread = threading.Event()
    release_finalizer = threading.Event()
    updater_started = threading.Event()

    def hold_finalizer_thread(
        conn, cursor, statement, parameters, context, executemany
    ) -> None:
        if (
            threading.current_thread().name.startswith("rw43-finalizer")
            and "from threads" in statement.lower()
            and "for no key update" in statement.lower()
            and str(thread_id) in str(parameters)
        ):
            finalizer_locked_thread.set()
            assert release_finalizer.wait(10)

    def observe_domain_update(
        conn, cursor, statement, parameters, context, executemany
    ) -> None:
        if (
            threading.current_thread().name.startswith("rw43-domain-updater")
            and statement.lstrip().lower().startswith("update threads")
        ):
            updater_started.set()

    event.listen(database_engine, "after_cursor_execute", hold_finalizer_thread)
    event.listen(database_engine, "before_cursor_execute", observe_domain_update)
    try:
        with ThreadPoolExecutor(
            max_workers=1, thread_name_prefix="rw43-finalizer"
        ) as finalizer_pool:
            finalizer_future = finalizer_pool.submit(runtime.finalize, observation)
            assert finalizer_locked_thread.wait(10)
            with ThreadPoolExecutor(
                max_workers=1, thread_name_prefix="rw43-domain-updater"
            ) as updater_pool:
                def update_domain() -> None:
                    with session_factory.begin() as session:
                        session.execute(
                            update(Thread)
                            .where(Thread.id == thread_id)
                            .values(domain="must-be-rejected")
                        )

                updater_future = updater_pool.submit(update_domain)
                assert updater_started.wait(5)
                time.sleep(0.15)
                assert not updater_future.done()
                release_finalizer.set()
                assert finalizer_future.result(timeout=10).status == "done"
                with pytest.raises(DBAPIError) as error:
                    updater_future.result(timeout=10)
                sqlstate = getattr(error.value.orig, "sqlstate", None) or getattr(
                    error.value.orig, "pgcode", None
                )
                assert sqlstate == "23514"
    finally:
        release_finalizer.set()
        event.remove(database_engine, "after_cursor_execute", hold_finalizer_thread)
        event.remove(database_engine, "before_cursor_execute", observe_domain_update)


def test_surrogate_chunk_id_rebuild_preserves_projection_fingerprint(
    session_factory, snapshot_store, prerequisites
) -> None:
    task_id, _, _, evidence_id = _MATCHER_HELPERS._base_case(
        session_factory, snapshot_store, prerequisites
    )
    assert evidence_id is not None
    runtime = _prepare_runtime(session_factory, snapshot_store, task_id)
    payload = _receipt(session_factory, task_id)
    with session_factory.begin() as session:
        session.scalar(
            select(Signal).where(Signal.id == evidence_id).with_for_update()
        )
        old = session.scalar(
            select(KnowledgeChunk).where(
                KnowledgeChunk.signal_id == evidence_id
            )
        )
        assert old is not None
        replacement = KnowledgeChunk(
            id=uuid4(),
            signal_id=old.signal_id,
            chunk_index=old.chunk_index,
            chunk_text=old.chunk_text,
            chunk_hash=old.chunk_hash,
            source_snapshot_ref=old.source_snapshot_ref,
            source_content_hash=old.source_content_hash,
            chunking_version=old.chunking_version,
            embedding=list(old.embedding),
            embedding_provider=old.embedding_provider,
            embedding_model=old.embedding_model,
            embedding_revision=old.embedding_revision,
            embedding_configuration=old.embedding_configuration,
            embedding_dimensions=old.embedding_dimensions,
            embedding_space_key=old.embedding_space_key,
        )
        session.delete(old)
        session.flush()
        session.add(replacement)
    result = runtime.finalize(_observation_from_receipt(task_id, payload))
    assert result.status == "done"


@pytest.mark.parametrize(
    "tamper", ["signal_disposition", "task_completed", "completed_at"]
)
def test_replay_rejects_terminal_record_tampering(
    tamper,
    session_factory,
    snapshot_store,
    prerequisites,
    database_engine: Engine,
) -> None:
    task_id, _, _, _ = _MATCHER_HELPERS._base_case(
        session_factory, snapshot_store, prerequisites
    )
    runtime = _prepare_runtime(session_factory, snapshot_store, task_id)
    result = runtime.execute_triage_signal(
        task_id, expected_embedding_space_key=SPACE_KEY
    )
    assert result.status == "done"

    with database_engine.begin() as connection:
        connection.exec_driver_sql("SET LOCAL ROLE watch_owner")
        if tamper == "signal_disposition":
            connection.exec_driver_sql(
                "ALTER TABLE public.signal_dispositions DISABLE TRIGGER USER"
            )
            connection.execute(
                text(
                    """
                    UPDATE public.signal_dispositions
                    SET disposition = 'deferred',
                        thread_id = NULL,
                        reason_code = 'no_eligible_thread'
                    WHERE decided_by_task_id = :task_id
                    """
                ),
                {"task_id": task_id},
            )
            connection.exec_driver_sql(
                "ALTER TABLE public.signal_dispositions ENABLE TRIGGER USER"
            )
        elif tamper == "task_completed":
            connection.exec_driver_sql(
                "ALTER TABLE public.events DISABLE TRIGGER USER"
            )
            connection.execute(
                text(
                    """
                    UPDATE public.events
                    SET payload = jsonb_set(
                        payload, '{disposition}', '"deferred"'::jsonb
                    )
                    WHERE task_id = :task_id AND type = 'task_completed'
                    """
                ),
                {"task_id": task_id},
            )
            connection.exec_driver_sql(
                "ALTER TABLE public.events ENABLE TRIGGER USER"
            )
        else:
            connection.exec_driver_sql(
                "ALTER TABLE public.tasks DISABLE TRIGGER USER"
            )
            connection.execute(
                text(
                    """
                    UPDATE public.tasks
                    SET completed_at = completed_at + interval '1 second'
                    WHERE id = :task_id
                    """
                ),
                {"task_id": task_id},
            )
            connection.exec_driver_sql(
                "ALTER TABLE public.tasks ENABLE TRIGGER USER"
            )

    with pytest.raises(TaskNotFinalizable):
        runtime.execute_triage_signal(task_id)


def test_hypothesis_status_drift_stales_candidate_profile(
    session_factory, snapshot_store, prerequisites
) -> None:
    task_id, _, thread_id, _ = _MATCHER_HELPERS._base_case(
        session_factory, snapshot_store, prerequisites
    )
    assert thread_id is not None
    runtime = _prepare_runtime(session_factory, snapshot_store, task_id)
    _receipt(session_factory, task_id)
    with session_factory.begin() as session:
        task = session.get(Task, task_id)
        assert task is not None
        session.scalar(
            select(Task).where(Task.id == task_id).with_for_update()
        )
        session.scalar(
            select(Team).where(Team.id == task.team_id).with_for_update()
        )
        session.scalar(
            select(Thread).where(Thread.id == thread_id).with_for_update()
        )
        hypothesis = session.scalar(
            select(Hypothesis)
            .where(Hypothesis.thread_id == thread_id)
            .with_for_update()
        )
        assert hypothesis is not None
        hypothesis.status = "superseded"
    result = runtime.execute_triage_signal(
        task_id, expected_embedding_space_key=SPACE_KEY
    )
    assert result.status == "failed"
    with session_factory() as session:
        failed = session.scalar(
            select(Event).where(
                Event.task_id == task_id, Event.type == "task_failed"
            )
        )
        assert failed is not None
        assert failed.payload["failure_reason"] == "assessment_receipt_stale"


def test_thread_resolved_before_finalization_stales_receipt(
    session_factory, snapshot_store, prerequisites
) -> None:
    task_id, _, thread_id, _ = _MATCHER_HELPERS._base_case(
        session_factory, snapshot_store, prerequisites
    )
    assert thread_id is not None
    runtime = _prepare_runtime(session_factory, snapshot_store, task_id)
    _receipt(session_factory, task_id)
    with session_factory.begin() as session:
        session.execute(
            update(Thread)
            .where(Thread.id == thread_id)
            .values(status="resolved")
        )
    result = runtime.execute_triage_signal(
        task_id, expected_embedding_space_key=SPACE_KEY
    )
    assert result.status == "failed"
    with session_factory() as session:
        failed = session.scalar(
            select(Event).where(
                Event.task_id == task_id, Event.type == "task_failed"
            )
        )
        assert failed is not None
        assert failed.payload["failure_reason"] == "assessment_receipt_stale"
