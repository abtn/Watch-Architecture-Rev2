"""PostgreSQL proof matrix for RW4-1 physical guards and role boundaries."""

from __future__ import annotations

import hashlib
import json
import os
from dataclasses import dataclass
from datetime import datetime, timezone
from queue import Queue
from threading import Barrier, Thread
from time import monotonic, sleep
from uuid import UUID, uuid4

import pytest
from sqlalchemy import Engine, create_engine, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session, sessionmaker

from core.database_locking import CanonicalLockCoordinator
from core.models import Event, Signal, Task, Team, TeamPolicy
from core.models import Thread as WatchThread

pytestmark = pytest.mark.isolated_db

DEFERRED_REASONS = (
    "no_eligible_thread",
    "ambiguous_thread_match",
    "insufficient_evidence",
    "no_compatible_evidence",
    "evidence_limit_exceeded",
    "dormant_thread_requires_reactivation",
)
IDENTITY_VERSION = "triage_identity_v1"
OLD_TIMESTAMP = datetime(2000, 1, 1, tzinfo=timezone.utc)


@dataclass(frozen=True)
class RW41Graph:
    team_id: UUID
    policy_id: UUID
    task_id: UUID
    triage_task_id: UUID
    signal: Signal
    thread_id: UUID


def _sqlstate(error: DBAPIError) -> str | None:
    return getattr(error.orig, "sqlstate", None)


def _constraint_name(error: DBAPIError) -> str | None:
    diagnostic = getattr(error.orig, "diag", None)
    return getattr(diagnostic, "constraint_name", None)


def _assert_db_error(
    engine: Engine,
    action,
    expected_sqlstate: str,
    constraint_name: str | None = None,
) -> None:
    with engine.connect() as connection:
        transaction = connection.begin()
        try:
            action(connection)
        except DBAPIError as error:
            transaction.rollback()
            assert _sqlstate(error) == expected_sqlstate, repr(error)
            if constraint_name is not None:
                assert _constraint_name(error) == constraint_name
        else:
            transaction.rollback()
            pytest.fail(f"expected PostgreSQL SQLSTATE {expected_sqlstate}")


def _assert_sqlstate(
    engine: Engine,
    statement: str,
    parameters: dict | None,
    expected_sqlstate: str,
    constraint_name: str | None = None,
) -> None:
    _assert_db_error(
        engine,
        lambda connection: connection.execute(text(statement), parameters or {}),
        expected_sqlstate,
        constraint_name,
    )


def _new_signal(session: Session, domain: str, label: str) -> Signal:
    signal_id = uuid4()
    digest = hashlib.sha256(f"{label}:{signal_id}".encode()).hexdigest()
    signal = Signal(
        id=signal_id,
        domain=domain,
        source_type="test_feed",
        origin_url=f"https://example.test/{label}/{signal_id}",
        fetched_at=datetime.now(timezone.utc),
        content_hash=f"sha256:{digest}",
        snapshot_ref=f"snap://sha256/{digest}",
    )
    session.add(signal)
    session.flush()
    return signal


def _add_triage_task(
    session: Session,
    *,
    team_id: UUID,
    signal_id: UUID,
) -> UUID:
    task_id = uuid4()
    session.add(
        Task(
            id=task_id,
            team_id=team_id,
            task_type="triage_signal",
            signal_id=signal_id,
            identity_version=IDENTITY_VERSION,
            status="pending",
            policy_version=1,
            allowed_writes=[],
            budget={},
        )
    )
    session.flush()
    return task_id


def _payload(signal: Signal) -> dict[str, str]:
    return {
        "origin_url": signal.origin_url,
        "source_type": signal.source_type,
        "content_hash": signal.content_hash,
        "signal_id": str(signal.id),
        "snapshot_ref": signal.snapshot_ref,
    }


@pytest.fixture
def rw41_graph(session_factory: sessionmaker[Session]) -> RW41Graph:
    team_id, policy_id, task_id, thread_id = (uuid4() for _ in range(4))
    domain = f"rw41-{uuid4().hex}.example"
    with session_factory.begin() as session:
        session.add(Team(id=team_id, domain=domain, status="active"))
        session.flush()
        session.add(
            TeamPolicy(
                id=policy_id,
                team_id=team_id,
                version=1,
                rules={"sources": []},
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
                budget={
                    "max_tool_calls": 0,
                    "max_cost_usd": 0.0,
                    "deadline_seconds": 60,
                },
            )
        )
        signal = _new_signal(session, domain, "base")
        triage_task_id = _add_triage_task(
            session,
            team_id=team_id,
            signal_id=signal.id,
        )
        session.add(
            WatchThread(
                id=thread_id,
                team_id=team_id,
                domain=domain,
                title="RW4-1 physical guard fixture",
                status="active",
            )
        )
        session.flush()
    return RW41Graph(
        team_id, policy_id, task_id, triage_task_id, signal, thread_id
    )


def _insert_disposition(
    connection,
    graph: RW41Graph,
    *,
    disposition: str = "deferred",
    thread_id: UUID | None = None,
    duplicate_of_signal_id: UUID | None = None,
    reason_code: str | None = "no_eligible_thread",
    identity_version: str = IDENTITY_VERSION,
    team_id: UUID | None = None,
    signal_id: UUID | None = None,
    decided_by_task_id: UUID | None = None,
    disposition_id: UUID | None = None,
) -> UUID:
    row_id = disposition_id or uuid4()
    connection.execute(
        text(
            """
            INSERT INTO public.signal_dispositions (
                id, team_id, signal_id, disposition, thread_id,
                duplicate_of_signal_id, reason_code, decided_by_task_id,
                identity_version, created_at
            )
            VALUES (
                :id, :team_id, :signal_id, :disposition, :thread_id,
                :duplicate_of_signal_id, :reason_code, :decided_by_task_id,
                :identity_version, :created_at
            )
            """
        ),
        {
            "id": row_id,
            "team_id": team_id or graph.team_id,
            "signal_id": signal_id or graph.signal.id,
            "disposition": disposition,
            "thread_id": thread_id,
            "duplicate_of_signal_id": duplicate_of_signal_id,
            "reason_code": reason_code,
            "decided_by_task_id": decided_by_task_id or graph.triage_task_id,
            "identity_version": identity_version,
            "created_at": OLD_TIMESTAMP,
        },
    )
    return row_id


def _insert_event(
    connection,
    graph: RW41Graph,
    *,
    event_type: str = "signal_ingested",
    payload: dict | list | None = None,
    task_id: UUID | None = None,
    event_id: UUID | None = None,
    marker: int | None = None,
    include_marker: bool = False,
) -> UUID:
    row_id = event_id or uuid4()
    payload_value = _payload(graph.signal) if payload is None else payload
    parameters = {
        "id": row_id,
        "task_id": task_id or graph.task_id,
        "type": event_type,
        "payload": json.dumps(payload_value),
        "created_at": datetime.now(timezone.utc),
        "marker": marker,
    }
    marker_column = ", intake_witness_version" if include_marker else ""
    marker_value = ", :marker" if include_marker else ""
    connection.execute(
        text(
            "INSERT INTO public.events "
            "(id, task_id, type, payload, created_at"
            f"{marker_column}) VALUES "
            "(:id, :task_id, :type, CAST(:payload AS jsonb), :created_at"
            f"{marker_value})"
        ),
        parameters,
    )
    return row_id


