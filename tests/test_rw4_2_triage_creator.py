"""PostgreSQL proof suite for the RW4-2 Stage B triage Task creator."""

from __future__ import annotations

import json
import os
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from uuid import UUID, uuid4

import pytest
from conftest import make_proposal
from sqlalchemy import Engine, create_engine, event, func, select, text
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session, sessionmaker

import core.triage_creation as triage_creation
from core.control_room import create_triage_signal_task
from core.database_locking import CanonicalLockCoordinator
from core.embeddings import EmbeddingSpace
from core.ingestion import IngestionService
from core.models import Event, Signal, Task, Team, TeamPolicy
from core.operator_application import (
    InvalidOperatorPrincipal,
    OperatorApplicationAdapter,
    OperatorGrant,
    OperatorNotAuthorized,
    TrustedOperatorPrincipal,
)
from core.operator_approval import canonical_operator_identity
from core.triage_creation import (
    TriageSignalMatchingPins,
    TriageSignalTaskConfigurationError,
    TriageSignalTaskConflict,
    TriageSignalTaskCorrupt,
    TriageSignalTaskIneligible,
    TriageSignalTaskProtocolError,
    TriageSignalTaskRequest,
    TriageSignalTaskRetryExhausted,
    build_request_event_payload,
    build_request_fingerprint,
    current_triage_matching_pins,
    matching_pins_hash,
    request_event_payload_keys,
)
from core.triage_identity import canonical_triage_task_id
from core.triage_matcher import (
    TRIAGE_CHUNKING_VERSION,
    TRIAGE_MATCHER_ID,
    TRIAGE_MATCHER_VERSION,
)

pytestmark = pytest.mark.isolated_db


@pytest.fixture
def privileged_database_engine(database_engine: Engine):
    """Use the configured disposable-database administrator for tamper proofs."""
    admin_url = os.environ.get("DATABASE_ADMIN_URL")
    if not admin_url:
        yield database_engine
        return
    database_name = database_engine.url.database
    assert database_name is not None
    engine = create_engine(make_url(admin_url).set(database=database_name))
    try:
        yield engine
    finally:
        engine.dispose()


PINS = TriageSignalMatchingPins(
    schema_version=1,
    matcher_id="test.matcher",
    matcher_version="test.matcher.v1",
    embedding_space_key="test.embedding.v1",
    chunking_version="test.chunking.v1",
)
CHANGED_PINS = TriageSignalMatchingPins(
    schema_version=1,
    matcher_id="test.matcher",
    matcher_version="test.matcher.v2",
    embedding_space_key="test.embedding.v1",
    chunking_version="test.chunking.v1",
)
REQUEST_EVENT_TYPE = "triage_signal_requested"
TASK_BUDGET = {
    "max_tool_calls": 0,
    "max_cost_usd": 0.0,
    "deadline_seconds": 60,
}


def _principal(
    team_id: UUID,
    *,
    subject: str = "operator-42",
    extra_grants: tuple[OperatorGrant, ...] = (),
) -> TrustedOperatorPrincipal:
    return TrustedOperatorPrincipal(
        issuer="https://host.example/identity",
        subject=subject,
        grants=frozenset(
            {OperatorGrant(team_id=team_id, action="triage_signal"), *extra_grants}
        ),
    )


def _request(signal_id: UUID) -> TriageSignalTaskRequest:
    return TriageSignalTaskRequest(signal_id=signal_id)


def _create(
    session_factory: sessionmaker[Session],
    team_id: UUID,
    signal_id: UUID,
    *,
    subject: str = "operator-42",
    matching_pins: TriageSignalMatchingPins = PINS,
):
    return OperatorApplicationAdapter(session_factory).create_triage_signal_task(
        _principal(team_id, subject=subject),
        _request(signal_id),
        matching_pins=matching_pins,
    )


def _count_task_and_request_event(
    session_factory: sessionmaker[Session], task_id: UUID
) -> tuple[int, int]:
    with session_factory() as session:
        task_count = session.scalar(
            select(func.count()).select_from(Task).where(Task.id == task_id)
        )
        event_count = session.scalar(
            select(func.count())
            .select_from(Event)
            .where(
                Event.task_id == task_id,
                Event.type == REQUEST_EVENT_TYPE,
            )
        )
    return int(task_count or 0), int(event_count or 0)


def _insert_task_sql(
    session: Session,
    *,
    task_id: UUID,
    team_id: UUID,
    signal_id: UUID,
    policy_version: int = 1,
) -> None:
    session.execute(
        text(
            """
            INSERT INTO tasks (
                id, team_id, task_type, signal_id, identity_version, status,
                attempt_count, policy_version, objective_id, plan_id,
                plan_action_id, allowed_writes, budget, completed_at,
                max_attempts
            )
            VALUES (
                :id, :team_id, 'triage_signal', :signal_id,
                'triage_identity_v1', 'pending', 0, :policy_version,
                NULL, NULL, NULL, '[]'::jsonb, CAST(:budget AS jsonb),
                NULL, 3
            )
            """
        ),
        {
            "id": task_id,
            "team_id": team_id,
            "signal_id": signal_id,
            "policy_version": policy_version,
            "budget": '{"max_tool_calls":0,"max_cost_usd":0.0,"deadline_seconds":60}',
        },
    )


