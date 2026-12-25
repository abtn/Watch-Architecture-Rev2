"""PostgreSQL proofs for RW4-3 deterministic matching and durable receipts."""

from __future__ import annotations

import hashlib
import math
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from decimal import Decimal
from types import SimpleNamespace
from uuid import UUID, uuid4

import pytest
from conftest import make_proposal
from sqlalchemy import Engine, delete, event, func, select, text
from sqlalchemy.orm import Session, sessionmaker

from core.embeddings import EmbeddingBatch, EmbeddingSpace
from core.ingestion import IngestionService
from core.knowledge_index import CHUNKING_VERSION, SignalIndexer
from core.models import (
    Event,
    EvidenceLink,
    Hypothesis,
    KnowledgeChunk,
    Signal,
    Task,
    Team,
    TeamPolicy,
    Thread,
)
from core.triage_creation import (
    TriageSignalMatchingPins,
    build_request_event_payload,
)
from core.triage_identity import (
    TRIAGE_IDENTITY_VERSION,
    canonical_triage_task_id,
)
from core.triage_matcher import (
    HISTORICAL_MATCHER_PARAMETERS,
    MATCHER_PARAMETERS,
    MAX_CANDIDATE_THREADS,
    MAX_CHUNKS_PER_SIGNAL,
    MINIMUM_SCORE_THRESHOLD,
    SCORE_DECIMAL_PLACES,
    TRIAGE_MATCHER_ID,
    TRIAGE_MATCHER_VERSION,
    WINNER_MARGIN,
    TriageMatcherInputError,
    _select_result,
    assessment_fingerprint,
    candidate_profile_fingerprint,
    cosine_similarity_decimal,
    signal_projection_fingerprint,
    vector_fingerprint,
)
from core.triage_receipt import (
    TriageAssessmentResult,
    TriageIncomingProjectionUnavailable,
    TriageReceiptCorrupt,
    _insert_receipt,
    _lock_signal,
    _Request,
    record_triage_assessment_receipt,
)

pytestmark = pytest.mark.isolated_db

SPACE = EmbeddingSpace(
    provider="fixture",
    model="rw4-3-fixture",
    revision="v1",
    dimensions=2,
    configuration="rw4-3-fixture-v1",
)
SPACE_KEY = SPACE.key
PINS = TriageSignalMatchingPins(
    schema_version=1,
    matcher_id=TRIAGE_MATCHER_ID,
    matcher_version=TRIAGE_MATCHER_VERSION,
    embedding_space_key=SPACE_KEY,
    chunking_version=CHUNKING_VERSION,
)
TASK_BUDGET = {
    "max_tool_calls": 0,
    "max_cost_usd": 0.0,
    "deadline_seconds": 60,
}


def _hash(content: bytes) -> str:
    return "sha256:" + hashlib.sha256(content).hexdigest()


def _seed_attested_signal(
    snapshot_store,
    session_factory: sessionmaker[Session],
    *,
    team_id: UUID,
    ingest_task_id: UUID,
    content: bytes,
    origin_url: str,
) -> Signal:
    snapshot_ref, content_hash = snapshot_store.put(content)
    signal_id = uuid4()
    with session_factory.begin() as session:
        team = session.get(Team, team_id)
        assert team is not None
        policy = session.scalar(
            select(TeamPolicy)
            .where(TeamPolicy.team_id == team_id)
            .order_by(TeamPolicy.version.desc())
            .limit(1)
        )
        assert policy is not None
        sources = list(policy.rules.get("sources", []))
        if not any(
            row.get("origin_url") == origin_url
            and row.get("source_type") == "test_feed"
            for row in sources
        ):
            sources.append(
                {"origin_url": origin_url, "source_type": "test_feed"}
            )
            policy.rules = {**policy.rules, "sources": sources}
        signal = Signal(
            id=signal_id,
            domain=team.domain,
            source_type="test_feed",
            origin_url=origin_url,
            fetched_at=datetime.now(timezone.utc),
            content_hash=content_hash,
            snapshot_ref=snapshot_ref,
        )
        session.add(signal)
        session.flush()
        session.add(
            Event(
                id=uuid4(),
                task_id=ingest_task_id,
                type="signal_ingested",
                payload={
                    "origin_url": origin_url,
                    "source_type": "test_feed",
                    "content_hash": content_hash,
                    "signal_id": str(signal_id),
                    "snapshot_ref": snapshot_ref,
                },
                created_at=datetime.now(timezone.utc),
            )
        )
        session.flush()
    with session_factory() as session:
        result = session.get(Signal, signal_id)
        witness = session.scalar(
            select(Event).where(
                Event.task_id == ingest_task_id,
                Event.type == "signal_ingested",
                Event.payload["signal_id"].astext == str(signal_id),
            )
        )
        assert result is not None
        assert witness is not None and witness.intake_witness_version == 1
        return result


def _add_chunk(
    session_factory: sessionmaker[Session],
    signal: Signal,
    vector: tuple[float, float],
    *,
    chunk_index: int = 0,
    chunking_version: str = CHUNKING_VERSION,
    space_key: str = SPACE_KEY,
) -> None:
    chunk_text = f"fixture chunk {signal.id} {chunk_index}"
    with session_factory.begin() as session:
        session.add(
            KnowledgeChunk(
                id=uuid4(),
                signal_id=signal.id,
                chunk_index=chunk_index,
                chunk_text=chunk_text,
                chunk_hash=_hash(chunk_text.encode("utf-8")),
                source_snapshot_ref=signal.snapshot_ref,
                source_content_hash=signal.content_hash,
                chunking_version=chunking_version,
                embedding=list(vector),
                embedding_provider=SPACE.provider,
                embedding_model=SPACE.model,
                embedding_revision=SPACE.revision,
                embedding_configuration=SPACE.configuration,
                embedding_dimensions=2,
                embedding_space_key=space_key,
            )
        )


def _add_profile(
    session_factory: sessionmaker[Session],
    *,
    team_id: UUID,
    ingest_task_id: UUID,
    evidence_signal: Signal | None,
    status: str = "active",
    stance: str = "supports",
    snapshot_pair: bool = True,
    thread_id: UUID | None = None,
) -> tuple[UUID, UUID, UUID | None]:
    thread_id = thread_id or uuid4()
    hypothesis_id = uuid4()
    link_id: UUID | None = None
    with session_factory.begin() as session:
        session.add(
            Thread(
                id=thread_id,
                team_id=team_id,
                domain="test_domain",
                title=f"Fixture Thread {thread_id}",
                status=status,
            )
        )
        session.flush()
        session.add(
            Hypothesis(
                id=hypothesis_id,
                team_id=team_id,
                thread_id=thread_id,
                statement="Fixture hypothesis for deterministic matcher",
                status="active",
                confidence="high",
            )
        )
        session.flush()
        if evidence_signal is not None:
            link_id = uuid4()
            session.add(
                EvidenceLink(
                    id=link_id,
                    team_id=team_id,
                    subject_kind="hypothesis",
                    hypothesis_id=hypothesis_id,
                    originating_task_id=ingest_task_id,
                    source_kind="signal",
                    signal_id=evidence_signal.id,
                    snapshot_ref=(
                        evidence_signal.snapshot_ref if snapshot_pair else None
                    ),
                    snapshot_hash=(
                        evidence_signal.content_hash if snapshot_pair else None
                    ),
                    stance=stance,
                    reference_key=f"rw4-3-fixture:{link_id}",
                )
            )
    return thread_id, hypothesis_id, link_id