def _create_other_team(session: Session) -> tuple[Team, TeamPolicy]:
    team = Team(
        id=uuid4(),
        domain=f"other-{uuid4().hex}.example",
        status="active",
    )
    session.add(team)
    session.flush()
    policy = TeamPolicy(
        id=uuid4(),
        team_id=team.id,
        version=1,
        rules={"sources": []},
    )
    session.add(policy)
    session.flush()
    return team, policy


def _wait_until_blocked(engine: Engine, pid: int) -> None:
    deadline = monotonic() + 8
    while monotonic() < deadline:
        with engine.connect() as monitor:
            blockers = monitor.scalar(
                text("SELECT cardinality(pg_blocking_pids(:pid))"),
                {"pid": pid},
            )
        if blockers:
            return
        sleep(0.01)
    raise AssertionError(f"backend {pid} did not enter a PostgreSQL lock wait")


def _thread_update_worker(
    engine: Engine,
    pid_result: Queue[int],
    result: Queue[tuple[str | None, str | None]],
    statement: str,
    parameters: dict,
) -> None:
    with engine.connect() as connection:
        transaction = connection.begin()
        try:
            connection.execute(
                text("SET TRANSACTION ISOLATION LEVEL READ COMMITTED")
            )
            connection.execute(text("SET LOCAL lock_timeout = '8s'"))
            pid_result.put(connection.scalar(text("SELECT pg_backend_pid()")))
            connection.execute(text(statement), parameters)
            transaction.commit()
            result.put((None, None))
        except DBAPIError as error:
            transaction.rollback()
            result.put((_sqlstate(error), _constraint_name(error)))


@pytest.mark.parametrize(
    ("disposition", "reason_code"),
    [
        ("matched", None),
        ("duplicate", None),
        *(( "deferred", reason) for reason in DEFERRED_REASONS),
    ],
)
def test_signal_disposition_valid_rows_stamp_database_time(
    database_engine: Engine,
    session_factory: sessionmaker[Session],
    rw41_graph: RW41Graph,
    disposition: str,
    reason_code: str | None,
) -> None:
    duplicate_id = None
    if disposition == "duplicate":
        with session_factory.begin() as session:
            duplicate_id = _new_signal(
                session, rw41_graph.signal.domain, "duplicate-target"
            ).id
    with database_engine.begin() as connection:
        db_before = connection.scalar(text("SELECT clock_timestamp()"))
        _insert_disposition(
            connection,
            rw41_graph,
            disposition=disposition,
            thread_id=rw41_graph.thread_id if disposition == "matched" else None,
            duplicate_of_signal_id=duplicate_id,
            reason_code=reason_code,
        )
        created_at = connection.scalar(
            text(
                "SELECT created_at FROM public.signal_dispositions "
                "WHERE team_id = :team_id AND signal_id = :signal_id"
            ),
            {"team_id": rw41_graph.team_id, "signal_id": rw41_graph.signal.id},
        )
        db_after = connection.scalar(text("SELECT clock_timestamp()"))
    assert created_at is not None
    assert db_before <= created_at <= db_after
    assert created_at.year != 2000


@pytest.mark.parametrize(
    "invalid_case",
    [
        "bad_disposition",
        "matched_missing_thread",
        "duplicate_with_thread",
        "deferred_missing_reason",
        "bad_identity_version",
        "self_duplicate",
        "seventh_reason",
        "alias_reason",
        "reason_on_matched",
        "reason_on_duplicate",
    ],
)
def test_signal_disposition_check_constraints_reject_invalid_rows(
    database_engine: Engine,
    rw41_graph: RW41Graph,
    invalid_case: str,
) -> None:
    values = {
        "disposition": "deferred",
        "thread_id": None,
        "duplicate_of_signal_id": None,
        "reason_code": "no_eligible_thread",
        "identity_version": IDENTITY_VERSION,
    }
    if invalid_case == "bad_disposition":
        values["disposition"] = "ignored"
        values["reason_code"] = None
    elif invalid_case == "matched_missing_thread":
        values["disposition"] = "matched"
        values["reason_code"] = None
    elif invalid_case == "duplicate_with_thread":
        values.update(
            disposition="duplicate",
            thread_id=rw41_graph.thread_id,
            duplicate_of_signal_id=uuid4(),
            reason_code=None,
        )
    elif invalid_case == "deferred_missing_reason":
        values["reason_code"] = None
    elif invalid_case == "bad_identity_version":
        values["identity_version"] = "triage_identity_v2"
    elif invalid_case == "self_duplicate":
        values.update(
            disposition="duplicate",
            duplicate_of_signal_id=rw41_graph.signal.id,
            reason_code=None,
        )
    elif invalid_case == "seventh_reason":
        values["reason_code"] = "other_reason"
    elif invalid_case == "alias_reason":
        values["reason_code"] = "no_matching_thread"
    elif invalid_case == "reason_on_matched":
        values.update(
            disposition="matched",
            thread_id=rw41_graph.thread_id,
            reason_code="no_eligible_thread",
        )
    elif invalid_case == "reason_on_duplicate":
        values.update(
            disposition="duplicate",
            duplicate_of_signal_id=uuid4(),
            reason_code="no_eligible_thread",
        )
    _assert_db_error(
        database_engine,
        lambda connection: _insert_disposition(
            connection, rw41_graph, **values
        ),
        "23514",
    )


def test_signal_disposition_team_signal_pair_is_unique(
    database_engine: Engine,
    rw41_graph: RW41Graph,
) -> None:
    with database_engine.begin() as connection:
        _insert_disposition(connection, rw41_graph)
    _assert_db_error(
        database_engine,
        lambda connection: _insert_disposition(connection, rw41_graph),
        "23505",
        "uq_signal_dispositions_team_signal",
    )


@pytest.mark.parametrize(
    ("invalid_case", "expected_constraint"),
    [
        ("missing_team", "fk_signal_dispositions_team"),
        ("missing_signal", "fk_signal_dispositions_signal"),
        ("missing_duplicate_target", "fk_signal_dispositions_duplicate_signal"),
        ("missing_thread", "fk_signal_dispositions_thread_team"),
        ("cross_team_thread", "fk_signal_dispositions_thread_team"),
    ],
)
def test_signal_disposition_foreign_keys_reject_missing_or_cross_team_rows(
    database_engine: Engine,
    session_factory: sessionmaker[Session],
    rw41_graph: RW41Graph,
    invalid_case: str,
    expected_constraint: str,
) -> None:
    values = {
        "disposition": "deferred",
        "reason_code": "no_eligible_thread",
    }
    if invalid_case == "missing_team":
        values["team_id"] = uuid4()
    elif invalid_case == "missing_signal":
        values["signal_id"] = uuid4()
    elif invalid_case == "missing_duplicate_target":
        values.update(
            disposition="duplicate",
            duplicate_of_signal_id=uuid4(),
            reason_code=None,
        )
    elif invalid_case == "missing_thread":
        values.update(
            disposition="matched",
            thread_id=uuid4(),
            reason_code=None,
        )
    elif invalid_case == "cross_team_thread":
        with session_factory.begin() as session:
            other_team, _ = _create_other_team(session)
            other_thread = WatchThread(
                id=uuid4(),
                team_id=other_team.id,
                domain=other_team.domain,
                title="Cross-Team Thread",
                status="active",
            )
            session.add(other_thread)
            session.flush()
        values.update(
            disposition="matched",
            thread_id=other_thread.id,
            reason_code=None,
        )
    _assert_db_error(
        database_engine,
        lambda connection: _insert_disposition(
            connection, rw41_graph, **values
        ),
        "23503",
        expected_constraint,
    )