def _insert_valid_direct_winner(
    session: Session,
    *,
    team_id: UUID,
    signal_id: UUID,
    pins: TriageSignalMatchingPins = PINS,
    principal: TrustedOperatorPrincipal | None = None,
) -> UUID:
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
    actor = principal or _principal(team_id)
    payload = build_request_event_payload(
        task_id=task_id,
        team_id=team_id,
        signal_id=signal_id,
        signal_snapshot_ref=signal.snapshot_ref,
        signal_content_hash=signal.content_hash,
        as_of=as_of,
        team_revision_watermark=team.world_memory_revision,
        policy_version=policy.version,
        requested_by_principal=canonical_operator_identity(
            actor.issuer, actor.subject
        ),
        matching_pins=pins,
    )
    _insert_task_sql(
        session,
        task_id=task_id,
        team_id=team_id,
        signal_id=signal_id,
        policy_version=policy.version,
    )
    session.add(
        Event(
            id=uuid4(),
            task_id=task_id,
            type=REQUEST_EVENT_TYPE,
            payload=payload,
            created_at=as_of,
        )
    )
    session.flush()
    return task_id


@pytest.fixture
def triage_context(session_factory, prerequisites, snapshot_store):
    """Create one real Signal with a DB-attested post-cutover intake Event."""
    result = IngestionService(session_factory, snapshot_store).ingest(
        make_proposal(prerequisites, content=b"RW4-2 triage creator proof")
    )
    with session_factory() as session:
        signal = session.get(Signal, result.signal_id)
        assert signal is not None
        witness = session.scalar(
            select(Event).where(
                Event.task_id == prerequisites.task_id,
                Event.type.in_(("signal_ingested", "fetch_no_change")),
                Event.payload["signal_id"].astext == str(result.signal_id),
            )
        )
        assert witness is not None
        assert witness.intake_witness_version == 1
    return {
        "team_id": prerequisites.team_id,
        "signal_id": result.signal_id,
        "request": _request(result.signal_id),
        "origin_url": prerequisites.origin_url,
        "source_type": prerequisites.source_type,
    }


def test_golden_vector_and_semantic_fingerprint_boundaries() -> None:
    team_id = UUID("00000000-0000-4000-8000-000000000001")
    signal_id = UUID("00000000-0000-4000-8000-000000000002")
    task_id = UUID("5b45ed53-a50f-51e8-ba81-ce52512aa922")
    snapshot_ref = (
        "fixture/snapshot/00000000-0000-4000-8000-000000000003"
    )
    content_hash = "sha256:" + "a" * 64

    assert canonical_triage_task_id(team_id, signal_id) == task_id
    assert matching_pins_hash(PINS) == (
        "sha256:3dc648cc604f2e6c445284e9534390be2c4fa9b14c77da73fc1c9233238d0320"
    )
    fingerprint = build_request_fingerprint(
        task_id=task_id,
        team_id=team_id,
        signal_id=signal_id,
        signal_snapshot_ref=snapshot_ref,
        signal_content_hash=content_hash,
        policy_version=7,
        matching_pins=PINS,
    )
    assert fingerprint == (
        "sha256:b38bd0561d14ef37660f54dfc9f5d13c808bc63d8044d19cefb6ff16ae3d66a6"
    )

    baseline = fingerprint
    assert build_request_fingerprint(
        task_id=task_id,
        team_id=team_id,
        signal_id=signal_id,
        signal_snapshot_ref=snapshot_ref + "/changed",
        signal_content_hash=content_hash,
        policy_version=7,
        matching_pins=PINS,
    ) != baseline
    assert build_request_fingerprint(
        task_id=task_id,
        team_id=team_id,
        signal_id=signal_id,
        signal_snapshot_ref=snapshot_ref,
        signal_content_hash="sha256:" + "b" * 64,
        policy_version=7,
        matching_pins=PINS,
    ) != baseline
    assert build_request_fingerprint(
        task_id=task_id,
        team_id=team_id,
        signal_id=signal_id,
        signal_snapshot_ref=snapshot_ref,
        signal_content_hash=content_hash,
        policy_version=8,
        matching_pins=PINS,
    ) != baseline
    assert build_request_fingerprint(
        task_id=task_id,
        team_id=team_id,
        signal_id=signal_id,
        signal_snapshot_ref=snapshot_ref,
        signal_content_hash=content_hash,
        policy_version=7,
        matching_pins=CHANGED_PINS,
    ) != baseline
    assert build_request_fingerprint(
        task_id=uuid4(),
        team_id=team_id,
        signal_id=signal_id,
        signal_snapshot_ref=snapshot_ref,
        signal_content_hash=content_hash,
        policy_version=7,
        matching_pins=PINS,
    ) != baseline
    assert build_request_fingerprint(
        task_id=task_id,
        team_id=uuid4(),
        signal_id=signal_id,
        signal_snapshot_ref=snapshot_ref,
        signal_content_hash=content_hash,
        policy_version=7,
        matching_pins=PINS,
    ) != baseline
    assert build_request_fingerprint(
        task_id=task_id,
        team_id=team_id,
        signal_id=uuid4(),
        signal_snapshot_ref=snapshot_ref,
        signal_content_hash=content_hash,
        policy_version=7,
        matching_pins=PINS,
    ) != baseline

    as_of_one = datetime(2026, 12, 13, 12, 0, 0, 123456, tzinfo=timezone.utc)
    as_of_two = datetime(2026, 12, 13, 13, 0, 0, 654321, tzinfo=timezone.utc)
    first_requester = canonical_operator_identity(
        "https://host.example/identity", "operator-42"
    )
    second_requester = canonical_operator_identity(
        "https://host.example/identity", "operator-99"
    )
    payload_one = build_request_event_payload(
        task_id=task_id,
        team_id=team_id,
        signal_id=signal_id,
        signal_snapshot_ref=snapshot_ref,
        signal_content_hash=content_hash,
        as_of=as_of_one,
        team_revision_watermark=0,
        policy_version=7,
        requested_by_principal=first_requester,
        matching_pins=PINS,
    )
    payload_two = build_request_event_payload(
        task_id=task_id,
        team_id=team_id,
        signal_id=signal_id,
        signal_snapshot_ref=snapshot_ref,
        signal_content_hash=content_hash,
        as_of=as_of_two,
        team_revision_watermark=99,
        policy_version=7,
        requested_by_principal=second_requester,
        matching_pins=PINS,
    )
    assert set(payload_one) == request_event_payload_keys()
    assert len(payload_one) == 17
    assert payload_one["request_fingerprint"] == payload_two["request_fingerprint"]
    assert payload_one["as_of"].endswith("123456Z")
    assert payload_two["as_of"].endswith("654321Z")
    assert payload_one["team_revision_watermark"] == 0
    assert payload_two["team_revision_watermark"] == 99
    assert (
        payload_one["requested_by_principal"]
        != payload_two["requested_by_principal"]
    )