def _create_triage_task(
    session_factory: sessionmaker[Session],
    *,
    team_id: UUID,
    signal_id: UUID,
    pins: TriageSignalMatchingPins = PINS,
) -> UUID:
    with session_factory.begin() as session:
        team = session.get(Team, team_id)
        signal = session.get(Signal, signal_id)
        policy = session.scalar(
            select(TeamPolicy)
            .where(TeamPolicy.team_id == team_id)
            .order_by(TeamPolicy.version.desc())
            .limit(1)
        )
        assert team is not None and signal is not None and policy is not None
        task_id = canonical_triage_task_id(team_id, signal_id)
        as_of = session.scalar(select(func.clock_timestamp()))
        assert isinstance(as_of, datetime)
        payload = build_request_event_payload(
            task_id=task_id,
            team_id=team_id,
            signal_id=signal_id,
            signal_snapshot_ref=signal.snapshot_ref,
            signal_content_hash=signal.content_hash,
            as_of=as_of,
            team_revision_watermark=team.world_memory_revision,
            policy_version=policy.version,
            requested_by_principal="rw4-3-test:assessment",
            matching_pins=pins,
        )
        session.add(
            Task(
                id=task_id,
                team_id=team_id,
                task_type="triage_signal",
                signal_id=signal_id,
                identity_version=TRIAGE_IDENTITY_VERSION,
                status="running",
                attempt_count=1,
                policy_version=policy.version,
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
        session.add(
            Event(
                id=uuid4(),
                task_id=task_id,
                type="triage_signal_requested",
                payload=payload,
                created_at=as_of,
            )
        )
    return task_id


def _base_case(
    session_factory: sessionmaker[Session],
    snapshot_store,
    prerequisites,
    *,
    incoming_chunks: bool = True,
    thread_status: str | None = "active",
    evidence_vector: tuple[float, float] | None = (1.0, 0.0),
    stance: str = "supports",
    snapshot_pair: bool = True,
) -> tuple[UUID, UUID, UUID | None, UUID | None]:
    incoming_result = IngestionService(
        session_factory, snapshot_store
    ).ingest(
        make_proposal(
            prerequisites,
            content=b"RW4-3 incoming canonical signal",
        )
    )
    with session_factory() as session:
        incoming_signal = session.get(Signal, incoming_result.signal_id)
        assert incoming_signal is not None
    if incoming_chunks:
        _add_chunk(session_factory, incoming_signal, (1.0, 0.0))

    evidence_signal: Signal | None = None
    if evidence_vector is not None:
        evidence_signal = _seed_attested_signal(
            snapshot_store,
            session_factory,
            team_id=prerequisites.team_id,
            ingest_task_id=prerequisites.task_id,
            content=f"RW4-3 historical evidence signal {uuid4()}".encode("utf-8"),
            origin_url=f"https://example.test/evidence/{uuid4()}",
        )
        _add_chunk(session_factory, evidence_signal, evidence_vector)

    thread_id: UUID | None = None
    if thread_status is not None:
        thread_id, _, _ = _add_profile(
            session_factory,
            team_id=prerequisites.team_id,
            ingest_task_id=prerequisites.task_id,
            evidence_signal=evidence_signal,
            status=thread_status,
            stance=stance,
            snapshot_pair=snapshot_pair,
        )
    task_id = _create_triage_task(
        session_factory,
        team_id=prerequisites.team_id,
        signal_id=incoming_signal.id,
    )
    return task_id, incoming_signal.id, thread_id, (
        evidence_signal.id if evidence_signal is not None else None
    )


def _add_other_team_and_ingest_task(
    session_factory: sessionmaker[Session], origin_url: str
) -> tuple[UUID, UUID]:
    team_id, policy_id, task_id = (uuid4() for _ in range(3))
    with session_factory.begin() as session:
        session.add(Team(id=team_id, domain="test_domain", status="active"))
        session.flush()
        session.add(
            TeamPolicy(
                id=policy_id,
                team_id=team_id,
                version=1,
                rules={
                    "sources": [
                        {"origin_url": origin_url, "source_type": "test_feed"}
                    ]
                },
            )
        )
        session.flush()
        session.add(
            Task(
                id=task_id,
                team_id=team_id,
                task_type="ingest_source",
                status="running",
                policy_version=1,
                allowed_writes=["Signal"],
                budget=dict(TASK_BUDGET),
            )
        )
    return team_id, task_id


def _seed_null_witness_signal(
    database_engine: Engine,
    session_factory: sessionmaker[Session],
    *,
    team_id: UUID,
    task_id: UUID,
    content: bytes,
    origin_url: str,
) -> Signal:
    content_hash = _hash(content)
    snapshot_ref = f"snap://sha256/{content_hash.removeprefix('sha256:')}"
    signal_id, event_id = uuid4(), uuid4()
    with session_factory.begin() as session:
        team = session.get(Team, team_id)
        assert team is not None
        session.add(
            Signal(
                id=signal_id,
                domain=team.domain,
                source_type="test_feed",
                origin_url=origin_url,
                fetched_at=datetime.now(timezone.utc),
                content_hash=content_hash,
                snapshot_ref=snapshot_ref,
            )
        )
    with database_engine.begin() as connection:
        connection.exec_driver_sql("SET LOCAL ROLE watch_owner")
        connection.exec_driver_sql(
            "ALTER TABLE public.events "
            "DISABLE TRIGGER trg_events_rw4_intake_attestation"
        )
        connection.execute(
            text(
                """
                INSERT INTO public.events (
                    id, task_id, type, payload, created_at,
                    intake_witness_version
                )
                VALUES (
                    :id, :task_id, 'signal_ingested', CAST(:payload AS jsonb),
                    :created_at, NULL
                )
                """
            ),
            {
                "id": event_id,
                "task_id": task_id,
                "payload": (
                    '{"origin_url":"' + origin_url + '",'
                    '"source_type":"test_feed",'
                    '"content_hash":"' + content_hash + '",'
                    '"signal_id":"' + str(signal_id) + '",'
                    '"snapshot_ref":"' + snapshot_ref + '"}'
                ),
                "created_at": datetime.now(timezone.utc),
            },
        )
        connection.exec_driver_sql(
            "ALTER TABLE public.events "
            "ENABLE TRIGGER trg_events_rw4_intake_attestation"
        )
    with session_factory() as session:
        witness = session.get(Event, event_id)
        assert witness is not None and witness.intake_witness_version is None
        signal = session.get(Signal, signal_id)
        assert signal is not None
        return signal


def test_vector_fingerprint_and_cosine_are_float32_canonical() -> None:
    assert vector_fingerprint([1.0, 0.5]) == vector_fingerprint(
        [1.0 + 1e-10, 0.5]
    )
    assert cosine_similarity_decimal([1.0, 0.0], [1.0, 0.0]) == Decimal("1.000000")
    assert cosine_similarity_decimal([1.0, 0.0], [0.0, 1.0]) == Decimal("0.000000")
    assert MINIMUM_SCORE_THRESHOLD == Decimal("0.575000")
    assert MATCHER_PARAMETERS["minimum_threshold"] == "0.575000"
    threshold_score = cosine_similarity_decimal(
        [1.0, 0.0], (0.575, math.sqrt(1.0 - 0.575**2))
    )
    below_threshold_score = cosine_similarity_decimal(
        [1.0, 0.0], (0.574999, math.sqrt(1.0 - 0.574999**2))
    )
    assert threshold_score == Decimal("0.575000")
    assert threshold_score >= MINIMUM_SCORE_THRESHOLD
    assert below_threshold_score == Decimal("0.574999")
    assert below_threshold_score < MINIMUM_SCORE_THRESHOLD
    assert WINNER_MARGIN == Decimal("0.050000")
    assert SCORE_DECIMAL_PLACES == 6
    with pytest.raises(TriageMatcherInputError, match="triage_chunk_zero_norm_vector"):
        vector_fingerprint([0.0, 0.0])
    with pytest.raises(TriageMatcherInputError, match="triage_chunk_zero_norm_vector"):
        cosine_similarity_decimal([0.0, 0.0], [1.0, 0.0])


def test_r8_threshold_boundary_and_frozen_winner_margin() -> None:
    top = SimpleNamespace(id=UUID(int=101), status="active")
    runner_up = SimpleNamespace(id=UUID(int=102), status="active")
    below_threshold = _select_result(
        [top],
        [{"thread_id": str(top.id), "score": "0.574999"}],
    )
    assert below_threshold == {
        "disposition": "deferred",
        "thread_id": None,
        "duplicate_of_signal_id": None,
        "reason_code": "insufficient_evidence",
    }

    exact_threshold_and_margin = _select_result(
        [top, runner_up],
        [
            {"thread_id": str(top.id), "score": "0.575000"},
            {"thread_id": str(runner_up.id), "score": "0.525000"},
        ],
    )
    assert exact_threshold_and_margin == {
        "disposition": "matched",
        "thread_id": str(top.id),
        "duplicate_of_signal_id": None,
        "reason_code": None,
    }

    insufficient_margin = _select_result(
        [top, runner_up],
        [
            {"thread_id": str(top.id), "score": "0.575000"},
            {"thread_id": str(runner_up.id), "score": "0.525001"},
        ],
    )
    assert insufficient_margin == {
        "disposition": "deferred",
        "thread_id": None,
        "duplicate_of_signal_id": None,
        "reason_code": "ambiguous_thread_match",
    }
    assert MINIMUM_SCORE_THRESHOLD == Decimal("0.575000")
    assert MATCHER_PARAMETERS["minimum_threshold"] == "0.575000"
    assert WINNER_MARGIN == Decimal("0.050000")


def test_semantic_fingerprints_ignore_surrogate_ids_confidence_and_recency() -> None:
    projection = [
        {
            "signal_id": str(UUID(int=2)),
            "snapshot_ref": "snap://fixture/2",
            "content_hash": "sha256:" + "a" * 64,
            "chunks": [
                {
                    "id": str(UUID(int=100)),
                    "chunk_index": 0,
                    "chunk_hash": "sha256:" + "b" * 64,
                    "chunking_version": CHUNKING_VERSION,
                    "embedding_space_key": SPACE_KEY,
                    "embedding_dimensions": 2,
                    "vector_fingerprint": vector_fingerprint([1.0, 0.0]),
                }
            ],
        },
        {
            "signal_id": str(UUID(int=1)),
            "snapshot_ref": "snap://fixture/1",
            "content_hash": "sha256:" + "c" * 64,
            "chunks": [],
        },
    ]
    baseline = signal_projection_fingerprint(projection)
    projection[0]["chunks"][0]["id"] = str(UUID(int=101))
    assert signal_projection_fingerprint(list(reversed(projection))) == baseline

    profile = [
        {
            "thread_id": str(UUID(int=4)),
            "team_id": str(UUID(int=5)),
            "domain": "test_domain",
            "status": "active",
            "last_updated_at": "not-a-matcher-input",
            "hypotheses": [
                {
                    "hypothesis_id": str(UUID(int=6)),
                    "status": "active",
                    "confidence": "high",
                }
            ],
            "evidence_links": [
                {
                    "evidence_link_id": str(UUID(int=7)),
                    "hypothesis_id": str(UUID(int=6)),
                    "signal_id": str(UUID(int=1)),
                    "stance": "supports",
                    "snapshot_ref": "snap://fixture/1",
                    "snapshot_hash": "sha256:" + "c" * 64,
                }
            ],
        }
    ]
    baseline_profile = candidate_profile_fingerprint(profile)
    profile[0]["last_updated_at"] = "later"
    profile[0]["hypotheses"][0]["confidence"] = "low"
    assert candidate_profile_fingerprint(profile) == baseline_profile


def test_receipt_matches_active_thread_and_replays_without_rescoring(
    session_factory,
    snapshot_store,
    prerequisites,
    monkeypatch,
) -> None:
    task_id, _, thread_id, _ = _base_case(
        session_factory, snapshot_store, prerequisites
    )
    result = record_triage_assessment_receipt(
        session_factory,
        task_id=task_id,
        attempt=1,
        expected_embedding_space_key=SPACE_KEY,
    )
    assert result.outcome == "assessed"
    assert result.payload is not None
    assert result.payload["selected_result"] == {
        "disposition": "matched",
        "thread_id": str(thread_id),
        "duplicate_of_signal_id": None,
        "reason_code": None,
    }
    assert len(result.payload["consulted_signal_ids"]) == 2
    assert result.payload["candidate_scores"][0]["score"] == "1.000000"

    def fail_score(*args, **kwargs):
        raise AssertionError("replay must not rerun cosine similarity")

    monkeypatch.setattr("core.triage_receipt.cosine_similarity_decimal", fail_score)
    replayed = record_triage_assessment_receipt(
        session_factory,
        task_id=task_id,
        attempt=1,
        expected_embedding_space_key=SPACE_KEY,
    )
    assert replayed.outcome == "replayed"
    assert replayed.event_id == result.event_id
    with session_factory() as session:
        count = session.scalar(
            select(func.count()).select_from(Event).where(
                Event.task_id == task_id,
                Event.type == "triage_signal_assessed",
            )
        )
    assert count == 1


@pytest.mark.parametrize("historical_parameters", HISTORICAL_MATCHER_PARAMETERS)
def test_historical_matcher_parameter_receipt_replays_without_rescoring(
    session_factory,
    snapshot_store,
    prerequisites,
    monkeypatch,
    historical_parameters,
) -> None:
    task_id, _, _, _ = _base_case(
        session_factory, snapshot_store, prerequisites
    )
    original = record_triage_assessment_receipt(
        session_factory,
        task_id=task_id,
        attempt=1,
        expected_embedding_space_key=SPACE_KEY,
    )
    assert original.payload is not None
    historical_payload = dict(original.payload)
    historical_parameters = dict(historical_parameters)
    historical_payload["matcher_parameters"] = historical_parameters
    historical_payload["assessment_fingerprint"] = assessment_fingerprint(
        request_fingerprint=historical_payload["request_fingerprint"],
        embedding_space_key=historical_payload["embedding_space_key"],
        assessment_team_revision=historical_payload["assessment_team_revision"],
        candidate_profile_fingerprint_value=(
            historical_payload["candidate_profile_fingerprint"]
        ),
        signal_projection_fingerprint_value=(
            historical_payload["signal_projection_fingerprint"]
        ),
        consulted_signal_ids=historical_payload["consulted_signal_ids"],
        candidate_scores=historical_payload["candidate_scores"],
        selected_result=historical_payload["selected_result"],
        candidate_profile_complete=historical_payload["candidate_profile_complete"],
        signal_projection_complete=historical_payload["signal_projection_complete"],
        candidate_scan=historical_payload["candidate_scan"],
        matcher_parameters=historical_parameters,
    )
    with session_factory.begin() as session:
        receipt_event = session.scalar(
            select(Event).where(
                Event.task_id == task_id,
                Event.type == "triage_signal_assessed",
            )
        )
        assert receipt_event is not None
        receipt_event.payload = historical_payload

    def fail_score(*args, **kwargs):
        raise AssertionError(
            "historical receipt replay must not rerun cosine similarity"
        )

    monkeypatch.setattr("core.triage_receipt.cosine_similarity_decimal", fail_score)
    replayed = record_triage_assessment_receipt(
        session_factory,
        task_id=task_id,
        attempt=1,
        expected_embedding_space_key=SPACE_KEY,
    )
    assert replayed.outcome == "replayed"
    assert replayed.event_id == original.event_id
    assert replayed.payload is not None
    assert replayed.payload["matcher_parameters"] == historical_parameters
    with session_factory() as session:
        receipt_count = session.scalar(
            select(func.count()).select_from(Event).where(
                Event.task_id == task_id,
                Event.type == "triage_signal_assessed",
            )
        )
    assert receipt_count == 1


@pytest.mark.parametrize(
    ("case", "reason"),
    [
        ("no_thread", "no_eligible_thread"),
        ("no_evidence", "no_compatible_evidence"),
        ("low_score", "insufficient_evidence"),
        ("threshold", "matched"),
        ("dormant", "matched"),
        ("mentions", "no_compatible_evidence"),
        ("absent_snapshot_pair", "no_compatible_evidence"),
    ],
)
def test_deferred_outcome_matrix(
    session_factory, snapshot_store, prerequisites, case, reason
) -> None:
    if case == "no_thread":
        task_id, _, _, _ = _base_case(
            session_factory,
            snapshot_store,
            prerequisites,
            incoming_chunks=False,
            thread_status=None,
            evidence_vector=None,
        )
    elif case == "no_evidence":
        task_id, _, _, _ = _base_case(
            session_factory,
            snapshot_store,
            prerequisites,
            evidence_vector=None,
        )
    elif case == "low_score":
        task_id, _, _, _ = _base_case(
            session_factory,
            snapshot_store,
            prerequisites,
            evidence_vector=(0.574999, math.sqrt(1.0 - 0.574999**2)),
        )
    elif case == "threshold":
        task_id, _, _, _ = _base_case(
            session_factory,
            snapshot_store,
            prerequisites,
            evidence_vector=(0.575, math.sqrt(1.0 - 0.575**2)),
        )
    elif case == "dormant":
        task_id, _, _, _ = _base_case(
            session_factory,
            snapshot_store,
            prerequisites,
            thread_status="dormant",
        )
    elif case == "mentions":
        task_id, _, _, _ = _base_case(
            session_factory,
            snapshot_store,
            prerequisites,
            stance="mentions",
        )
    else:
        task_id, _, _, _ = _base_case(
            session_factory,
            snapshot_store,
            prerequisites,
            snapshot_pair=False,
        )

    result = record_triage_assessment_receipt(
        session_factory,
        task_id=task_id,
        attempt=1,
        expected_embedding_space_key=SPACE_KEY,
    )
    assert result.outcome == "assessed"
    assert result.payload is not None
    expected_disposition = (
        "matched" if case in {"dormant", "threshold"} else "deferred"
    )
    assert result.payload["selected_result"]["disposition"] == expected_disposition
    assert result.payload["selected_result"]["reason_code"] == (
        None if case in {"dormant", "threshold"} else reason
    )
    if case in {"low_score", "threshold"}:
        assert result.payload["candidate_scores"][0]["score"] == (
            "0.574999" if case == "low_score" else "0.575000"
        )


@pytest.mark.parametrize("second_vector", [(1.0, 0.0), (0.99, 0.141067)])
def test_equal_or_below_margin_candidates_are_ambiguous(
    session_factory, snapshot_store, prerequisites, second_vector
) -> None:
    task_id, incoming_id, _, _ = _base_case(
        session_factory,
        snapshot_store,
        prerequisites,
        thread_status=None,
        evidence_vector=None,
    )
    with session_factory() as session:
        incoming = session.get(Signal, incoming_id)
        assert incoming is not None
        team_id = prerequisites.team_id
    evidence_signals = []
    for index, vector in enumerate(((1.0, 0.0), second_vector)):
        evidence = _seed_attested_signal(
            snapshot_store,
            session_factory,
            team_id=team_id,
            ingest_task_id=prerequisites.task_id,
            content=f"ambiguous evidence {index}".encode(),
            origin_url=f"https://example.test/ambiguous/{uuid4()}",
        )
        _add_chunk(session_factory, evidence, vector)
        evidence_signals.append(evidence)
        _add_profile(
            session_factory,
            team_id=team_id,
            ingest_task_id=prerequisites.task_id,
            evidence_signal=evidence,
        )
    # Candidate data must predate the immutable request watermark; rebuild the
    # Task/request only after creating both candidate profiles.
    with session_factory.begin() as session:
        session.execute(delete(Event).where(Event.task_id == task_id))
        session.execute(delete(Task).where(Task.id == task_id))
    task_id = _create_triage_task(
        session_factory, team_id=team_id, signal_id=incoming_id
    )
    result = record_triage_assessment_receipt(
        session_factory,
        task_id=task_id,
        attempt=1,
        expected_embedding_space_key=SPACE_KEY,
    )
    assert result.payload is not None
    assert result.payload["selected_result"]["reason_code"] == "ambiguous_thread_match"


def test_duplicate_uses_team_hash_canonical_signal_without_matching_threads(
    session_factory, snapshot_store, prerequisites
) -> None:
    content = b"same raw content on two origins"
    first = IngestionService(session_factory, snapshot_store).ingest(
        make_proposal(prerequisites, content=content)
    )
    second_origin = f"https://example.test/duplicate/{uuid4()}"
    second_signal = _seed_attested_signal(
        snapshot_store,
        session_factory,
        team_id=prerequisites.team_id,
        ingest_task_id=prerequisites.task_id,
        content=content,
        origin_url=second_origin,
    )
    # Add a greatest policy that allows the second origin for the triage Task.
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
    task_id = _create_triage_task(
        session_factory,
        team_id=prerequisites.team_id,
        signal_id=second_signal.id,
    )
    result = record_triage_assessment_receipt(
        session_factory,
        task_id=task_id,
        attempt=1,
        expected_embedding_space_key=SPACE_KEY,
    )
    assert result.payload is not None
    assert result.payload["selected_result"]["disposition"] == "duplicate"
    assert result.payload["selected_result"]["duplicate_of_signal_id"] == str(
        first.signal_id
    )
    assert result.payload["consulted_signal_ids"] == sorted(
        [str(first.signal_id), str(second_signal.id)]
    )
    assert result.payload["candidate_profiles"] == []


def test_pins_superseded_writes_no_receipt_and_missing_incoming_projection_fails(
    session_factory, snapshot_store, prerequisites
) -> None:
    task_id, _, _, _ = _base_case(
        session_factory,
        snapshot_store,
        prerequisites,
        incoming_chunks=False,
    )
    result = record_triage_assessment_receipt(
        session_factory,
        task_id=task_id,
        attempt=1,
        expected_embedding_space_key="sha256:" + "f" * 64,
    )
    assert result.outcome == "pins_superseded"
    assert result.event_id is None

    with session_factory() as session:
        count = session.scalar(
            select(func.count()).select_from(Event).where(
                Event.task_id == task_id,
                Event.type == "triage_signal_assessed",
            )
        )
    assert count == 0

    with pytest.raises(TriageIncomingProjectionUnavailable):
        record_triage_assessment_receipt(
            session_factory,
            task_id=task_id,
            attempt=1,
            expected_embedding_space_key=SPACE_KEY,
        )


def test_candidate_overflow_is_deferred_without_partial_scoring(
    session_factory, snapshot_store, prerequisites
) -> None:
    task_id, incoming_id, _, _ = _base_case(
        session_factory,
        snapshot_store,
        prerequisites,
        thread_status=None,
        evidence_vector=None,
    )
    with session_factory.begin() as session:
        session.add_all(
            [
                Thread(
                    id=uuid4(),
                    team_id=prerequisites.team_id,
                    domain="test_domain",
                    title=f"Overflow candidate {index}",
                    status="active",
                )
                for index in range(MAX_CANDIDATE_THREADS + 1)
            ]
        )
    with session_factory.begin() as session:
        session.execute(delete(Event).where(Event.task_id == task_id))
        session.execute(delete(Task).where(Task.id == task_id))
    task_id = _create_triage_task(
        session_factory, team_id=prerequisites.team_id, signal_id=incoming_id
    )
    result = record_triage_assessment_receipt(
        session_factory,
        task_id=task_id,
        attempt=1,
        expected_embedding_space_key=SPACE_KEY,
    )
    assert result.payload is not None
    assert result.payload["selected_result"]["reason_code"] == "evidence_limit_exceeded"
    assert result.payload["candidate_scan"]["complete"] is False


def test_hard_negative_thread_size_does_not_inflate_similarity(
    session_factory, snapshot_store, prerequisites
) -> None:
    incoming_result = IngestionService(
        session_factory, snapshot_store
    ).ingest(make_proposal(prerequisites, content=b"calibration incoming"))
    incoming = _signal(session_factory, incoming_result.signal_id)
    _add_chunk(session_factory, incoming, (1.0, 0.0))

    positive = _seed_attested_signal(
        snapshot_store,
        session_factory,
        team_id=prerequisites.team_id,
        ingest_task_id=prerequisites.task_id,
        content=b"calibration positive",
        origin_url=f"https://example.test/calibration-positive/{uuid4()}",
    )
    _add_chunk(session_factory, positive, (1.0, 0.0))
    positive_thread, _, _ = _add_profile(
        session_factory,
        team_id=prerequisites.team_id,
        ingest_task_id=prerequisites.task_id,
        evidence_signal=positive,
    )

    negative_signals = [
        _seed_attested_signal(
            snapshot_store,
            session_factory,
            team_id=prerequisites.team_id,
            ingest_task_id=prerequisites.task_id,
            content=f"calibration negative {index}".encode(),
            origin_url=f"https://example.test/calibration-negative/{uuid4()}",
        )
        for index in range(6)
    ]
    negative_thread, negative_hypothesis, _ = _add_profile(
        session_factory,
        team_id=prerequisites.team_id,
        ingest_task_id=prerequisites.task_id,
        evidence_signal=negative_signals[0],
    )
    _add_chunk(session_factory, negative_signals[0], (0.0, 1.0))
    for index, negative in enumerate(negative_signals[1:], start=1):
        _add_chunk(session_factory, negative, (0.0, 1.0))
        with session_factory.begin() as session:
            session.add(
                EvidenceLink(
                    id=uuid4(),
                    team_id=prerequisites.team_id,
                    subject_kind="hypothesis",
                    hypothesis_id=negative_hypothesis,
                    originating_task_id=prerequisites.task_id,
                    source_kind="signal",
                    signal_id=negative.id,
                    snapshot_ref=negative.snapshot_ref,
                    snapshot_hash=negative.content_hash,
                    stance="supports",
                    reference_key=f"calibration-negative:{index}:{uuid4()}",
                )
            )

    task_id = _create_triage_task(
        session_factory,
        team_id=prerequisites.team_id,
        signal_id=incoming.id,
    )
    result = record_triage_assessment_receipt(
        session_factory,
        task_id=task_id,
        attempt=1,
        expected_embedding_space_key=SPACE_KEY,
    )
    assert result.payload is not None
    scores = {
        row["thread_id"]: Decimal(row["score"])
        for row in result.payload["candidate_scores"]
    }
    assert scores[str(positive_thread)] == Decimal("1.000000")
    assert scores[str(negative_thread)] == Decimal("0.000000")
    profile_sizes = {
        row["thread_id"]: len(row["evidence_links"])
        for row in result.payload["candidate_profiles"]
    }
    assert profile_sizes[str(positive_thread)] == 1
    assert profile_sizes[str(negative_thread)] == 6
    assert result.payload["selected_result"]["thread_id"] == str(positive_thread)


def test_evidence_signal_limit_defers_without_scoring_partial_evidence(
    session_factory, snapshot_store, prerequisites
) -> None:
    task_id, incoming_id, thread_id, _ = _base_case(
        session_factory,
        snapshot_store,
        prerequisites,
        evidence_vector=None,
    )
    assert thread_id is not None
    with session_factory() as session:
        hypothesis_id = session.scalar(
            select(Hypothesis.id).where(Hypothesis.thread_id == thread_id)
        )
    assert hypothesis_id is not None

    for index in range(33):
        signal = _seed_attested_signal(
            snapshot_store,
            session_factory,
            team_id=prerequisites.team_id,
            ingest_task_id=prerequisites.task_id,
            content=f"evidence limit {index}".encode(),
            origin_url=f"https://example.test/evidence-limit/{uuid4()}",
        )
        with session_factory.begin() as session:
            session.add(
                EvidenceLink(
                    id=uuid4(),
                    team_id=prerequisites.team_id,
                    subject_kind="hypothesis",
                    hypothesis_id=hypothesis_id,
                    originating_task_id=prerequisites.task_id,
                    source_kind="signal",
                    signal_id=signal.id,
                    snapshot_ref=signal.snapshot_ref,
                    snapshot_hash=signal.content_hash,
                    stance="supports",
                    reference_key=f"evidence-limit:{index}:{uuid4()}",
                )
            )

    with session_factory.begin() as session:
        session.execute(delete(Event).where(Event.task_id == task_id))
        session.execute(delete(Task).where(Task.id == task_id))
    task_id = _create_triage_task(
        session_factory, team_id=prerequisites.team_id, signal_id=incoming_id
    )
    result = record_triage_assessment_receipt(
        session_factory,
        task_id=task_id,
        attempt=1,
        expected_embedding_space_key=SPACE_KEY,
    )
    assert result.payload is not None
    assert result.payload["selected_result"]["reason_code"] == "evidence_limit_exceeded"
    assert result.payload["candidate_scores"] == []


def test_chunk_limit_defers_instead_of_scoring_a_partial_projection(
    session_factory, snapshot_store, prerequisites
) -> None:
    task_id, incoming_id, _, _ = _base_case(
        session_factory,
        snapshot_store,
        prerequisites,
        evidence_vector=None,
    )
    incoming = _signal(session_factory, incoming_id)
    for index in range(1, MAX_CHUNKS_PER_SIGNAL + 1):
        _add_chunk(
            session_factory,
            incoming,
            (1.0, 0.0),
            chunk_index=index,
        )
    result = record_triage_assessment_receipt(
        session_factory,
        task_id=task_id,
        attempt=1,
        expected_embedding_space_key=SPACE_KEY,
    )
    assert result.payload is not None
    assert result.payload["selected_result"]["reason_code"] == "evidence_limit_exceeded"
    assert result.payload["candidate_scores"] == []


def test_conflicting_receipt_winner_must_match_attempted_fingerprint(
    monkeypatch,
) -> None:
    request = _Request(
        payload={"as_of": "2026-12-15T00:00:00.000000Z"},
        pins=PINS,
        request_fingerprint="sha256:" + "a" * 64,
        task_as_of=datetime(2026, 12, 15, tzinfo=timezone.utc),
        team_revision_watermark=0,
    )
    task = SimpleNamespace(id=uuid4())
    signal = SimpleNamespace(
        id=uuid4(),
        snapshot_ref="snap://sha256/" + "b" * 64,
        content_hash="sha256:" + "b" * 64,
    )
    expected_fingerprint = "sha256:" + "c" * 64
    winner = TriageAssessmentResult(
        outcome="replayed",
        task_id=task.id,
        event_id=uuid4(),
        payload={"assessment_fingerprint": "sha256:" + "d" * 64},
    )
    monkeypatch.setattr(
        "core.triage_receipt._existing_receipt",
        lambda *args, **kwargs: winner,
    )

    class _ConflictSession:
        def scalar(self, statement):
            return None

    with pytest.raises(
        TriageReceiptCorrupt,
        match="conflict_winner_assessment_mismatch",
    ):
        _insert_receipt(
            _ConflictSession(),  # type: ignore[arg-type]
            task=task,  # type: ignore[arg-type]
            signal=signal,  # type: ignore[arg-type]
            request=request,
            payload={
                "assessment_team_revision": 0,
                "assessment_fingerprint": expected_fingerprint,
            },
        )


def test_cross_team_evidence_signal_is_rejected(
    session_factory, snapshot_store, prerequisites
) -> None:
    incoming_result = IngestionService(
        session_factory, snapshot_store
    ).ingest(make_proposal(prerequisites, content=b"cross team input"))
    incoming = _signal(session_factory, incoming_result.signal_id)
    _add_chunk(session_factory, incoming, (1.0, 0.0))
    _, hypothesis_id, _ = _add_profile(
        session_factory,
        team_id=prerequisites.team_id,
        ingest_task_id=prerequisites.task_id,
        evidence_signal=None,
    )
    external_origin = f"https://example.test/external/{uuid4()}"
    external_team_id, external_task_id = _add_other_team_and_ingest_task(
        session_factory, external_origin
    )
    external_signal = _seed_attested_signal(
        snapshot_store,
        session_factory,
        team_id=external_team_id,
        ingest_task_id=external_task_id,
        content=b"external team evidence",
        origin_url=external_origin,
    )
    with session_factory.begin() as session:
        session.add(
            EvidenceLink(
                id=uuid4(),
                team_id=prerequisites.team_id,
                subject_kind="hypothesis",
                hypothesis_id=hypothesis_id,
                originating_task_id=prerequisites.task_id,
                source_kind="signal",
                signal_id=external_signal.id,
                snapshot_ref=external_signal.snapshot_ref,
                snapshot_hash=external_signal.content_hash,
                stance="supports",
                reference_key=f"cross-team:{uuid4()}",
            )
        )
    task_id = _create_triage_task(
        session_factory,
        team_id=prerequisites.team_id,
        signal_id=incoming.id,
    )
    with pytest.raises(TriageReceiptCorrupt, match="same_team_attested"):
        record_triage_assessment_receipt(
            session_factory,
            task_id=task_id,
            attempt=1,
            expected_embedding_space_key=SPACE_KEY,
        )


def test_legacy_null_witness_evidence_signal_is_rejected(
    session_factory,
    snapshot_store,
    prerequisites,
    database_engine: Engine,
) -> None:
    incoming_result = IngestionService(
        session_factory, snapshot_store
    ).ingest(make_proposal(prerequisites, content=b"legacy witness input"))
    incoming = _signal(session_factory, incoming_result.signal_id)
    _add_chunk(session_factory, incoming, (1.0, 0.0))
    _, hypothesis_id, _ = _add_profile(
        session_factory,
        team_id=prerequisites.team_id,
        ingest_task_id=prerequisites.task_id,
        evidence_signal=None,
    )
    legacy = _seed_null_witness_signal(
        database_engine,
        session_factory,
        team_id=prerequisites.team_id,
        task_id=prerequisites.task_id,
        content=b"legacy null witness evidence",
        origin_url=prerequisites.origin_url,
    )
    with session_factory.begin() as session:
        session.add(
            EvidenceLink(
                id=uuid4(),
                team_id=prerequisites.team_id,
                subject_kind="hypothesis",
                hypothesis_id=hypothesis_id,
                originating_task_id=prerequisites.task_id,
                source_kind="signal",
                signal_id=legacy.id,
                snapshot_ref=legacy.snapshot_ref,
                snapshot_hash=legacy.content_hash,
                stance="supports",
                reference_key=f"legacy-witness:{uuid4()}",
            )
        )
    task_id = _create_triage_task(
        session_factory,
        team_id=prerequisites.team_id,
        signal_id=incoming.id,
    )
    with pytest.raises(TriageReceiptCorrupt, match="same_team_attested"):
        record_triage_assessment_receipt(
            session_factory,
            task_id=task_id,
            attempt=1,
            expected_embedding_space_key=SPACE_KEY,
        )


def test_watch_test_app_has_signal_share_lock_helper(
    application_session_factory: sessionmaker[Session],
    snapshot_store,
    prerequisites,
) -> None:
    result = IngestionService(
        application_session_factory, snapshot_store
    ).ingest(make_proposal(prerequisites, content=b"watch app lock helper"))
    with application_session_factory() as session:
        locked = _lock_signal(session, result.signal_id)
        assert locked.id == result.signal_id
        assert session.scalar(text("SELECT current_user")) == "watch_test_app"


def test_mismatched_evidence_snapshot_provenance_fails_closed(
    session_factory, snapshot_store, prerequisites
) -> None:
    incoming_result = IngestionService(
        session_factory, snapshot_store
    ).ingest(make_proposal(prerequisites, content=b"provenance input"))
    incoming = None
    with session_factory() as session:
        incoming = session.get(Signal, incoming_result.signal_id)
        assert incoming is not None
    _add_chunk(session_factory, incoming, (1.0, 0.0))
    evidence = _seed_attested_signal(
        snapshot_store,
        session_factory,
        team_id=prerequisites.team_id,
        ingest_task_id=prerequisites.task_id,
        content=b"canonical evidence bytes",
        origin_url=f"https://example.test/provenance/{uuid4()}",
    )
    _add_chunk(session_factory, evidence, (1.0, 0.0))
    _thread_id, hypothesis_id, _ = _add_profile(
        session_factory,
        team_id=prerequisites.team_id,
        ingest_task_id=prerequisites.task_id,
        evidence_signal=None,
    )
    wrong_content = b"different but internally paired provenance"
    wrong_ref, wrong_hash = snapshot_store.put(wrong_content)
    with session_factory.begin() as session:
        session.add(
            EvidenceLink(
                id=uuid4(),
                team_id=prerequisites.team_id,
                subject_kind="hypothesis",
                hypothesis_id=hypothesis_id,
                originating_task_id=prerequisites.task_id,
                source_kind="signal",
                signal_id=evidence.id,
                snapshot_ref=wrong_ref,
                snapshot_hash=wrong_hash,
                stance="supports",
                reference_key=f"wrong-provenance:{uuid4()}",
            )
        )
    task_id = _create_triage_task(
        session_factory,
        team_id=prerequisites.team_id,
        signal_id=incoming.id,
    )
    with pytest.raises(TriageReceiptCorrupt, match="snapshot_mismatch"):
        record_triage_assessment_receipt(
            session_factory,
            task_id=task_id,
            attempt=1,
            expected_embedding_space_key=SPACE_KEY,
        )


class _FixedEmbeddingProvider:
    def current_space(self) -> EmbeddingSpace:
        return SPACE

    def embed(self, texts: tuple[str, ...]) -> EmbeddingBatch:
        return EmbeddingBatch(
            space=SPACE,
            vectors=tuple((1.0, 0.0) for _ in texts),
        )


def test_explain_uses_knowledge_chunk_and_evidence_link_indexes(
    database_engine: Engine,
    prerequisites,
) -> None:
    chunk_plan_sql = text(
        """
        EXPLAIN (FORMAT JSON)
        SELECT id
        FROM public.knowledge_chunks
        WHERE embedding_space_key = :space_key
          AND signal_id = :signal_id
          AND chunking_version = :chunking_version
        ORDER BY chunk_index
        """
    )
    link_plan_sql = text(
        """
        EXPLAIN (FORMAT JSON)
        SELECT id
        FROM public.evidence_links
        WHERE team_id = :team_id
          AND source_kind = 'signal'
          AND stance IN ('supports', 'challenges')
        ORDER BY id
        """
    )
    with database_engine.begin() as connection:
        connection.execute(text("SET LOCAL enable_seqscan = off"))
        chunk_plan = connection.scalar(
            chunk_plan_sql,
            {
                "space_key": SPACE_KEY,
                "signal_id": uuid4(),
                "chunking_version": CHUNKING_VERSION,
            },
        )
        link_plan = connection.scalar(
            link_plan_sql,
            {"team_id": prerequisites.team_id},
        )
    assert chunk_plan is not None and link_plan is not None

    def indexed_scan(plan: object) -> tuple[str, str]:
        assert isinstance(plan, list) and plan
        root = plan[0]
        assert isinstance(root, dict)
        node = root.get("Plan")
        assert isinstance(node, dict)
        while True:
            node_type = node.get("Node Type")
            index_name = node.get("Index Name")
            if isinstance(node_type, str) and node_type in {
                "Index Scan",
                "Index Only Scan",
                "Bitmap Index Scan",
            }:
                assert isinstance(index_name, str)
                return node_type, index_name
            children = node.get("Plans")
            assert isinstance(children, list) and children
            child = children[0]
            assert isinstance(child, dict)
            node = child

    chunk_node, chunk_index = indexed_scan(chunk_plan)
    link_node, link_index = indexed_scan(link_plan)
    assert chunk_node in {"Index Scan", "Index Only Scan", "Bitmap Index Scan"}
    assert link_node in {"Index Scan", "Index Only Scan", "Bitmap Index Scan"}
    assert "knowledge_chunks" in chunk_index
    assert "evidence_links" in link_index


def test_indexer_update_lock_blocks_receipt_until_new_projection_commits(
    session_factory,
    snapshot_store,
    prerequisites,
    database_engine: Engine,
) -> None:
    task_id, incoming_id, _, evidence_id = _base_case(
        session_factory,
        snapshot_store,
        prerequisites,
        thread_status=None,
        evidence_vector=None,
    )
    evidence = _seed_attested_signal(
        snapshot_store,
        session_factory,
        team_id=prerequisites.team_id,
        ingest_task_id=prerequisites.task_id,
        content=b"indexer first evidence content",
        origin_url=f"https://example.test/indexer-first/{uuid4()}",
    )
    _add_profile(
        session_factory,
        team_id=prerequisites.team_id,
        ingest_task_id=prerequisites.task_id,
        evidence_signal=evidence,
    )
    _add_chunk(
        session_factory,
        evidence,
        (1.0, 0.0),
        chunking_version="old-fixture-version",
    )
    with session_factory.begin() as session:
        session.execute(delete(Event).where(Event.task_id == task_id))
        session.execute(delete(Task).where(Task.id == task_id))
    task_id = _create_triage_task(
        session_factory, team_id=prerequisites.team_id, signal_id=incoming_id
    )
    indexer_locked = threading.Event()
    release_indexer = threading.Event()
    receipt_waiting = threading.Event()

    def hold_indexer_lock(
        conn, cursor, statement, parameters, context, executemany
    ) -> None:
        thread_name = threading.current_thread().name
        if (
            thread_name.startswith("rw43-indexer")
            and "from signals" in statement.lower()
            and "for update" in statement.lower()
            and str(evidence.id) in str(parameters)
        ):
            indexer_locked.set()
            assert release_indexer.wait(10)

    def observe_receipt_share(
        conn, cursor, statement, parameters, context, executemany
    ) -> None:
        if (
            threading.current_thread().name.startswith("rw43-receipt")
            and "from signals" in statement.lower()
            and "for share" in statement.lower()
            and str(evidence.id) in str(parameters)
        ):
            receipt_waiting.set()

    event.listen(database_engine, "after_cursor_execute", hold_indexer_lock)
    event.listen(database_engine, "before_cursor_execute", observe_receipt_share)
    try:
        with ThreadPoolExecutor(
            max_workers=2, thread_name_prefix="rw43-indexer"
        ) as index_pool:
            index_future = index_pool.submit(
                SignalIndexer(
                    session_factory, snapshot_store, _FixedEmbeddingProvider()
                ).index_signal,
                evidence.id,
            )
            assert indexer_locked.wait(10)
            with ThreadPoolExecutor(
                max_workers=1, thread_name_prefix="rw43-receipt"
            ) as receipt_pool:
                receipt_future = receipt_pool.submit(
                    record_triage_assessment_receipt,
                    session_factory,
                    task_id=task_id,
                    attempt=1,
                    expected_embedding_space_key=SPACE_KEY,
                )
                receipt_observed = receipt_waiting.wait(5)
                if not receipt_observed and receipt_future.done():
                    receipt_future.result()
                assert receipt_observed
                time.sleep(0.15)
                assert not receipt_future.done()
                release_indexer.set()
                index_future.result(timeout=10)
                receipt = receipt_future.result(timeout=10)
        assert receipt.payload is not None
        assert receipt.payload["selected_result"]["disposition"] == "matched"
        with session_factory() as session:
            chunks = session.scalars(
                select(KnowledgeChunk).where(
                    KnowledgeChunk.signal_id == evidence.id,
                    KnowledgeChunk.embedding_space_key == SPACE_KEY,
                    KnowledgeChunk.chunking_version == CHUNKING_VERSION,
                )
            ).all()
        assert chunks
    finally:
        release_indexer.set()
        event.remove(database_engine, "after_cursor_execute", hold_indexer_lock)
        event.remove(database_engine, "before_cursor_execute", observe_receipt_share)


def _signal(session_factory, signal_id: UUID) -> Signal:
    with session_factory() as session:
        signal = session.get(Signal, signal_id)
        assert signal is not None
        return signal


def test_receipt_share_lock_blocks_indexer_until_receipt_commits(
    session_factory,
    snapshot_store,
    prerequisites,
    database_engine: Engine,
) -> None:
    task_id, incoming_id, _, evidence_id = _base_case(
        session_factory, snapshot_store, prerequisites
    )
    assert evidence_id is not None
    evidence = _signal(session_factory, evidence_id)
    with session_factory.begin() as session:
        chunk = session.scalar(
            select(KnowledgeChunk).where(KnowledgeChunk.signal_id == evidence.id)
        )
        assert chunk is not None
        chunk.chunking_version = "old-fixture-version"

    receipt_locked = threading.Event()
    release_receipt = threading.Event()
    indexer_waiting = threading.Event()

    def hold_receipt_share(
        conn, cursor, statement, parameters, context, executemany
    ) -> None:
        if (
            threading.current_thread().name.startswith("rw43-receipt")
            and "from signals" in statement.lower()
            and "for share" in statement.lower()
            and str(evidence.id) in str(parameters)
        ):
            receipt_locked.set()
            assert release_receipt.wait(10)

    def observe_indexer_update(
        conn, cursor, statement, parameters, context, executemany
    ) -> None:
        if (
            threading.current_thread().name.startswith("rw43-indexer")
            and "from signals" in statement.lower()
            and "for update" in statement.lower()
        ):
            indexer_waiting.set()

    event.listen(database_engine, "after_cursor_execute", hold_receipt_share)
    event.listen(database_engine, "before_cursor_execute", observe_indexer_update)
    try:
        with ThreadPoolExecutor(
            max_workers=1, thread_name_prefix="rw43-receipt"
        ) as receipt_pool:
            receipt_future = receipt_pool.submit(
                record_triage_assessment_receipt,
                session_factory,
                task_id=task_id,
                attempt=1,
                expected_embedding_space_key=SPACE_KEY,
            )
            assert receipt_locked.wait(10)
            with ThreadPoolExecutor(
                max_workers=1, thread_name_prefix="rw43-indexer"
            ) as index_pool:
                index_future = index_pool.submit(
                    SignalIndexer(
                        session_factory, snapshot_store, _FixedEmbeddingProvider()
                    ).index_signal,
                    evidence.id,
                )
                indexer_observed = indexer_waiting.wait(5)
                if not indexer_observed and index_future.done():
                    index_future.result()
                assert indexer_observed
                time.sleep(0.15)
                assert not index_future.done()
                release_receipt.set()
                receipt = receipt_future.result(timeout=10)
                index_future.result(timeout=10)
        assert receipt.payload is not None
        assert receipt.payload["selected_result"]["disposition"] == "deferred"
        assert (
            receipt.payload["selected_result"]["reason_code"]
            == "no_compatible_evidence"
        )
        with session_factory() as session:
            chunks = session.scalars(
                select(KnowledgeChunk).where(
                    KnowledgeChunk.signal_id == evidence.id,
                    KnowledgeChunk.embedding_space_key == SPACE_KEY,
                    KnowledgeChunk.chunking_version == CHUNKING_VERSION,
                )
            ).all()
        assert chunks
    finally:
        release_receipt.set()
        event.remove(database_engine, "after_cursor_execute", hold_receipt_share)
        event.remove(database_engine, "before_cursor_execute", observe_indexer_update)