@pytest.mark.parametrize("operation", ["delete", "key_update"])
def test_team_delete_and_key_update_are_restricted_by_disposition_fk(
    database_engine: Engine,
    rw41_graph: RW41Graph,
    operation: str,
) -> None:
    statement = (
        "DELETE FROM public.teams WHERE id = :id"
        if operation == "delete"
        else "UPDATE public.teams SET id = :new_id WHERE id = :id"
    )
    parameters = {"id": rw41_graph.team_id}
    if operation == "key_update":
        parameters["new_id"] = uuid4()

    with database_engine.connect() as connection:
        transaction = connection.begin()
        try:
            _insert_disposition(connection, rw41_graph)

            task_fk_triggers = connection.scalars(
                text(
                    """
                    SELECT trigger_row.tgname
                    FROM pg_catalog.pg_trigger AS trigger_row
                    JOIN pg_catalog.pg_constraint AS constraint_row
                      ON constraint_row.oid = trigger_row.tgconstraint
                    WHERE trigger_row.tgrelid = 'public.tasks'::regclass
                      AND constraint_row.conrelid =
                          'public.signal_dispositions'::regclass
                      AND constraint_row.conname =
                          'fk_signal_dispositions_task_identity'
                    ORDER BY trigger_row.tgname
                    """
                )
            ).all()
            assert task_fk_triggers

            # Remove the D2 Task while bypassing only its Task-side
            # disposition-FK triggers; the outer transaction is rolled back.
            preparer = connection.dialect.identifier_preparer
            for trigger_name in task_fk_triggers:
                quoted_trigger = preparer.quote(trigger_name)
                connection.exec_driver_sql(
                    "ALTER TABLE public.tasks "
                    f"DISABLE TRIGGER {quoted_trigger}"
                )
            connection.execute(
                text("DELETE FROM public.tasks WHERE id = :id"),
                {"id": rw41_graph.triage_task_id},
            )
            for trigger_name in task_fk_triggers:
                quoted_trigger = preparer.quote(trigger_name)
                connection.exec_driver_sql(
                    "ALTER TABLE public.tasks "
                    f"ENABLE TRIGGER {quoted_trigger}"
                )

            connection.execute(
                text("DELETE FROM public.threads WHERE id = :id"),
                {"id": rw41_graph.thread_id},
            )
            connection.execute(
                text("DELETE FROM public.tasks WHERE id = :id"),
                {"id": rw41_graph.task_id},
            )
            connection.execute(
                text("DELETE FROM public.team_policies WHERE id = :id"),
                {"id": rw41_graph.policy_id},
            )

            savepoint = connection.begin_nested()
            try:
                connection.execute(text(statement), parameters)
            except DBAPIError as error:
                savepoint.rollback()
                assert _sqlstate(error) == "23503", repr(error)
                assert (
                    _constraint_name(error) == "fk_signal_dispositions_team"
                )
            else:
                savepoint.rollback()
                pytest.fail("expected fk_signal_dispositions_team to restrict Team")
        finally:
            transaction.rollback()


@pytest.mark.parametrize("operation", ["delete", "key_update"])
def test_thread_delete_and_key_update_are_restricted_by_disposition_fk(
    database_engine: Engine,
    rw41_graph: RW41Graph,
    operation: str,
) -> None:
    with database_engine.begin() as connection:
        _insert_disposition(
            connection,
            rw41_graph,
            disposition="matched",
            thread_id=rw41_graph.thread_id,
            reason_code=None,
        )
    statement = (
        "DELETE FROM public.threads WHERE id = :id"
        if operation == "delete"
        else "UPDATE public.threads SET id = :new_id WHERE id = :id"
    )
    _assert_sqlstate(
        database_engine,
        statement,
        {"id": rw41_graph.thread_id, "new_id": uuid4()},
        "23503",
        "fk_signal_dispositions_thread_team",
    )


@pytest.mark.parametrize("operation", ["update", "delete"])
def test_signal_disposition_history_is_unconditionally_immutable(
    database_engine: Engine,
    rw41_graph: RW41Graph,
    operation: str,
) -> None:
    with database_engine.begin() as connection:
        row_id = _insert_disposition(connection, rw41_graph)
    statement = (
        "UPDATE public.signal_dispositions SET reason_code = reason_code "
        "WHERE id = :id"
        if operation == "update"
        else "DELETE FROM public.signal_dispositions WHERE id = :id"
    )
    _assert_sqlstate(
        database_engine, statement, {"id": row_id}, "55000"
    )


@pytest.mark.parametrize("event_type", ["signal_ingested", "fetch_no_change"])
def test_intake_event_insert_attests_witness_and_overwrites_caller_marker(
    database_engine: Engine,
    rw41_graph: RW41Graph,
    event_type: str,
) -> None:
    with database_engine.begin() as connection:
        event_id = _insert_event(
            connection,
            rw41_graph,
            event_type=event_type,
            marker=99,
            include_marker=True,
        )
    with database_engine.connect() as connection:
        marker = connection.scalar(
            text("SELECT intake_witness_version FROM public.events WHERE id = :id"),
            {"id": event_id},
        )
    assert marker == 1


def test_non_intake_event_marker_is_null_and_caller_marker_is_rejected(
    database_engine: Engine,
    rw41_graph: RW41Graph,
) -> None:
    with database_engine.begin() as connection:
        event_id = _insert_event(
            connection, rw41_graph, event_type="task_completed"
        )
    with database_engine.connect() as connection:
        assert connection.scalar(
            text("SELECT intake_witness_version FROM public.events WHERE id = :id"),
            {"id": event_id},
        ) is None
    _assert_db_error(
        database_engine,
        lambda connection: _insert_event(
            connection,
            rw41_graph,
            event_type="task_completed",
            marker=99,
            include_marker=True,
        ),
        "23514",
    )