def test_matching_pins_and_request_reject_invalid_shapes() -> None:
    with pytest.raises(ValueError):
        TriageSignalMatchingPins(
            schema_version=True,
            matcher_id="test.matcher",
            matcher_version="v1",
            embedding_space_key="test.embedding",
            chunking_version="v1",
        )
    with pytest.raises(ValueError):
        TriageSignalMatchingPins(
            schema_version=1,
            matcher_id=" ",
            matcher_version="v1",
            embedding_space_key="test.embedding",
            chunking_version="v1",
        )
    with pytest.raises(ValueError):
        TriageSignalMatchingPins(
            schema_version=1,
            matcher_id="test.matcher",
            matcher_version="v1",
            embedding_space_key="test.embedding",
            chunking_version="v1",
            future_pin="unsupported",
        )
    with pytest.raises(ValueError):
        TriageSignalTaskRequest(
            signal_id=uuid4(),
            team_id=uuid4(),
        )


def test_matching_pins_fail_closed_until_d4b_is_configured(monkeypatch) -> None:
    monkeypatch.setattr(triage_creation, "_CURRENT_TRIAGE_MATCHING_PINS", None)
    with pytest.raises(
        TriageSignalTaskConfigurationError,
        match="triage_matching_pins_not_configured",
    ):
        current_triage_matching_pins()


def test_current_triage_matching_pins_match_live_embedding_space() -> None:
    pins = current_triage_matching_pins()
    configuration = (
        '{"adapter":"openai-embeddings-v1",'
        '"base_url":"http://192.168.1.51:1234/v1",'
        '"request_contract":"openai-compatible-embeddings-v1"}'
    )
    space = EmbeddingSpace(
        provider="openai_compatible",
        model="text-embedding-bge-m3",
        revision=(
            "metadata-sha256:"
            "e8ffcf172118d67251eccbf45916e407b7e0537deef08f70bbd62e86518e9c69"
        ),
        dimensions=1024,
        configuration=configuration,
    )

    assert pins.matcher_id == TRIAGE_MATCHER_ID
    assert pins.matcher_version == TRIAGE_MATCHER_VERSION
    assert pins.chunking_version == TRIAGE_CHUNKING_VERSION
    assert pins.embedding_space_key == space.key


def test_control_room_uses_frozen_pins_for_task_and_request_event(
    session_factory, triage_context
) -> None:
    team_id = triage_context["team_id"]
    signal_id = triage_context["signal_id"]
    with session_factory() as session, session.begin():
        result = create_triage_signal_task(
            session,
            principal=_principal(team_id),
            request=triage_context["request"],
            matching_pins=None,
        )

    task_id = canonical_triage_task_id(team_id, signal_id)
    assert result.outcome == "created"
    assert result.task_id == task_id

    with session_factory() as session:
        task = session.get(Task, task_id)
        request_event = session.scalar(
            select(Event).where(
                Event.task_id == task_id,
                Event.type == REQUEST_EVENT_TYPE,
            )
        )
    assert task is not None
    assert task.task_type == "triage_signal"
    assert task.team_id == team_id
    assert task.signal_id == signal_id
    assert request_event is not None
    assert request_event.payload["matching_pins"] == (
        current_triage_matching_pins().model_dump(mode="json")
    )
    assert request_event.payload["matcher_id"] == "rw4.chunk_max_cosine"
    assert request_event.payload["matcher_version"] == "v1"
    assert request_event.payload["embedding_space_key"] == (
        "sha256:085c228afad8207e4c1693c161901d33266ad6835de78e13001a2db8aa19ed1b"
    )
    assert request_event.payload["chunking_version"] == (
        "r6d-char-1200-overlap-150-v1"
    )


def test_control_room_requires_caller_owned_active_transaction(
    session_factory, triage_context
) -> None:
    with session_factory() as session:
        assert not session.in_transaction()
        with pytest.raises(
            TriageSignalTaskProtocolError,
            match="triage_creator_requires_active_transaction",
        ):
            create_triage_signal_task(
                session,
                principal=_principal(triage_context["team_id"]),
                request=triage_context["request"],
                matching_pins=PINS,
            )


@pytest.mark.parametrize("isolation", ["REPEATABLE READ", "SERIALIZABLE"])
def test_isolation_guard_runs_before_any_task_probe(
    session_factory, database_engine, triage_context, isolation
) -> None:
    statements: list[str] = []

    def capture(connection, cursor, statement, parameters, context, executemany):
        statements.append(statement.lower())

    event.listen(database_engine, "before_cursor_execute", capture)
    try:
        with session_factory() as session:
            session.connection(
                execution_options={"isolation_level": isolation}
            )
            with pytest.raises(
                TriageSignalTaskProtocolError,
                match="triage_creator_requires_read_committed",
            ):
                create_triage_signal_task(
                    session,
                    principal=_principal(triage_context["team_id"]),
                    request=triage_context["request"],
                    matching_pins=PINS,
                )
            session.rollback()
    finally:
        event.remove(database_engine, "before_cursor_execute", capture)

    assert any("show transaction_isolation" in statement for statement in statements)
    assert not any(
        any(
            f"from {table}" in statement
            for table in ("tasks", "teams", "signals", "team_policies")
        )
        for statement in statements
    )


@pytest.mark.parametrize("grant_count", [0, 2])
def test_invalid_triage_grant_count_precedes_task_existence_probe(
    session_factory, database_engine, triage_context, grant_count
) -> None:
    team_id = triage_context["team_id"]
    task_result = _create(
        session_factory, team_id, triage_context["signal_id"]
    )
    assert task_result.task_id is not None
    extra = (
        (OperatorGrant(uuid4(), "triage_signal"),)
        if grant_count == 2
        else ()
    )
    grants = (
        frozenset(extra)
        if grant_count == 0
        else frozenset(
            {
                OperatorGrant(team_id, "triage_signal"),
                *extra,
            }
        )
    )
    principal = TrustedOperatorPrincipal(
        issuer="https://host.example/identity",
        subject="operator-unauthorized",
        grants=grants,
    )
    statements: list[str] = []

    def capture(connection, cursor, statement, parameters, context, executemany):
        statements.append(statement.lower())

    event.listen(database_engine, "before_cursor_execute", capture)
    try:
        with session_factory() as session, session.begin():
            with pytest.raises(OperatorNotAuthorized):
                create_triage_signal_task(
                    session,
                    principal=principal,
                    request=triage_context["request"],
                    matching_pins=PINS,
                )
    finally:
        event.remove(database_engine, "before_cursor_execute", capture)

    assert any("show transaction_isolation" in statement for statement in statements)
    assert not any("from tasks" in statement for statement in statements)


def test_invalid_principal_is_rejected_before_task_probe(
    session_factory, database_engine, triage_context
) -> None:
    statements: list[str] = []

    def capture(connection, cursor, statement, parameters, context, executemany):
        statements.append(statement.lower())

    event.listen(database_engine, "before_cursor_execute", capture)
    try:
        with session_factory() as session, session.begin():
            with pytest.raises(InvalidOperatorPrincipal):
                create_triage_signal_task(
                    session,
                    principal=object(),
                    request=triage_context["request"],
                    matching_pins=PINS,
                )
    finally:
        event.remove(database_engine, "before_cursor_execute", capture)
    assert not any("from tasks" in statement for statement in statements)


def test_create_and_replay_preserve_first_writer_metadata(
    session_factory, privileged_database_engine, triage_context
) -> None:
    team_id = triage_context["team_id"]
    signal_id = triage_context["signal_id"]
    first = _create(session_factory, team_id, signal_id)
    assert first.outcome == "created"
    assert first.task_id == canonical_triage_task_id(team_id, signal_id)
    assert first.as_of is not None and first.as_of.endswith("Z")
    assert first.team_revision_watermark == 0

    with privileged_database_engine.begin() as connection:
        connection.execute(
            text(
                """
                UPDATE teams
                SET world_memory_revision = 42
                WHERE id = :team_id
                """
            ),
            {"team_id": team_id},
        )

    replay_same = _create(session_factory, team_id, signal_id)
    replay_other = _create(
        session_factory, team_id, signal_id, subject="operator-99"
    )
    assert replay_same.outcome == "replayed"
    assert replay_other.outcome == "replayed"
    for replay in (replay_same, replay_other):
        assert replay.task_id == first.task_id
        assert replay.policy_version == first.policy_version
        assert replay.as_of == first.as_of
        assert replay.team_revision_watermark == first.team_revision_watermark
        assert replay.requested_by_principal == first.requested_by_principal
    assert replay_other.requested_by_principal == canonical_operator_identity(
        "https://host.example/identity", "operator-42"
    )
    assert replay_other.requested_by_principal != canonical_operator_identity(
        "https://host.example/identity", "operator-99"
    )
    assert _count_task_and_request_event(session_factory, first.task_id) == (1, 1)


def test_outer_rollback_leaves_no_task_or_request_event(
    session_factory, triage_context
) -> None:
    task_id = canonical_triage_task_id(
        triage_context["team_id"], triage_context["signal_id"]
    )
    with session_factory() as session:
        session.begin()
        result = create_triage_signal_task(
            session,
            principal=_principal(triage_context["team_id"]),
            request=triage_context["request"],
            matching_pins=PINS,
        )
        assert result.outcome == "created"
        session.rollback()
    assert _count_task_and_request_event(session_factory, task_id) == (0, 0)


def test_inactive_team_rejected_for_creation_and_replay(
    session_factory, privileged_database_engine, triage_context
) -> None:
    team_id = triage_context["team_id"]
    signal_id = triage_context["signal_id"]
    with privileged_database_engine.begin() as connection:
        connection.exec_driver_sql("SET LOCAL session_replication_role = 'replica'")
        connection.execute(
            text("UPDATE teams SET status = 'inactive' WHERE id = :team_id"),
            {"team_id": team_id},
        )
    with pytest.raises(
        TriageSignalTaskIneligible, match="triage_team_not_active"
    ):
        _create(session_factory, team_id, signal_id)

    with privileged_database_engine.begin() as connection:
        connection.exec_driver_sql("SET LOCAL session_replication_role = 'replica'")
        connection.execute(
            text("UPDATE teams SET status = 'active' WHERE id = :team_id"),
            {"team_id": team_id},
        )
    first = _create(session_factory, team_id, signal_id)
    assert first.task_id is not None
    with privileged_database_engine.begin() as connection:
        connection.exec_driver_sql("SET LOCAL session_replication_role = 'replica'")
        connection.execute(
            text("UPDATE teams SET status = 'inactive' WHERE id = :team_id"),
            {"team_id": team_id},
        )
    with pytest.raises(
        TriageSignalTaskIneligible, match="triage_team_not_active"
    ):
        _create(session_factory, team_id, signal_id)