@pytest.mark.parametrize(
    ("invalid_case", "expected_sqlstate"),
    [
        ("non_object_payload", "23514"),
        ("missing_payload_key", "23514"),
        ("extra_payload_key", "23514"),
        ("non_string_value", "23514"),
        ("invalid_uuid", "23514"),
        ("uppercase_uuid", "23514"),
        ("missing_task", "23503"),
        ("missing_team", "23503"),
        ("wrong_task_type", "23514"),
        ("not_running_task", "23514"),
        ("inactive_team", "23514"),
        ("blank_team_domain", "23514"),
        ("missing_signal", "23503"),
        ("signal_domain_mismatch", "23514"),
        ("payload_mismatch_origin", "23514"),
        ("payload_mismatch_source", "23514"),
        ("payload_mismatch_hash", "23514"),
        ("payload_mismatch_snapshot", "23514"),
    ],
)
def test_intake_attestation_rejects_invalid_provenance(
    database_engine: Engine,
    rw41_graph: RW41Graph,
    invalid_case: str,
    expected_sqlstate: str,
) -> None:
    payload: dict | list = _payload(rw41_graph.signal)
    task_id = rw41_graph.task_id
    if invalid_case == "non_object_payload":
        payload = ["not", "an", "object"]
    elif invalid_case == "missing_payload_key":
        payload.pop("snapshot_ref")
    elif invalid_case == "extra_payload_key":
        payload["unexpected"] = "extra"
    elif invalid_case == "non_string_value":
        payload["source_type"] = 42
    elif invalid_case == "invalid_uuid":
        payload["signal_id"] = "not-a-uuid"
    elif invalid_case == "uppercase_uuid":
        payload["signal_id"] = str(rw41_graph.signal.id).upper()
    elif invalid_case == "missing_task":
        task_id = uuid4()
    elif invalid_case == "missing_team":
        with database_engine.begin() as connection:
            connection.execute(
                text("ALTER TABLE public.tasks DISABLE TRIGGER ALL")
            )
            connection.execute(
                text("UPDATE public.tasks SET team_id = :team_id WHERE id = :id"),
                {"team_id": uuid4(), "id": rw41_graph.task_id},
            )
            connection.execute(
                text("ALTER TABLE public.tasks ENABLE TRIGGER ALL")
            )
    elif invalid_case == "wrong_task_type":
        with database_engine.begin() as connection:
            connection.execute(
                text(
                    "UPDATE public.tasks SET task_type = 'other_ingest' WHERE id = :id"
                ),
                {"id": rw41_graph.task_id},
            )
    elif invalid_case == "not_running_task":
        with database_engine.begin() as connection:
            connection.execute(
                text("UPDATE public.tasks SET status = 'pending' WHERE id = :id"),
                {"id": rw41_graph.task_id},
            )
    elif invalid_case == "inactive_team":
        with database_engine.begin() as connection:
            connection.execute(
                text("UPDATE public.teams SET status = 'inactive' WHERE id = :id"),
                {"id": rw41_graph.team_id},
            )
    elif invalid_case == "blank_team_domain":
        with database_engine.begin() as connection:
            connection.execute(
                text("UPDATE public.teams SET domain = '   ' WHERE id = :id"),
                {"id": rw41_graph.team_id},
            )
    elif invalid_case == "missing_signal":
        payload["signal_id"] = str(uuid4())
    elif invalid_case == "signal_domain_mismatch":
        with database_engine.begin() as connection:
            connection.execute(
                text("UPDATE public.signals SET domain = 'mismatch.example' "
                     "WHERE id = :id"),
                {"id": rw41_graph.signal.id},
            )
    elif invalid_case == "payload_mismatch_origin":
        payload["origin_url"] = "https://example.test/not-the-signal"
    elif invalid_case == "payload_mismatch_source":
        payload["source_type"] = "not-the-signal-source"
    elif invalid_case == "payload_mismatch_hash":
        payload["content_hash"] = "sha256:" + "f" * 64
    elif invalid_case == "payload_mismatch_snapshot":
        payload["snapshot_ref"] = "snap://sha256/" + "f" * 64
    _assert_db_error(
        database_engine,
        lambda connection: _insert_event(
            connection,
            rw41_graph,
            payload=payload,
            task_id=task_id,
        ),
        expected_sqlstate,
    )