def test_missing_team_is_rejected_before_resolving_existing_replay(
    session_factory, privileged_database_engine, triage_context
) -> None:
    first = _create(
        session_factory, triage_context["team_id"], triage_context["signal_id"]
    )
    assert first.task_id is not None
    with privileged_database_engine.begin() as connection:
        connection.exec_driver_sql("SET LOCAL session_replication_role = 'replica'")
        connection.execute(
            text("DELETE FROM teams WHERE id = :team_id"),
            {"team_id": triage_context["team_id"]},
        )
    with pytest.raises(TriageSignalTaskIneligible, match="triage_team_missing"):
        _create(
            session_factory, triage_context["team_id"], triage_context["signal_id"]
        )


def test_missing_team_is_rejected_before_signal_lookup(
    session_factory, triage_context
) -> None:
    missing_team_id = uuid4()
    with pytest.raises(TriageSignalTaskIneligible, match="triage_team_missing"):
        _create(
            session_factory,
            missing_team_id,
            triage_context["signal_id"],
        )


def test_missing_signal_and_domain_mismatch_fail_closed(
    session_factory, privileged_database_engine, triage_context
) -> None:
    team_id = triage_context["team_id"]
    with pytest.raises(TriageSignalTaskIneligible, match="triage_signal_not_found"):
        _create(session_factory, team_id, uuid4())

    with privileged_database_engine.begin() as connection:
        connection.exec_driver_sql("SET LOCAL session_replication_role = 'replica'")
        connection.execute(
            text(
                "UPDATE signals SET domain = 'different-domain' "
                "WHERE id = :signal_id"
            ),
            {"signal_id": triage_context["signal_id"]},
        )
    with pytest.raises(
        TriageSignalTaskIneligible,
        match="triage_signal_team_domain_mismatch",
    ):
        _create(session_factory, team_id, triage_context["signal_id"])


def test_greatest_policy_source_mismatch_does_not_fall_back(
    session_factory, triage_context
) -> None:
    with session_factory.begin() as session:
        session.add(
            TeamPolicy(
                id=uuid4(),
                team_id=triage_context["team_id"],
                version=2,
                rules={
                    "sources": [
                        {
                            "origin_url": "https://other.example/source",
                            "source_type": "other_feed",
                        }
                    ]
                },
            )
        )
    with pytest.raises(
        TriageSignalTaskIneligible,
        match="triage_signal_source_not_in_greatest_team_policy",
    ):
        _create(
            session_factory,
            triage_context["team_id"],
            triage_context["signal_id"],
        )
    task_id = canonical_triage_task_id(
        triage_context["team_id"], triage_context["signal_id"]
    )
    assert _count_task_and_request_event(session_factory, task_id) == (0, 0)


def test_malformed_greatest_policy_fails_closed_without_fallback(
    session_factory, triage_context
) -> None:
    with session_factory.begin() as session:
        session.add(
            TeamPolicy(
                id=uuid4(),
                team_id=triage_context["team_id"],
                version=2,
                rules={"sources": [{"origin_url": None, "source_type": "feed"}]},
            )
        )
    with pytest.raises(
        TriageSignalTaskCorrupt,
        match="triage_team_policy_source_entry_malformed",
    ):
        _create(
            session_factory,
            triage_context["team_id"],
            triage_context["signal_id"],
        )


def test_legacy_null_intake_witness_rejected(
    session_factory, privileged_database_engine, triage_context
) -> None:
    ingest_task_id = _seed_task_id(session_factory, triage_context["team_id"])
    with privileged_database_engine.begin() as connection:
        connection.exec_driver_sql("SET LOCAL session_replication_role = 'replica'")
        connection.execute(
            text(
                """
                UPDATE events
                SET intake_witness_version = NULL
                WHERE task_id = :task_id
                  AND type IN ('signal_ingested', 'fetch_no_change')
                """
            ),
            {"task_id": ingest_task_id},
        )
    with pytest.raises(
        TriageSignalTaskIneligible,
        match="triage_signal_post_cutover_intake_witness_missing",
    ):
        _create(
            session_factory,
            triage_context["team_id"],
            triage_context["signal_id"],
        )


def _seed_task_id(session_factory, team_id: UUID) -> UUID:
    with session_factory() as session:
        return session.scalar(
            select(Task.id)
            .where(Task.team_id == team_id, Task.task_type == "ingest_source")
            .limit(1)
        )


def test_policy_change_and_matching_pin_change_conflict_on_replay(
    session_factory, triage_context
) -> None:
    team_id = triage_context["team_id"]
    signal_id = triage_context["signal_id"]
    first = _create(session_factory, team_id, signal_id)
    assert first.task_id is not None

    with pytest.raises(
        TriageSignalTaskConflict, match="triage_matching_pins_changed"
    ):
        _create(
            session_factory,
            team_id,
            signal_id,
            matching_pins=CHANGED_PINS,
        )

    with session_factory.begin() as session:
        session.add(
            TeamPolicy(
                id=uuid4(),
                team_id=team_id,
                version=2,
                rules={
                    "sources": [
                        {
                            "origin_url": triage_context["origin_url"],
                            "source_type": triage_context["source_type"],
                        }
                    ]
                },
            )
        )
    with pytest.raises(TriageSignalTaskConflict, match="triage_policy_version_changed"):
        _create(session_factory, team_id, signal_id)


def test_missing_request_event_fails_closed(
    session_factory, privileged_database_engine, triage_context
) -> None:
    first = _create(
        session_factory, triage_context["team_id"], triage_context["signal_id"]
    )
    assert first.task_id is not None
    with privileged_database_engine.begin() as connection:
        connection.exec_driver_sql("SET LOCAL session_replication_role = 'replica'")
        connection.execute(
            text(
                """
                DELETE FROM events
                WHERE task_id = :task_id AND type = :event_type
                """
            ),
            {"task_id": first.task_id, "event_type": REQUEST_EVENT_TYPE},
        )
    with pytest.raises(
        TriageSignalTaskCorrupt,
        match="triage_request_event_count_or_shape_invalid",
    ):
        _create(
            session_factory, triage_context["team_id"], triage_context["signal_id"]
        )


def test_malformed_request_event_fails_closed(
    session_factory, privileged_database_engine, triage_context
) -> None:
    first = _create(
        session_factory, triage_context["team_id"], triage_context["signal_id"]
    )
    assert first.task_id is not None
    with privileged_database_engine.begin() as connection:
        connection.exec_driver_sql("SET LOCAL session_replication_role = 'replica'")
        connection.execute(
            text(
                """
                UPDATE events
                SET payload = payload || CAST(:extra AS jsonb)
                WHERE task_id = :task_id AND type = :event_type
                """
            ),
            {
                "extra": json.dumps({"unexpected": True}),
                "task_id": first.task_id,
                "event_type": REQUEST_EVENT_TYPE,
            },
        )
    with pytest.raises(
        TriageSignalTaskCorrupt, match="triage_request_event_keys_invalid"
    ):
        _create(
            session_factory, triage_context["team_id"], triage_context["signal_id"]
        )


def test_duplicate_request_event_fails_closed(
    session_factory, privileged_database_engine, triage_context
) -> None:
    first = _create(
        session_factory, triage_context["team_id"], triage_context["signal_id"]
    )
    assert first.task_id is not None
    with privileged_database_engine.begin() as connection:
        connection.exec_driver_sql(
            "DROP INDEX uq_events_triage_signal_requested_task"
        )
    with session_factory.begin() as session:
        original = session.scalar(
            select(Event).where(
                Event.task_id == first.task_id,
                Event.type == REQUEST_EVENT_TYPE,
            )
        )
        assert original is not None
        session.add(
            Event(
                id=uuid4(),
                task_id=first.task_id,
                type=REQUEST_EVENT_TYPE,
                payload=dict(original.payload),
                created_at=datetime.now(timezone.utc),
            )
        )
    with pytest.raises(
        TriageSignalTaskCorrupt,
        match="triage_request_event_count_or_shape_invalid",
    ):
        _create(
            session_factory, triage_context["team_id"], triage_context["signal_id"]
        )


def test_task_identity_mismatch_fails_closed(session_factory, triage_context) -> None:
    other_signal_id = uuid4()
    with session_factory.begin() as session:
        session.add(
            Signal(
                id=other_signal_id,
                domain="test_domain",
                source_type=triage_context["source_type"],
                origin_url=triage_context["origin_url"] + "/other",
                fetched_at=datetime.now(timezone.utc),
                content_hash="sha256:" + "b" * 64,
                snapshot_ref="fixture/identity-mismatch",
            )
        )
        session.flush()
        _insert_task_sql(
            session,
            task_id=canonical_triage_task_id(
                triage_context["team_id"], triage_context["signal_id"]
            ),
            team_id=triage_context["team_id"],
            signal_id=other_signal_id,
        )
    with pytest.raises(
        TriageSignalTaskCorrupt, match="triage_task_envelope_mismatch"
    ):
        _create(
            session_factory, triage_context["team_id"], triage_context["signal_id"]
        )


@pytest.mark.parametrize(
    ("column", "value"),
    [
        ("snapshot_ref", "fixture/changed-snapshot"),
        ("content_hash", "sha256:" + "b" * 64),
    ],
)
def test_replay_rejects_changed_signal_snapshot_or_content_hash(
    session_factory,
    privileged_database_engine,
    triage_context,
    column: str,
    value: str,
) -> None:
    _create(session_factory, triage_context["team_id"], triage_context["signal_id"])
    update_statements = {
        "snapshot_ref": (
            "UPDATE signals SET snapshot_ref = :value WHERE id = :signal_id"
        ),
        "content_hash": (
            "UPDATE signals SET content_hash = :value WHERE id = :signal_id"
        ),
    }
    with privileged_database_engine.begin() as connection:
        connection.exec_driver_sql("SET LOCAL session_replication_role = 'replica'")
        connection.execute(
            text(update_statements[column]),
            {"value": value, "signal_id": triage_context["signal_id"]},
        )
    with pytest.raises(
        TriageSignalTaskConflict,
        match="triage_signal_snapshot_or_hash_changed",
    ):
        _create(
            session_factory, triage_context["team_id"], triage_context["signal_id"]
        )


def test_watch_test_app_can_create_and_replay_triage_task(
    session_factory, application_session_factory, triage_context
) -> None:
    first = _create(
        application_session_factory,
        triage_context["team_id"],
        triage_context["signal_id"],
    )
    replay = _create(
        application_session_factory,
        triage_context["team_id"],
        triage_context["signal_id"],
        subject="operator-app-replay",
    )
    assert first.outcome == "created"
    assert replay.outcome == "replayed"
    assert replay.task_id == first.task_id
    assert _count_task_and_request_event(session_factory, first.task_id) == (1, 1)