def test_same_team_intake_inserts_holding_for_share_commit_concurrently(
    database_engine: Engine,
    session_factory: sessionmaker[Session],
    rw41_graph: RW41Graph,
) -> None:
    with session_factory.begin() as session:
        specs = []
        for index in range(2):
            task_id = uuid4()
            session.add(
                Task(
                    id=task_id,
                    team_id=rw41_graph.team_id,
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
            signal = _new_signal(
                session, rw41_graph.signal.domain, f"concurrent-{index}"
            )
            specs.append((task_id, signal))
    barrier = Barrier(2)
    results: Queue[tuple[str | None, str | None]] = Queue()

    def insert_event(task_id: UUID, signal: Signal) -> None:
        with database_engine.connect() as connection:
            transaction = connection.begin()
            try:
                connection.execute(
                    text("SET TRANSACTION ISOLATION LEVEL READ COMMITTED")
                )
                _insert_event(
                    connection,
                    rw41_graph,
                    task_id=task_id,
                    payload=_payload(signal),
                )
                barrier.wait(timeout=5)
                transaction.commit()
                results.put((None, None))
            except BaseException as error:
                transaction.rollback()
                if isinstance(error, DBAPIError):
                    results.put((_sqlstate(error), _constraint_name(error)))
                else:
                    results.put((repr(error), None))

    workers = [
        Thread(target=insert_event, args=spec)
        for spec in specs
    ]
    for worker in workers:
        worker.start()
    for worker in workers:
        worker.join(timeout=10)
        assert not worker.is_alive(), "concurrent intake insert did not finish"
    outcomes = [results.get(timeout=1) for _ in workers]
    assert outcomes == [(None, None), (None, None)]
    with database_engine.connect() as connection:
        markers = connection.scalars(
            text(
                "SELECT intake_witness_version FROM public.events "
                "WHERE task_id = ANY(:task_ids) AND type = 'signal_ingested' "
                "ORDER BY task_id"
            ),
            {"task_ids": [spec[0] for spec in specs]},
        ).all()
    assert markers == [1, 1]


@pytest.mark.parametrize(
    ("table", "column", "new_value"),
    [
        ("teams", "domain", "changed-team.example"),
        ("signals", "source_type", "changed-source"),
    ],
)
def test_intake_for_share_blocks_identity_update_until_event_commit(
    database_engine: Engine,
    rw41_graph: RW41Graph,
    table: str,
    column: str,
    new_value: str,
) -> None:
    owner = database_engine.connect()
    owner_tx = owner.begin()
    pid_result: Queue[int] = Queue()
    result: Queue[tuple[str | None, str | None]] = Queue()
    if table == "teams":
        statement = (
            "UPDATE public.teams SET domain = :new_value WHERE id = :row_id"
        )
        row_id = rw41_graph.team_id
    else:
        statement = (
            "UPDATE public.signals SET source_type = :new_value WHERE id = :row_id"
        )
        row_id = rw41_graph.signal.id
    try:
        owner.execute(text("SET TRANSACTION ISOLATION LEVEL READ COMMITTED"))
        _insert_event(owner, rw41_graph)
        worker = Thread(
            target=_thread_update_worker,
            args=(
                database_engine,
                pid_result,
                result,
                statement,
                {"new_value": new_value, "row_id": row_id},
            ),
        )
        worker.start()
        pid = pid_result.get(timeout=5)
        _wait_until_blocked(database_engine, pid)
        owner_tx.commit()
        worker.join(timeout=10)
        assert not worker.is_alive(), (
            "identity updater did not finish after intake commit"
        )
        assert result.get(timeout=1) == ("55000", None)
    finally:
        if owner_tx.is_active:
            owner_tx.rollback()
        owner.close()
    with database_engine.connect() as connection:
        actual = connection.scalar(
            text(f"SELECT {column} FROM public.{table} WHERE id = :id"),
            {"id": row_id},
        )
    assert actual != new_value


@pytest.mark.parametrize("operation", ["update", "delete"])
@pytest.mark.parametrize("event_type", ["signal_ingested", "fetch_no_change"])
def test_marked_intake_event_is_immutable(
    database_engine: Engine,
    rw41_graph: RW41Graph,
    operation: str,
    event_type: str,
) -> None:
    with database_engine.begin() as connection:
        event_id = _insert_event(connection, rw41_graph, event_type=event_type)
    statement = (
        "UPDATE public.events SET payload = '{}'::jsonb WHERE id = :id"
        if operation == "update"
        else "DELETE FROM public.events WHERE id = :id"
    )
    _assert_sqlstate(database_engine, statement, {"id": event_id}, "55000")


@pytest.mark.parametrize("operation", ["update", "delete"])
@pytest.mark.parametrize("event_type", ["signal_ingested", "fetch_no_change"])
def test_legacy_unmarked_intake_event_is_still_immutable(
    database_engine: Engine,
    rw41_graph: RW41Graph,
    operation: str,
    event_type: str,
) -> None:
    event_id = uuid4()
    with database_engine.begin() as connection:
        connection.execute(
            text(
                "ALTER TABLE public.events "
                "DISABLE TRIGGER trg_events_rw4_intake_attestation"
            )
        )
        connection.execute(
            text(
                """
                INSERT INTO public.events (id, task_id, type, payload, created_at)
                VALUES (:id, :task_id, :event_type, '{}'::jsonb, :created_at)
                """
            ),
            {
                "id": event_id,
                "task_id": rw41_graph.task_id,
                "event_type": event_type,
                "created_at": datetime.now(timezone.utc),
            },
        )
        connection.execute(
            text(
                "ALTER TABLE public.events "
                "ENABLE TRIGGER trg_events_rw4_intake_attestation"
            )
        )
    with database_engine.connect() as connection:
        assert connection.scalar(
            text("SELECT intake_witness_version FROM public.events WHERE id = :id"),
            {"id": event_id},
        ) is None
    statement = (
        "UPDATE public.events SET payload = '{}'::jsonb WHERE id = :id"
        if operation == "update"
        else "DELETE FROM public.events WHERE id = :id"
    )
    _assert_sqlstate(database_engine, statement, {"id": event_id}, "55000")


@pytest.mark.parametrize(
    "mutation", ["type_into_intake", "type_out_of_intake", "marker"]
)
def test_event_intake_type_transitions_and_marker_mutation_are_rejected(
    database_engine: Engine,
    rw41_graph: RW41Graph,
    mutation: str,
) -> None:
    with database_engine.begin() as connection:
        if mutation == "type_out_of_intake":
            event_id = _insert_event(connection, rw41_graph)
            statement = (
                "UPDATE public.events SET type = 'task_completed' WHERE id = :id"
            )
        else:
            event_id = _insert_event(
                connection, rw41_graph, event_type="task_completed"
            )
            if mutation == "type_into_intake":
                statement = (
                    "UPDATE public.events SET type = 'signal_ingested' WHERE id = :id"
                )
            else:
                statement = (
                    "UPDATE public.events SET intake_witness_version = 1 WHERE id = :id"
                )
    _assert_sqlstate(database_engine, statement, {"id": event_id}, "55000")


def _signal_update_statement(field: str, value) -> tuple[str, dict]:
    if field == "id":
        return (
            "UPDATE public.signals SET id = :value WHERE id = :id",
            {"id": None, "value": value},
        )
    return (
        f"UPDATE public.signals SET {field} = :value WHERE id = :id",
        {"id": None, "value": value},
    )


@pytest.mark.parametrize("reference", ["marked_intake", "disposition"])
@pytest.mark.parametrize(
    ("field", "new_value"),
    [
        ("id", uuid4()),
        ("domain", "changed.example"),
        ("source_type", "changed-source"),
        ("origin_url", "https://example.test/changed-origin"),
        ("fetched_at", datetime(2026, 1, 1, tzinfo=timezone.utc)),
        ("content_hash", "sha256:" + "c" * 64),
        ("snapshot_ref", "snap://sha256/" + "c" * 64),
    ],
)
def test_signal_identity_fields_are_immutable_after_marked_intake(
    database_engine: Engine,
    rw41_graph: RW41Graph,
    field: str,
    new_value,
    reference: str,
) -> None:
    with database_engine.begin() as connection:
        if reference == "marked_intake":
            _insert_event(connection, rw41_graph)
        else:
            _insert_disposition(connection, rw41_graph)
    statement, parameters = _signal_update_statement(field, new_value)
    parameters["id"] = rw41_graph.signal.id
    _assert_sqlstate(database_engine, statement, parameters, "55000")


def test_signal_identity_delete_is_blocked_by_marked_intake_and_disposition(
    database_engine: Engine,
    session_factory: sessionmaker[Session],
    rw41_graph: RW41Graph,
) -> None:
    with database_engine.begin() as connection:
        _insert_event(connection, rw41_graph)
        connection.execute(
            text("UPDATE public.signals SET domain = domain WHERE id = :id"),
            {"id": rw41_graph.signal.id},
        )
    _assert_sqlstate(
        database_engine,
        "DELETE FROM public.signals WHERE id = :id",
        {"id": rw41_graph.signal.id},
        "55000",
    )
    with database_engine.begin() as connection:
        _insert_disposition(connection, rw41_graph)
    _assert_sqlstate(
        database_engine,
        "UPDATE public.signals SET source_type = 'different' WHERE id = :id",
        {"id": rw41_graph.signal.id},
        "55000",
    )
    _assert_sqlstate(
        database_engine,
        "DELETE FROM public.signals WHERE id = :id",
        {"id": rw41_graph.signal.id},
        "55000",
    )
    with session_factory.begin() as session:
        duplicate_source = _new_signal(
            session, rw41_graph.signal.domain, "duplicate-source"
        )
        duplicate_task_id = _add_triage_task(
            session,
            team_id=rw41_graph.team_id,
            signal_id=duplicate_source.id,
        )
    with database_engine.begin() as connection:
        _insert_disposition(
            connection,
            rw41_graph,
            disposition="duplicate",
            signal_id=duplicate_source.id,
            decided_by_task_id=duplicate_task_id,
            duplicate_of_signal_id=rw41_graph.signal.id,
            reason_code=None,
        )
    _assert_sqlstate(
        database_engine,
        "UPDATE public.signals SET snapshot_ref = :value WHERE id = :id",
        {
            "id": rw41_graph.signal.id,
            "value": "snap://sha256/" + "d" * 64,
        },
        "55000",
    )


def test_signal_foreign_keys_restrict_delete_and_key_update(
    database_engine: Engine,
    session_factory: sessionmaker[Session],
    rw41_graph: RW41Graph,
) -> None:
    with session_factory.begin() as session:
        duplicate_source = _new_signal(
            session, rw41_graph.signal.domain, "fk-duplicate-source"
        )
        duplicate_task_id = _add_triage_task(
            session,
            team_id=rw41_graph.team_id,
            signal_id=duplicate_source.id,
        )
    with database_engine.begin() as connection:
        _insert_disposition(
            connection,
            rw41_graph,
            disposition="duplicate",
            signal_id=duplicate_source.id,
            decided_by_task_id=duplicate_task_id,
            duplicate_of_signal_id=rw41_graph.signal.id,
            reason_code=None,
        )

    def disable_guard_and_delete(connection) -> None:
        connection.execute(
            text(
                "ALTER TABLE public.signals "
                "DISABLE TRIGGER trg_signals_rw4_identity_immutable"
            )
        )
        connection.execute(
            text("DELETE FROM public.tasks WHERE id = :triage_task_id"),
            {"triage_task_id": rw41_graph.triage_task_id},
        )
        connection.execute(
            text("DELETE FROM public.signals WHERE id = :id"),
            {"id": rw41_graph.signal.id},
        )

    _assert_db_error(
        database_engine,
        disable_guard_and_delete,
        "23503",
        "fk_signal_dispositions_duplicate_signal",
    )

    def disable_guard_and_update_key(connection) -> None:
        connection.execute(
            text(
                "ALTER TABLE public.signals "
                "DISABLE TRIGGER trg_signals_rw4_identity_immutable"
            )
        )
        connection.execute(
            text("DELETE FROM public.tasks WHERE id = :triage_task_id"),
            {"triage_task_id": rw41_graph.triage_task_id},
        )
        connection.execute(
            text("UPDATE public.signals SET id = :new_id WHERE id = :id"),
            {"id": rw41_graph.signal.id, "new_id": uuid4()},
        )

    _assert_db_error(
        database_engine,
        disable_guard_and_update_key,
        "23503",
        "fk_signal_dispositions_duplicate_signal",
    )


def test_unreferenced_signal_noop_update_and_delete_remain_allowed(
    database_engine: Engine,
    session_factory: sessionmaker[Session],
    rw41_graph: RW41Graph,
) -> None:
    with database_engine.begin() as connection:
        connection.execute(
            text("UPDATE public.signals SET domain = domain WHERE id = :id"),
            {"id": rw41_graph.signal.id},
        )
    with session_factory.begin() as session:
        signal = _new_signal(session, rw41_graph.signal.domain, "unreferenced")
    with database_engine.begin() as connection:
        connection.execute(
            text("UPDATE public.signals SET source_type = 'updated' WHERE id = :id"),
            {"id": signal.id},
        )
        connection.execute(
            text("DELETE FROM public.signals WHERE id = :id"),
            {"id": signal.id},
        )
    with database_engine.connect() as connection:
        assert connection.scalar(
            text("SELECT EXISTS (SELECT 1 FROM signals WHERE id = :id)"),
            {"id": signal.id},
        ) is False


@pytest.mark.parametrize("field", ["team_id", "task_type"])
def test_task_identity_fields_are_immutable_while_marked_intake_exists(
    database_engine: Engine,
    session_factory: sessionmaker[Session],
    rw41_graph: RW41Graph,
    field: str,
) -> None:
    with database_engine.begin() as connection:
        _insert_event(connection, rw41_graph)
    if field == "team_id":
        with session_factory.begin() as session:
            other_team, _ = _create_other_team(session)
        statement = "UPDATE public.tasks SET team_id = :value WHERE id = :id"
        value = other_team.id
    else:
        statement = "UPDATE public.tasks SET task_type = :value WHERE id = :id"
        value = "other_ingest"
    _assert_sqlstate(
        database_engine,
        statement,
        {"id": rw41_graph.task_id, "value": value},
        "55000",
    )


@pytest.mark.parametrize("reference", ["marked_intake", "disposition"])
def test_team_domain_is_immutable_after_provenance_or_disposition(
    database_engine: Engine,
    rw41_graph: RW41Graph,
    reference: str,
) -> None:
    with database_engine.begin() as connection:
        if reference == "marked_intake":
            _insert_event(connection, rw41_graph)
        else:
            _insert_disposition(connection, rw41_graph)
        connection.execute(
            text("UPDATE public.teams SET domain = domain WHERE id = :id"),
            {"id": rw41_graph.team_id},
        )
    _assert_sqlstate(
        database_engine,
        "UPDATE public.teams SET domain = 'changed.example' WHERE id = :id",
        {"id": rw41_graph.team_id},
        "55000",
    )


def test_thread_domain_can_change_before_matched_reference(
    database_engine: Engine,
    rw41_graph: RW41Graph,
) -> None:
    with database_engine.begin() as connection:
        connection.execute(
            text(
                "UPDATE public.threads SET domain = 'pre-match.example' WHERE id = :id"
            ),
            {"id": rw41_graph.thread_id},
        )
    with database_engine.connect() as connection:
        assert connection.scalar(
            text("SELECT domain FROM public.threads WHERE id = :id"),
            {"id": rw41_graph.thread_id},
        ) == "pre-match.example"


@pytest.mark.parametrize("disposition", ["duplicate", "deferred"])
def test_nonmatched_disposition_does_not_freeze_thread_domain(
    database_engine: Engine,
    session_factory: sessionmaker[Session],
    rw41_graph: RW41Graph,
    disposition: str,
) -> None:
    with database_engine.begin() as connection:
        if disposition == "duplicate":
            with session_factory.begin() as session:
                duplicate_id = _new_signal(
                    session, rw41_graph.signal.domain, "nonmatched-duplicate"
                ).id
            _insert_disposition(
                connection,
                rw41_graph,
                disposition="duplicate",
                duplicate_of_signal_id=duplicate_id,
                reason_code=None,
            )
        else:
            _insert_disposition(connection, rw41_graph)
        connection.execute(
            text(
                "UPDATE public.threads SET domain = 'nonmatched.example' WHERE id = :id"
            ),
            {"id": rw41_graph.thread_id},
        )
    with database_engine.connect() as connection:
        assert connection.scalar(
            text("SELECT domain FROM public.threads WHERE id = :id"),
            {"id": rw41_graph.thread_id},
        ) == "nonmatched.example"


def test_matched_thread_allows_noop_domain_status_and_title_updates(
    database_engine: Engine,
    rw41_graph: RW41Graph,
) -> None:
    with database_engine.begin() as connection:
        _insert_disposition(
            connection,
            rw41_graph,
            disposition="matched",
            thread_id=rw41_graph.thread_id,
            reason_code=None,
        )
        connection.execute(
            text("UPDATE public.threads SET domain = domain WHERE id = :id"),
            {"id": rw41_graph.thread_id},
        )
        connection.execute(
            text("UPDATE public.threads SET status = 'dormant' WHERE id = :id"),
            {"id": rw41_graph.thread_id},
        )
        connection.execute(
            text("UPDATE public.threads SET title = 'updated title' WHERE id = :id"),
            {"id": rw41_graph.thread_id},
        )
    with database_engine.connect() as connection:
        row = connection.execute(
            text("SELECT domain, status, title FROM public.threads WHERE id = :id"),
            {"id": rw41_graph.thread_id},
        ).one()
    assert row.status == "dormant"
    assert row.title == "updated title"


def test_matched_thread_domain_update_fails_with_stable_constraint_diagnostic(
    database_engine: Engine,
    rw41_graph: RW41Graph,
) -> None:
    with database_engine.begin() as connection:
        _insert_disposition(
            connection,
            rw41_graph,
            disposition="matched",
            thread_id=rw41_graph.thread_id,
            reason_code=None,
        )
    _assert_sqlstate(
        database_engine,
        "UPDATE public.threads SET domain = 'changed.example' WHERE id = :id",
        {"id": rw41_graph.thread_id},
        "23514",
        "ck_threads_domain_immutable_after_match",
    )


def test_f3_match_first_race_blocks_then_rejects_waiting_domain_update(
    database_engine: Engine,
    rw41_graph: RW41Graph,
) -> None:
    finalizer = database_engine.connect()
    finalizer_tx = finalizer.begin()
    pid_result: Queue[int] = Queue()
    result: Queue[tuple[str | None, str | None]] = Queue()
    worker = Thread(
        target=_thread_update_worker,
        args=(
            database_engine,
            pid_result,
            result,
            "UPDATE public.threads SET domain = 'race-update.example' WHERE id = :id",
            {"id": rw41_graph.thread_id},
        ),
    )
    try:
        finalizer.execute(
            text("SET TRANSACTION ISOLATION LEVEL READ COMMITTED")
        )
        finalizer.execute(
            text(
                "SELECT id FROM public.threads WHERE id = :id FOR NO KEY UPDATE"
            ),
            {"id": rw41_graph.thread_id},
        )
        _insert_disposition(
            finalizer,
            rw41_graph,
            disposition="matched",
            thread_id=rw41_graph.thread_id,
            reason_code=None,
        )
        worker.start()
        pid = pid_result.get(timeout=5)
        _wait_until_blocked(database_engine, pid)
        finalizer_tx.commit()
        worker.join(timeout=10)
        assert not worker.is_alive(), "waiting Thread-domain updater did not finish"
        assert result.get(timeout=1) == (
            "23514",
            "ck_threads_domain_immutable_after_match",
        )
    finally:
        if finalizer_tx.is_active:
            finalizer_tx.rollback()
        finalizer.close()
        if worker.ident is not None:
            worker.join(timeout=10)
    with database_engine.connect() as connection:
        assert connection.scalar(
            text("SELECT domain FROM public.threads WHERE id = :id"),
            {"id": rw41_graph.thread_id},
        ) == rw41_graph.signal.domain


def test_f4_locked_thread_refresh_observes_domain_committed_before_lock(
    session_factory: sessionmaker[Session],
    rw41_graph: RW41Graph,
) -> None:
    with session_factory() as finalizer:
        with finalizer.begin():
            preloaded = finalizer.get(WatchThread, rw41_graph.thread_id)
            assert preloaded is not None
            assert preloaded.domain == rw41_graph.signal.domain
            changed_domain = "committed-before-thread-lock.example"
            with session_factory.begin() as domain_writer:
                domain_writer.execute(
                    text("UPDATE public.threads SET domain = :domain WHERE id = :id"),
                    {"domain": changed_domain, "id": rw41_graph.thread_id},
                )
            coordinator = CanonicalLockCoordinator(finalizer)
            coordinator.lock_task(rw41_graph.task_id)
            coordinator.lock_team(rw41_graph.team_id)
            (locked_thread,) = coordinator.lock_threads([rw41_graph.thread_id])
            assert locked_thread is preloaded
            assert preloaded.domain == changed_domain
            assert locked_thread.domain == changed_domain


@pytest.mark.parametrize(
    ("statement", "expected_sqlstate"),
    [
        pytest.param("TRUNCATE TABLE public.events", "0A000", id="events-fk-restrict"),
        pytest.param(
            "TRUNCATE TABLE public.signals",
            "0A000",
            id="signals-fk-restrict",
        ),
        pytest.param("TRUNCATE TABLE public.tasks", "0A000", id="tasks-fk-restrict"),
        pytest.param("TRUNCATE TABLE public.teams", "0A000", id="teams-fk-restrict"),
        pytest.param(
            "TRUNCATE TABLE public.signal_dispositions",
            "55000",
            id="signal-dispositions-trigger",
        ),
        pytest.param(
            "TRUNCATE TABLE public.events CASCADE",
            "55000",
            id="events-cascade-trigger",
        ),
        pytest.param(
            "TRUNCATE TABLE public.signals CASCADE",
            "55000",
            id="signals-cascade-trigger",
        ),
        pytest.param(
            "TRUNCATE TABLE public.tasks CASCADE",
            "55000",
            id="tasks-cascade-trigger",
        ),
        pytest.param(
            "TRUNCATE TABLE public.teams CASCADE",
            "55000",
            id="teams-cascade-trigger",
        ),
        pytest.param(
            "TRUNCATE TABLE public.threads CASCADE",
            "55000",
            id="threads-cascade-trigger",
        ),
    ],
)
def test_protected_truncate_and_thread_cascade_are_rejected(
    database_engine: Engine,
    rw41_graph: RW41Graph,
    statement: str,
    expected_sqlstate: str,
) -> None:
    with database_engine.begin() as connection:
        _insert_event(connection, rw41_graph)
        _insert_disposition(connection, rw41_graph)

    protected_tables = (
        "events",
        "signals",
        "signal_dispositions",
        "tasks",
        "teams",
        "threads",
    )
    with database_engine.connect() as connection:
        before_counts = {
            table: connection.scalar(
                text(f"SELECT count(*) FROM public.{table}")
            )
            for table in protected_tables
        }
    assert all(count is not None and count > 0 for count in before_counts.values())

    _assert_sqlstate(database_engine, statement, None, expected_sqlstate)

    with database_engine.connect() as connection:
        after_counts = {
            table: connection.scalar(
                text(f"SELECT count(*) FROM public.{table}")
            )
            for table in protected_tables
        }
    assert after_counts == before_counts


def test_protected_tables_have_expected_topology_and_effective_privileges(
    database_engine: Engine,
) -> None:
    protected = [
        "events",
        "signals",
        "signal_dispositions",
        "tasks",
        "teams",
        "threads",
        "knowledge_chunks",
    ]
    with database_engine.connect() as connection:
        partitioned = connection.scalars(
            text(
                """
                SELECT relation.relname
                FROM pg_catalog.pg_class AS relation
                JOIN pg_catalog.pg_namespace AS namespace
                  ON namespace.oid = relation.relnamespace
                JOIN pg_catalog.pg_partitioned_table AS partitioned
                  ON partitioned.partrelid = relation.oid
                WHERE namespace.nspname = 'public'
                  AND relation.relname = ANY(:tables)
                """
            ),
            {"tables": protected},
        ).all()
        inherited = connection.execute(
            text(
                """
                SELECT DISTINCT parent.relname AS parent, child.relname AS child
                FROM pg_catalog.pg_inherits AS inheritance
                JOIN pg_catalog.pg_class AS parent
                  ON parent.oid = inheritance.inhparent
                JOIN pg_catalog.pg_class AS child
                  ON child.oid = inheritance.inhrelid
                JOIN pg_catalog.pg_namespace AS namespace
                  ON namespace.oid = parent.relnamespace
                WHERE namespace.nspname = 'public'
                  AND (parent.relname = ANY(:tables)
                       OR child.relname = ANY(:tables))
                """
            ),
            {"tables": protected},
        ).all()
        assert partitioned == []
        assert inherited == []

        public_truncate = connection.scalars(
            text(
                """
                SELECT relation.relname
                FROM pg_catalog.pg_class AS relation
                JOIN pg_catalog.pg_namespace AS namespace
                  ON namespace.oid = relation.relnamespace
                CROSS JOIN LATERAL pg_catalog.aclexplode(
                    COALESCE(
                        relation.relacl,
                        pg_catalog.acldefault('r', relation.relowner)
                    )
                ) AS privilege
                WHERE namespace.nspname = 'public'
                  AND relation.relkind IN ('r', 'p', 'f')
                  AND privilege.grantee = 0
                  AND privilege.privilege_type = 'TRUNCATE'
                ORDER BY relation.relname
                """
            )
        ).all()
        assert public_truncate == []

        for role in ("watch_runtime", "watch_test_app"):
            truncatable = connection.scalars(
                text(
                    """
                    SELECT relation.relname
                    FROM pg_catalog.pg_class AS relation
                    JOIN pg_catalog.pg_namespace AS namespace
                      ON namespace.oid = relation.relnamespace
                    WHERE namespace.nspname = 'public'
                      AND relation.relkind IN ('r', 'p', 'f')
                      AND pg_catalog.has_table_privilege(
                          :role, relation.oid, 'TRUNCATE'
                      )
                    ORDER BY relation.relname
                    """
                ),
                {"role": role},
            ).all()
            assert truncatable == [], (role, truncatable)
            assert connection.scalar(
                text(
                    "SELECT pg_catalog.has_table_privilege("
                    ":role, 'public.signal_dispositions', 'SELECT')"
                ),
                {"role": role},
            )
            for privilege in ("INSERT", "UPDATE", "DELETE", "TRUNCATE"):
                assert not connection.scalar(
                    text(
                        "SELECT pg_catalog.has_table_privilege("
                        ":role, 'public.signal_dispositions', :privilege)"
                    ),
                    {"role": role, "privilege": privilege},
                ), (role, privilege)
            if role == "watch_runtime":
                assert not connection.scalar(
                    text(
                        "SELECT pg_catalog.has_any_column_privilege("
                        ":role, 'public.signal_dispositions', 'INSERT')"
                    ),
                    {"role": role},
                )
            else:
                app_insert_columns = set(
                    connection.scalars(
                        text(
                            """
                            SELECT columns.column_name
                            FROM information_schema.columns AS columns
                            WHERE columns.table_schema = 'public'
                              AND columns.table_name = 'signal_dispositions'
                              AND pg_catalog.has_column_privilege(
                                  :role,
                                  'public.signal_dispositions',
                                  columns.column_name,
                                  'INSERT'
                              )
                            ORDER BY columns.ordinal_position
                            """
                        ),
                        {"role": role},
                    ).all()
                )
                assert app_insert_columns == {
                    "id",
                    "team_id",
                    "signal_id",
                    "disposition",
                    "thread_id",
                    "duplicate_of_signal_id",
                    "reason_code",
                    "decided_by_task_id",
                    "identity_version",
                }
                assert not connection.scalar(
                    text(
                        "SELECT pg_catalog.has_column_privilege("
                        ":role, 'public.signal_dispositions', "
                        "'created_at', 'INSERT')"
                    ),
                    {"role": role},
                )
            assert not connection.scalar(
                text(
                    "SELECT pg_catalog.has_any_column_privilege("
                    ":role, 'public.signal_dispositions', 'UPDATE')"
                ),
                {"role": role},
            )

        trigger_functions = connection.execute(
            text(
                """
                SELECT DISTINCT function.oid, function.proname,
                       pg_catalog.has_function_privilege(
                           'watch_runtime', function.oid, 'EXECUTE'
                       ) AS runtime_execute,
                       pg_catalog.has_function_privilege(
                           'watch_test_app', function.oid, 'EXECUTE'
                       ) AS app_execute
                FROM pg_catalog.pg_trigger AS trigger_row
                JOIN pg_catalog.pg_class AS relation
                  ON relation.oid = trigger_row.tgrelid
                JOIN pg_catalog.pg_namespace AS namespace
                  ON namespace.oid = relation.relnamespace
                JOIN pg_catalog.pg_proc AS function
                  ON function.oid = trigger_row.tgfoid
                WHERE namespace.nspname = 'public'
                  AND NOT trigger_row.tgisinternal
                  AND function.proname = ANY(:function_names)
                """
            ),
            {
                "function_names": [
                    "attest_rw4_intake_event_insert",
                    "protect_rw4_intake_event",
                    "protect_rw4_signal_identity",
                    "protect_rw4_task_intake_identity",
                    "protect_rw4_team_domain",
                    "protect_rw4_matched_thread_domain",
                    "stamp_rw4_signal_disposition_created_at",
                    "protect_rw4_signal_disposition",
                    "reject_rw4_protected_truncate",
                ]
            },
        ).all()
        assert trigger_functions
        assert all(not row.runtime_execute and not row.app_execute
                   for row in trigger_functions)
        public_execute = connection.scalar(
            text(
                """
                SELECT count(*)
                FROM pg_catalog.pg_proc AS function
                JOIN pg_catalog.pg_namespace AS namespace
                  ON namespace.oid = function.pronamespace
                CROSS JOIN LATERAL pg_catalog.aclexplode(
                    COALESCE(
                        function.proacl,
                        pg_catalog.acldefault('f', function.proowner)
                    )
                ) AS privilege
                WHERE namespace.nspname = 'public'
                  AND function.proname = ANY(:names)
                  AND privilege.grantee = 0
                  AND privilege.privilege_type = 'EXECUTE'
                """
            ),
            {
                "names": [
                    "attest_rw4_intake_event_insert",
                    "protect_rw4_intake_event",
                    "protect_rw4_signal_identity",
                    "protect_rw4_task_intake_identity",
                    "protect_rw4_team_domain",
                    "protect_rw4_matched_thread_domain",
                    "stamp_rw4_signal_disposition_created_at",
                    "protect_rw4_signal_disposition",
                    "reject_rw4_protected_truncate",
                ]
            },
        )
        assert public_execute == 0


def _assert_select_only_disposition_role(
    role_engine: Engine,
    graph: RW41Graph,
) -> None:
    with role_engine.connect() as connection:
        assert connection.scalar(
            text("SELECT count(*) FROM public.signal_dispositions")
        ) == 0
    invalid = [
        (
            """
            INSERT INTO public.signal_dispositions (
                id, team_id, signal_id, disposition, thread_id,
                duplicate_of_signal_id, reason_code, decided_by_task_id,
                identity_version, created_at
            ) VALUES (
                :id, :team_id, :signal_id, 'deferred', NULL, NULL,
                'no_eligible_thread', :task_id, :identity, :created_at
            )
            """,
            {
                "id": uuid4(),
                "team_id": graph.team_id,
                "signal_id": graph.signal.id,
                "task_id": graph.task_id,
                "identity": IDENTITY_VERSION,
                "created_at": OLD_TIMESTAMP,
            },
        ),
        (
            "UPDATE public.signal_dispositions SET reason_code = reason_code",
            {},
        ),
        ("DELETE FROM public.signal_dispositions", {}),
        ("TRUNCATE TABLE public.signal_dispositions", {}),
    ]
    for statement, parameters in invalid:
        _assert_sqlstate(role_engine, statement, parameters, "42501")


def test_runtime_and_test_app_cannot_write_signal_dispositions_or_bypass_guards(
    database_engine: Engine,
    application_database_engine: Engine,
    rw41_graph: RW41Graph,
) -> None:
    runtime_password = os.environ.get("WATCH_RUNTIME_PASSWORD")
    if not runtime_password:
        pytest.skip("WATCH_RUNTIME_PASSWORD is required for runtime login proof")
    runtime_engine = create_engine(
        database_engine.url.set(
            username="watch_runtime",
            password=runtime_password,
        )
    )
    try:
        _assert_select_only_disposition_role(runtime_engine, rw41_graph)
        _assert_select_only_disposition_role(application_database_engine, rw41_graph)
        for role_engine in (runtime_engine, application_database_engine):
            _assert_sqlstate(
                role_engine, "SET ROLE watch_owner", None, "42501"
            )
            _assert_sqlstate(
                role_engine,
                "SET session_replication_role = replica",
                None,
                "42501",
            )
    finally:
        runtime_engine.dispose()


def test_watch_test_app_event_orm_insert_fires_attestation_and_nonintake_trigger(
    database_engine: Engine,
    application_session_factory: sessionmaker[Session],
    rw41_graph: RW41Graph,
) -> None:
    with database_engine.begin() as connection:
        connection.execute(
            text("GRANT SELECT ON ALL TABLES IN SCHEMA public TO watch_test_app")
        )
        connection.execute(
            text(
                "GRANT INSERT (id, task_id, type, payload, created_at) "
                "ON TABLE public.events TO watch_test_app"
            )
        )
    intake_event = Event(
        id=uuid4(),
        task_id=rw41_graph.task_id,
        type="signal_ingested",
        payload=_payload(rw41_graph.signal),
        created_at=datetime.now(timezone.utc),
    )
    completion_event = Event(
        id=uuid4(),
        task_id=rw41_graph.task_id,
        type="task_completed",
        payload={"status": "done"},
        created_at=datetime.now(timezone.utc),
    )
    with application_session_factory.begin() as session:
        session.add(intake_event)
        session.flush()
        assert intake_event.intake_witness_version == 1
        session.add(completion_event)
        session.flush()
        assert completion_event.intake_witness_version is None
    with database_engine.connect() as connection:
        markers = connection.execute(
            text(
                "SELECT id, intake_witness_version FROM public.events "
                "WHERE id = ANY(:ids) ORDER BY id"
            ),
            {"ids": [intake_event.id, completion_event.id]},
        ).all()
    assert {row.id: row.intake_witness_version for row in markers} == {
        intake_event.id: 1,
        completion_event.id: None,
    }