def test_direct_insert_trigger_blocks_behind_creator_team_lock(
    session_factory,
    database_engine,
    triage_context,
    prerequisites,
    snapshot_store,
) -> None:
    # Use a distinct ingestion Task: the prerequisite Task already has a
    # committed outcome for the first Signal created by triage_context.
    second_task_id = uuid4()
    with session_factory.begin() as session:
        session.add(
            Task(
                id=second_task_id,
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
    second_signal = IngestionService(session_factory, snapshot_store).ingest(
        make_proposal(
            prerequisites,
            content=b"second signal for Team lock proof",
            task_id=second_task_id,
        )
    )
    direct_task_id = canonical_triage_task_id(
        triage_context["team_id"], second_signal.signal_id
    )

    creator_paused = threading.Event()
    release_creator = threading.Event()
    direct_insert_started = threading.Event()
    backend_pid: list[int] = []
    hook_state = {"creator_pause_used": False}

    def pause_creator_before_task_insert(
        connection, cursor, statement, parameters, context, executemany
    ):
        normalized = " ".join(statement.lower().split())
        if (
            not hook_state["creator_pause_used"]
            and normalized.startswith("insert into tasks")
        ):
            hook_state["creator_pause_used"] = True
            creator_paused.set()
            assert release_creator.wait(timeout=10)

    def direct_insert():
        with session_factory() as session, session.begin():
            backend_pid.append(
                session.scalar(text("SELECT pg_backend_pid()"))
            )
            direct_insert_started.set()
            _insert_task_sql(
                session,
                task_id=direct_task_id,
                team_id=triage_context["team_id"],
                signal_id=second_signal.signal_id,
            )

    event.listen(
        database_engine, "before_cursor_execute", pause_creator_before_task_insert
    )
    try:
        with ThreadPoolExecutor(max_workers=2) as pool:
            creator = pool.submit(
                OperatorApplicationAdapter(session_factory).create_triage_signal_task,
                _principal(triage_context["team_id"]),
                triage_context["request"],
                matching_pins=PINS,
            )
            assert creator_paused.wait(timeout=5)
            writer = pool.submit(direct_insert)
            assert direct_insert_started.wait(timeout=5)
            assert backend_pid

            deadline = time.monotonic() + 5
            observed_lock_wait = False
            while time.monotonic() < deadline:
                with session_factory() as observer:
                    wait_type = observer.scalar(
                        text(
                            """
                            SELECT wait_event_type
                            FROM pg_stat_activity
                            WHERE pid = :pid
                            """
                        ),
                        {"pid": backend_pid[0]},
                    )
                if wait_type == "Lock":
                    observed_lock_wait = True
                    break
                time.sleep(0.02)

            try:
                assert observed_lock_wait, (
                    "direct triage INSERT did not wait on the Control Room Team lock"
                )
            finally:
                release_creator.set()

            created = creator.result(timeout=10)
            writer.result(timeout=10)
    finally:
        release_creator.set()
        event.remove(
            database_engine, "before_cursor_execute", pause_creator_before_task_insert
        )

    assert created.outcome == "created"
    assert _count_task_and_request_event(
        session_factory, created.task_id
    ) == (1, 1)
    assert _count_task_and_request_event(
        session_factory, direct_task_id
    ) == (1, 0)

def test_reverse_direct_sql_first_winner_is_not_origin_attested(
    session_factory, triage_context
) -> None:
    team_id = triage_context["team_id"]
    signal_id = triage_context["signal_id"]
    principal = _principal(team_id)
    task_id = canonical_triage_task_id(team_id, signal_id)

    # This is an intentionally unsupported out-of-band writer demonstration.
    # It takes the same Team lock, writes a valid-looking canonical Task/Event,
    # and commits before the Control Room is invoked.
    with session_factory() as session, session.begin():
        CanonicalLockCoordinator(session).lock_team(team_id)
        assert _insert_valid_direct_winner(
            session,
            team_id=team_id,
            signal_id=signal_id,
            principal=principal,
        ) == task_id

    replay = OperatorApplicationAdapter(session_factory).create_triage_signal_task(
        principal, _request(signal_id), matching_pins=PINS
    )
    assert replay.outcome == "replayed"
    assert replay.task_id == task_id
    assert _count_task_and_request_event(session_factory, task_id) == (1, 1)


def test_protected_recheck_retries_with_fresh_session_to_replay_winner(
    session_factory, database_engine, triage_context, monkeypatch
) -> None:
    from core import operator_application as operator_application_module

    probe_barrier = threading.Barrier(2)
    count_lock = threading.Lock()
    probe_count = 0
    observed_outcomes: list[str] = []
    outcome_lock = threading.Lock()
    original_create = operator_application_module._create_triage_signal_task

    def synchronize_first_probes(
        connection, cursor, statement, parameters, context, executemany
    ):
        nonlocal probe_count
        normalized = " ".join(statement.lower().split())
        if normalized.startswith("select tasks.id from tasks"):
            with count_lock:
                probe_count += 1
                should_wait = probe_count <= 2
            if should_wait:
                probe_barrier.wait(timeout=10)

    def record_outcome(session, **kwargs):
        result = original_create(session, **kwargs)
        with outcome_lock:
            observed_outcomes.append(result.outcome)
        return result

    monkeypatch.setattr(
        operator_application_module,
        "_create_triage_signal_task",
        record_outcome,
    )
    event.listen(database_engine, "before_cursor_execute", synchronize_first_probes)
    try:
        adapter = OperatorApplicationAdapter(session_factory)
        principal = _principal(triage_context["team_id"])
        request = _request(triage_context["signal_id"])
        with ThreadPoolExecutor(max_workers=2) as pool:
            futures = [
                pool.submit(
                    adapter.create_triage_signal_task,
                    principal,
                    request,
                    matching_pins=PINS,
                )
                for _ in range(2)
            ]
            results = [future.result(timeout=20) for future in futures]
    finally:
        event.remove(
            database_engine, "before_cursor_execute", synchronize_first_probes
        )

    assert {result.outcome for result in results} == {"created", "replayed"}
    assert results[0].task_id == results[1].task_id
    assert "retry_required" in observed_outcomes
    assert "replayed" in observed_outcomes
    assert _count_task_and_request_event(
        session_factory, results[0].task_id
    ) == (1, 1)


def test_final_task_pk_conflict_is_terminal_and_writes_no_event(
    session_factory,
    database_engine,
    privileged_database_engine,
    triage_context,
    monkeypatch,
) -> None:
    from core import operator_application as operator_application_module

    task_id = canonical_triage_task_id(
        triage_context["team_id"], triage_context["signal_id"]
    )
    # The conflict models a broken/disabled lock guard: an out-of-band writer
    # inserts after the protected recheck but before the final INSERT. The
    # Task trigger is disabled only inside this isolated disposable database.
    with privileged_database_engine.begin() as connection:
        connection.exec_driver_sql(
            "ALTER TABLE tasks DISABLE TRIGGER trg_tasks_triage_team_lock"
        )

    inserted_competitor = False
    original_create = operator_application_module._create_triage_signal_task
    invocation_count = 0

    def count_invocation(session, **kwargs):
        nonlocal invocation_count
        invocation_count += 1
        return original_create(session, **kwargs)

    monkeypatch.setattr(
        operator_application_module,
        "_create_triage_signal_task",
        count_invocation,
    )

    def insert_conflicting_winner(
        connection, cursor, statement, parameters, context, executemany
    ):
        nonlocal inserted_competitor
        normalized = " ".join(statement.lower().split())
        if (
            not inserted_competitor
            and normalized.startswith("insert into tasks")
        ):
            inserted_competitor = True
            with session_factory() as competitor, competitor.begin():
                _insert_task_sql(
                    competitor,
                    task_id=task_id,
                    team_id=triage_context["team_id"],
                    signal_id=triage_context["signal_id"],
                )

    event.listen(database_engine, "before_cursor_execute", insert_conflicting_winner)
    try:
        with pytest.raises(
            TriageSignalTaskProtocolError,
            match="triage_task_primary_key_conflict_after_protected_recheck",
        ):
            _create(
                session_factory,
                triage_context["team_id"],
                triage_context["signal_id"],
            )
    finally:
        event.remove(
            database_engine, "before_cursor_execute", insert_conflicting_winner
        )
        with privileged_database_engine.begin() as connection:
            connection.exec_driver_sql(
                "ALTER TABLE tasks ENABLE TRIGGER trg_tasks_triage_team_lock"
            )

    assert inserted_competitor
    assert invocation_count == 1
    assert _count_task_and_request_event(session_factory, task_id) == (1, 0)


def test_outer_adapter_stops_after_three_retry_required_results(
    session_factory,
    database_engine,
    triage_context,
    monkeypatch,
) -> None:
    from core import operator_application as operator_application_module

    original_create = operator_application_module._create_triage_signal_task
    observed_sessions: list[Session] = []
    observed_outcomes: list[str] = []

    def record_invocation(session, **kwargs):
        observed_sessions.append(session)
        result = original_create(session, **kwargs)
        observed_outcomes.append(result.outcome)
        return result

    monkeypatch.setattr(
        operator_application_module,
        "_create_triage_signal_task",
        record_invocation,
    )

    task_id = canonical_triage_task_id(
        triage_context["team_id"], triage_context["signal_id"]
    )
    probe_count = 0
    injection_guard = threading.local()

    def before_probe(connection, cursor, statement, parameters, context, executemany):
        nonlocal probe_count
        normalized = " ".join(statement.lower().split())
        if (
            getattr(injection_guard, "active", False)
            or not normalized.startswith("select tasks.id from tasks")
        ):
            return
        probe_count += 1
        if probe_count > 1:
            injection_guard.active = True
            try:
                with session_factory() as competitor, competitor.begin():
                    competitor.execute(
                        text("DELETE FROM tasks WHERE id = :task_id"),
                        {"task_id": task_id},
                    )
            finally:
                injection_guard.active = False

    def after_probe(connection, cursor, statement, parameters, context, executemany):
        normalized = " ".join(statement.lower().split())
        if (
            getattr(injection_guard, "active", False)
            or not normalized.startswith("select tasks.id from tasks")
        ):
            return
        injection_guard.active = True
        try:
            # Commit a competing winner after each empty preflight SELECT. The
            # protected Team-lock recheck must return retry_required. Before
            # the next fresh invocation, remove the previous no-Event winner
            # so the same two-session interleaving can be reproduced.
            with session_factory() as competitor, competitor.begin():
                _insert_task_sql(
                    competitor,
                    task_id=task_id,
                    team_id=triage_context["team_id"],
                    signal_id=triage_context["signal_id"],
                )
        finally:
            injection_guard.active = False

    event.listen(database_engine, "before_cursor_execute", before_probe)
    event.listen(database_engine, "after_cursor_execute", after_probe)
    try:
        with pytest.raises(
            TriageSignalTaskRetryExhausted,
            match="triage_creator_retry_exhausted",
        ):
            OperatorApplicationAdapter(session_factory).create_triage_signal_task(
                _principal(triage_context["team_id"]),
                triage_context["request"],
                matching_pins=PINS,
            )
    finally:
        event.remove(database_engine, "before_cursor_execute", before_probe)
        event.remove(database_engine, "after_cursor_execute", after_probe)

    assert probe_count == 3
    assert observed_outcomes == ["retry_required", "retry_required", "retry_required"]
    assert len(observed_sessions) == 3
    assert len({id(session) for session in observed_sessions}) == 3
    assert all(not session.in_transaction() for session in observed_sessions)
    assert _count_task_and_request_event(session_factory, task_id) == (1, 0)
