"""PostgreSQL proofs for RW4-3 canonical Team/hash arbitration and receipt guards."""

from __future__ import annotations

import hashlib
import os
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
from threading import Barrier, current_thread
from threading import Event as ThreadEvent
from typing import Any
from uuid import UUID, uuid4

import pytest
from conftest import IngestionPrerequisites, make_proposal
from sqlalchemy import Engine, select, text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session, sessionmaker

from core.ingestion import IngestionService
from core.models import (
    Event,
    Signal,
    Task,
    Team,
    TeamCanonicalSignal,
    TeamPolicy,
)
from core.snapshot_store import SnapshotStore

pytestmark = pytest.mark.isolated_db

_REVISION = "0025_rw4_3_canonical_hash_and_receipt_index"
_PREVIOUS_REVISION = "0024_rw5_team_revision"


def _sqlstate(error: DBAPIError) -> str | None:
    original = error.orig
    return getattr(original, "sqlstate", None) or getattr(
        getattr(original, "diag", None), "sqlstate", None
    )


def _owner_insert(
    engine: Engine,
    values: dict[str, Any],
) -> None:
    with engine.begin() as connection:
        connection.exec_driver_sql("SET LOCAL ROLE watch_owner")
        connection.execute(
            text(
                """
                INSERT INTO public.team_canonical_signals (
                    id, team_id, content_hash, canonical_signal_id,
                    first_intake_event_id, created_at
                )
                VALUES (
                    :id, :team_id, :content_hash, :canonical_signal_id,
                    :first_intake_event_id, :created_at
                )
                """
            ),
            values,
        )


def _expect_sqlstate(
    engine: Engine,
    statement: str,
    expected: str,
    parameters: dict[str, Any] | None = None,
) -> None:
    with engine.connect() as connection:
        transaction = connection.begin()
        connection.exec_driver_sql("SET LOCAL ROLE watch_owner")
        try:
            connection.execute(text(statement), parameters or {})
        except DBAPIError as error:
            assert _sqlstate(error) == expected, (
                f"expected SQLSTATE {expected}, got {_sqlstate(error)}: {error}"
            )
            transaction.rollback()
        else:
            transaction.rollback()
            pytest.fail(
                f"statement unexpectedly succeeded; expected SQLSTATE {expected}"
            )


def _add_ingestion_task(
    session_factory: sessionmaker[Session],
    team_id: UUID,
    origin_url: str,
) -> UUID:
    task_id = uuid4()
    with session_factory.begin() as session:
        policy = session.scalar(
            select(TeamPolicy).where(TeamPolicy.team_id == team_id)
        )
        assert policy is not None
        sources = list(policy.rules.get("sources", []))
        sources.append({"origin_url": origin_url, "source_type": "test_feed"})
        policy.rules = {**policy.rules, "sources": sources}
        session.add(
            Task(
                id=task_id,
                team_id=team_id,
                task_type="ingest_source",
                status="running",
                policy_version=policy.version,
                allowed_writes=["Signal"],
                budget={
                    "max_tool_calls": 0,
                    "max_cost_usd": 0.0,
                    "deadline_seconds": 60,
                },
            )
        )
    return task_id


def _add_team_and_task(
    session_factory: sessionmaker[Session],
    origin_url: str,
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
                budget={
                    "max_tool_calls": 0,
                    "max_cost_usd": 0.0,
                    "deadline_seconds": 60,
                },
            )
        )
    return team_id, task_id


def _seed_attested_event(
    snapshot_store: SnapshotStore,
    session_factory: sessionmaker[Session],
    team_id: UUID,
    task_id: UUID,
    *,
    content: bytes,
    origin_url: str,
) -> tuple[UUID, UUID, str]:
    content_hash = f"sha256:{hashlib.sha256(content).hexdigest()}"
    snapshot_ref, stored_hash = snapshot_store.put(content)
    assert stored_hash == content_hash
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
        session.flush()
        session.add(
            Event(
                id=event_id,
                task_id=task_id,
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
        event = session.get(Event, event_id)
        assert event is not None and event.intake_witness_version == 1
    return signal_id, event_id, content_hash


def _seed_legacy_null_witness_event(
    engine: Engine,
    session_factory: sessionmaker[Session],
    team_id: UUID,
    task_id: UUID,
    *,
    content: bytes,
    origin_url: str,
) -> tuple[UUID, UUID, str]:
    content_hash = f"sha256:{hashlib.sha256(content).hexdigest()}"
    signal_id, event_id = uuid4(), uuid4()
    snapshot_ref = f"snap://sha256/{content_hash.removeprefix('sha256:')}"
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
    with engine.begin() as connection:
        connection.exec_driver_sql("SET LOCAL ROLE watch_owner")
        connection.exec_driver_sql(
            "ALTER TABLE public.events "
            "DISABLE TRIGGER trg_events_rw4_intake_attestation"
        )
        connection.execute(
            text(
                """
                INSERT INTO public.events (
                    id, task_id, type, payload, created_at, intake_witness_version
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
    return signal_id, event_id, content_hash


def _insert_event(
    session_factory: sessionmaker[Session],
    task_id: UUID,
    event_type: str,
    payload: dict[str, Any] | None = None,
) -> UUID:
    event_id = uuid4()
    with session_factory.begin() as session:
        session.add(
            Event(
                id=event_id,
                task_id=task_id,
                type=event_type,
                payload=payload or {},
                created_at=datetime.now(timezone.utc),
            )
        )
    return event_id


def _alembic_env(isolated_db: str | None) -> dict[str, str]:
    database_url_value = os.environ.get("DATABASE_URL")
    if database_url_value is None:
        raise RuntimeError("DATABASE_URL must authenticate as watch_migrator")
    database_url = make_url(database_url_value)
    if database_url.username != "watch_migrator":
        raise RuntimeError("DATABASE_URL must authenticate as watch_migrator")
    if isolated_db is not None:
        database_url = database_url.set(database=isolated_db)
    environment = os.environ.copy()
    environment["DATABASE_URL"] = database_url.render_as_string(
        hide_password=False
    )
    return environment


def _run_alembic(
    isolated_db: str | None, *arguments: str
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-m", "alembic", *arguments],
        cwd=Path(__file__).resolve().parents[1],
        env=_alembic_env(isolated_db),
        capture_output=True,
        text=True,
        check=False,
    )


def _alembic_version(engine: Engine) -> str:
    with engine.connect() as connection:
        return connection.scalar(text("SELECT version_num FROM alembic_version"))


def test_0024_to_0025_upgrade_nowait_and_empty_downgrade(
    isolated_db: str | None,
    database_engine: Engine,
) -> None:
    assert isolated_db is not None
    downgrade = _run_alembic(isolated_db, "downgrade", _PREVIOUS_REVISION)
    assert downgrade.returncode == 0, downgrade.stdout + downgrade.stderr
    assert _alembic_version(database_engine) == _PREVIOUS_REVISION
    with database_engine.connect() as connection:
        assert connection.scalar(
            text("SELECT pg_catalog.to_regclass('public.team_canonical_signals')")
        ) is None

    with database_engine.connect() as lock_connection:
        lock_transaction = lock_connection.begin()
        lock_connection.exec_driver_sql(
            "LOCK TABLE public.events IN ACCESS SHARE MODE"
        )
        with database_engine.connect() as nowait_connection:
            nowait_transaction = nowait_connection.begin()
            with pytest.raises(DBAPIError) as lock_error:
                nowait_connection.exec_driver_sql(
                    "LOCK TABLE public.teams, public.signals, public.events "
                    "IN ACCESS EXCLUSIVE MODE NOWAIT"
                )
            assert _sqlstate(lock_error.value) == "55P03"
            nowait_transaction.rollback()

        blocked_upgrade = _run_alembic(isolated_db, "upgrade", _REVISION)
        output = blocked_upgrade.stdout + blocked_upgrade.stderr
        assert blocked_upgrade.returncode != 0
        assert (
            "could not obtain lock" in output.lower()
            or "locknotavailable" in output.lower()
        ), output
        lock_transaction.rollback()

    upgrade = _run_alembic(isolated_db, "upgrade", _REVISION)
    assert upgrade.returncode == 0, upgrade.stdout + upgrade.stderr
    assert _alembic_version(database_engine) == _REVISION

    empty_downgrade = _run_alembic(isolated_db, "downgrade", _PREVIOUS_REVISION)
    assert empty_downgrade.returncode == 0, (
        empty_downgrade.stdout + empty_downgrade.stderr
    )
    with database_engine.connect() as connection:
        assert connection.scalar(
            text("SELECT pg_catalog.to_regclass('public.team_canonical_signals')")
        ) is None
        assert connection.scalar(
            text(
                """
                SELECT pg_catalog.to_regclass(
                    'public.uq_events_triage_signal_assessed_task'
                )
                """
            )
        ) is None
    restored = _run_alembic(isolated_db, "upgrade", _REVISION)
    assert restored.returncode == 0, restored.stdout + restored.stderr
    assert _alembic_version(database_engine) == _REVISION


@pytest.mark.parametrize("existing_record", ["canonical", "receipt"])
def test_downgrade_refuses_canonical_or_assessment_history(
    isolated_db: str | None,
    database_engine: Engine,
    session_factory: sessionmaker[Session],
    prerequisites: IngestionPrerequisites,
    snapshot_store: SnapshotStore,
    existing_record: str,
) -> None:
    assert isolated_db is not None
    # This is an RW4-3 downgrade proof, so start at the revision it targets.
    # Isolated DBs are provisioned at current head (0026) by default.
    baseline = _run_alembic(isolated_db, "downgrade", _REVISION)
    assert baseline.returncode == 0, baseline.stdout + baseline.stderr
    assert _alembic_version(database_engine) == _REVISION

    if existing_record == "canonical":
        IngestionService(session_factory, snapshot_store).ingest(
            make_proposal(prerequisites)
        )
        with session_factory() as session:
            assert session.scalar(
                select(TeamCanonicalSignal.id).where(
                    TeamCanonicalSignal.team_id == prerequisites.team_id
                )
            ) is not None
        refusal = "team_canonical_signals is not empty"
    else:
        _insert_event(
            session_factory,
            prerequisites.task_id,
            "triage_signal_assessed",
            {"schema_version": 1},
        )
        refusal = "triage_signal_assessed receipts exist"

    downgrade = _run_alembic(isolated_db, "downgrade", _PREVIOUS_REVISION)
    output = downgrade.stdout + downgrade.stderr
    assert downgrade.returncode != 0
    assert refusal in output
    assert _alembic_version(database_engine) == _REVISION


def test_catalog_contract_and_runtime_read_only_privileges(
    database_engine: Engine,
) -> None:
    with database_engine.connect() as connection:
        assert connection.scalar(
            text(
                """
                SELECT pg_catalog.pg_get_userbyid(relation.relowner)
                FROM pg_catalog.pg_class AS relation
                JOIN pg_catalog.pg_namespace AS namespace
                  ON namespace.oid = relation.relnamespace
                WHERE namespace.nspname = 'public'
                  AND relation.relname = 'team_canonical_signals'
                """
            )
        ) == "watch_owner"

        constraints = set(
            connection.scalars(
                text(
                    """
                    SELECT constraint_row.conname
                    FROM pg_catalog.pg_constraint AS constraint_row
                    JOIN pg_catalog.pg_class AS relation
                      ON relation.oid = constraint_row.conrelid
                    JOIN pg_catalog.pg_namespace AS namespace
                      ON namespace.oid = relation.relnamespace
                    WHERE namespace.nspname = 'public'
                      AND relation.relname = 'team_canonical_signals'
                    """
                )
            )
        )
        assert constraints == {
            "pk_team_canonical_signals",
            "fk_team_canonical_signals_team",
            "fk_team_canonical_signals_signal",
            "fk_team_canonical_signals_event",
            "ck_team_canonical_signals_content_hash",
            "uq_team_canonical_signals_team_hash",
        }
        foreign_keys = connection.execute(
            text(
                """
                SELECT constraint_row.conname, constraint_row.condeferrable,
                       constraint_row.confupdtype, constraint_row.confdeltype
                FROM pg_catalog.pg_constraint AS constraint_row
                JOIN pg_catalog.pg_class AS relation
                  ON relation.oid = constraint_row.conrelid
                JOIN pg_catalog.pg_namespace AS namespace
                  ON namespace.oid = relation.relnamespace
                WHERE namespace.nspname = 'public'
                  AND relation.relname = 'team_canonical_signals'
                  AND constraint_row.contype = 'f'
                """
            )
        ).all()
        assert len(foreign_keys) == 3
        assert all(
            row[1] is False and row[2] == "r" and row[3] == "r"
            for row in foreign_keys
        )

        topology = connection.execute(
            text(
                """
                SELECT relation.relname
                FROM pg_catalog.pg_partitioned_table AS partitioned
                JOIN pg_catalog.pg_class AS relation
                  ON relation.oid = partitioned.partrelid
                JOIN pg_catalog.pg_namespace AS namespace
                  ON namespace.oid = relation.relnamespace
                WHERE namespace.nspname = 'public'
                  AND relation.relname IN (
                      'teams', 'signals', 'events', 'team_canonical_signals'
                  )
                """
            )
        ).scalars().all()
        assert topology == []
        inherited = connection.execute(
            text(
                """
                SELECT child.relname
                FROM pg_catalog.pg_inherits AS inheritance
                JOIN pg_catalog.pg_class AS child
                  ON child.oid = inheritance.inhrelid
                JOIN pg_catalog.pg_namespace AS namespace
                  ON namespace.oid = child.relnamespace
                WHERE namespace.nspname = 'public'
                  AND child.relname = 'team_canonical_signals'
                """
            )
        ).scalars().all()
        assert inherited == []

        indexes = connection.execute(
            text(
                """
                SELECT index_relation.relname, index_row.indisunique,
                       pg_catalog.pg_get_indexdef(index_relation.oid) AS definition
                FROM pg_catalog.pg_index AS index_row
                JOIN pg_catalog.pg_class AS index_relation
                  ON index_relation.oid = index_row.indexrelid
                WHERE index_relation.relname IN (
                    'ix_team_canonical_signals_signal_id',
                    'ix_team_canonical_signals_event_id',
                    'uq_events_triage_signal_assessed_task'
                )
                """
            )
        ).mappings().all()
        by_name = {row["relname"]: row for row in indexes}
        assert set(by_name) == {
            "ix_team_canonical_signals_signal_id",
            "ix_team_canonical_signals_event_id",
            "uq_events_triage_signal_assessed_task",
        }
        assert by_name["uq_events_triage_signal_assessed_task"]["indisunique"]
        assert "triage_signal_assessed" in by_name[
            "uq_events_triage_signal_assessed_task"
        ]["definition"]

        assert connection.scalar(
            text(
                "SELECT has_table_privilege("
                "'watch_runtime', 'public.team_canonical_signals', 'SELECT')"
            )
        )
        for privilege in ("INSERT", "UPDATE", "DELETE", "TRUNCATE"):
            assert connection.scalar(
                text(
                    "SELECT has_table_privilege("
                    "'watch_runtime', 'public.team_canonical_signals', :privilege)"
                ),
                {"privilege": privilege},
            ) is False
        assert connection.scalar(
            text(
                "SELECT has_table_privilege("
                "'watch_runtime', 'public.signal_dispositions', 'SELECT')"
            )
        )
        for privilege in ("INSERT", "UPDATE", "DELETE", "TRUNCATE"):
            assert connection.scalar(
                text(
                    "SELECT has_table_privilege("
                    "'watch_runtime', 'public.signal_dispositions', :privilege)"
                ),
                {"privilege": privilege},
            ) is False


def test_ingestion_registers_one_team_wide_winner_and_isolates_teams(
    session_factory: sessionmaker[Session],
    snapshot_store: SnapshotStore,
    prerequisites: IngestionPrerequisites,
) -> None:
    service = IngestionService(session_factory, snapshot_store)
    content = b"one exact byte sequence across several origins"
    first = service.ingest(make_proposal(prerequisites, content))
    second_origin = f"https://example.test/other/{uuid4()}"
    second_task = _add_ingestion_task(
        session_factory, prerequisites.team_id, second_origin
    )
    second = service.ingest(
        make_proposal(
            prerequisites,
            content,
            task_id=second_task,
            origin_url=second_origin,
        )
    )
    third_task = _add_ingestion_task(
        session_factory, prerequisites.team_id, prerequisites.origin_url
    )
    replay = service.ingest(make_proposal(prerequisites, content, task_id=third_task))

    assert first.outcome == "signal_ingested"
    assert second.outcome == "signal_ingested"
    assert second.signal_id != first.signal_id
    assert replay.outcome == "fetch_no_change"
    assert replay.signal_id == first.signal_id

    with session_factory() as session:
        rows = session.scalars(
            select(TeamCanonicalSignal).where(
                TeamCanonicalSignal.team_id == prerequisites.team_id,
                TeamCanonicalSignal.content_hash
                == f"sha256:{hashlib.sha256(content).hexdigest()}",
            )
        ).all()
        assert len(rows) == 1
        assert rows[0].canonical_signal_id == first.signal_id
        assert rows[0].first_intake_event_id == first.event_id
        assert rows[0].created_at is not None
        assert session.get(Event, replay.event_id).type == "fetch_no_change"

    third_origin = f"https://example.test/different-team/{uuid4()}"
    other_team_id, other_task_id = _add_team_and_task(
        session_factory, third_origin
    )
    other = service.ingest(
        make_proposal(
            prerequisites,
            content,
            task_id=other_task_id,
            origin_url=third_origin,
        )
    )
    assert other.outcome == "signal_ingested"
    with session_factory() as session:
        other_row = session.scalar(
            select(TeamCanonicalSignal).where(
                TeamCanonicalSignal.team_id == other_team_id,
                TeamCanonicalSignal.content_hash
                == f"sha256:{hashlib.sha256(content).hexdigest()}",
            )
        )
        assert other_row is not None
        assert other_row.canonical_signal_id == other.signal_id


def test_same_origin_on_conflict_winner_path_registers_canonical_signal(
    session_factory: sessionmaker[Session],
    snapshot_store: SnapshotStore,
    prerequisites: IngestionPrerequisites,
) -> None:
    second_task = _add_ingestion_task(
        session_factory, prerequisites.team_id, prerequisites.origin_url
    )
    service = IngestionService(session_factory, snapshot_store)
    proposal_a = make_proposal(prerequisites)
    proposal_b = make_proposal(prerequisites, task_id=second_task)
    start = Barrier(2)
    engine = session_factory.kw["bind"]

    def wait_for_signal_insert(
        connection: Any,
        cursor: Any,
        statement: str,
        parameters: Any,
        context: Any,
        executemany: bool,
    ) -> None:
        if "insert into signals" in statement.lower():
            start.wait(timeout=10)

    from sqlalchemy import event as sqlalchemy_event

    sqlalchemy_event.listen(engine, "before_cursor_execute", wait_for_signal_insert)
    try:
        with ThreadPoolExecutor(max_workers=2) as executor:
            futures = [
                executor.submit(service.ingest, proposal_a),
                executor.submit(service.ingest, proposal_b),
            ]
            results = [future.result(timeout=20) for future in futures]
    finally:
        sqlalchemy_event.remove(
            engine, "before_cursor_execute", wait_for_signal_insert
        )

    assert {result.outcome for result in results} == {
        "signal_ingested",
        "fetch_no_change",
    }
    assert results[0].signal_id == results[1].signal_id
    with session_factory() as session:
        canonical = session.scalar(
            select(TeamCanonicalSignal).where(
                TeamCanonicalSignal.team_id == prerequisites.team_id
            )
        )
        assert canonical is not None
        assert canonical.canonical_signal_id == results[0].signal_id


@pytest.mark.parametrize("rollback_winner", [False, True])
def test_two_session_team_hash_arbitration_is_commit_ordered(
    session_factory: sessionmaker[Session],
    snapshot_store: SnapshotStore,
    prerequisites: IngestionPrerequisites,
    monkeypatch: pytest.MonkeyPatch,
    rollback_winner: bool,
) -> None:
    origin_b = f"https://example.test/concurrent-b/{uuid4()}"
    task_b = _add_ingestion_task(session_factory, prerequisites.team_id, origin_b)
    content = b"same team hash, different source origins"
    proposal_a = make_proposal(prerequisites, content)
    proposal_b = make_proposal(
        prerequisites, content, task_id=task_b, origin_url=origin_b
    )
    proposal_b = type(proposal_b)(
        task_id=proposal_b.task_id,
        origin_url=proposal_b.origin_url,
        source_type=proposal_b.source_type,
        fetched_at=datetime(2000, 1, 1, tzinfo=timezone.utc),
        content=proposal_b.content,
        claimed_content_hash=proposal_b.claimed_content_hash,
        extracted_summary=proposal_b.extracted_summary,
    )

    ids = {
        "canonical-a": iter(
            UUID(f"ffffffff-ffff-4fff-8fff-{number:012x}")
            for number in (1, 2, 3)
        ),
        "canonical-b": iter(
            UUID(f"00000000-0000-4000-8000-{number:012x}")
            for number in (1, 2, 3)
        ),
    }

    def deterministic_uuid4() -> UUID:
        return next(ids[current_thread().name])

    monkeypatch.setattr("core.ingestion.uuid4", deterministic_uuid4)

    first_inserted = ThreadEvent()
    second_attempting = ThreadEvent()
    release_first = ThreadEvent()
    engine = session_factory.kw["bind"]

    def before_cursor_execute(
        connection: Any,
        cursor: Any,
        statement: str,
        parameters: Any,
        context: Any,
        executemany: bool,
    ) -> None:
        if "insert into team_canonical_signals" not in statement.lower():
            return
        if current_thread().name == "canonical-b":
            second_attempting.set()

    def after_cursor_execute(
        connection: Any,
        cursor: Any,
        statement: str,
        parameters: Any,
        context: Any,
        executemany: bool,
    ) -> None:
        if (
            "insert into team_canonical_signals" in statement.lower()
            and current_thread().name == "canonical-a"
        ):
            first_inserted.set()
            if not release_first.wait(timeout=20):
                raise TimeoutError("test did not release the first canonical insert")
            if rollback_winner:
                raise RuntimeError("injected winner rollback")

    from sqlalchemy import event as sqlalchemy_event

    sqlalchemy_event.listen(engine, "before_cursor_execute", before_cursor_execute)
    sqlalchemy_event.listen(engine, "after_cursor_execute", after_cursor_execute)
    service = IngestionService(session_factory, snapshot_store)

    def ingest_as(label: str, proposal: Any):
        current_thread().name = label
        return service.ingest(proposal)

    try:
        with ThreadPoolExecutor(max_workers=2) as executor:
            first_future = executor.submit(ingest_as, "canonical-a", proposal_a)
            assert first_inserted.wait(timeout=15)
            second_future = executor.submit(ingest_as, "canonical-b", proposal_b)
            assert second_attempting.wait(timeout=15)

            deadline = time.monotonic() + 10
            observed_lock_wait = False
            while time.monotonic() < deadline:
                with engine.connect() as monitor:
                    wait_rows = monitor.execute(
                        text(
                            """
                            SELECT pg_catalog.pg_blocking_pids(activity.pid)
                            FROM pg_catalog.pg_stat_activity AS activity
                            WHERE activity.pid <> pg_catalog.pg_backend_pid()
                              AND activity.wait_event_type = 'Lock'
                              AND activity.query ILIKE
                                  '%INSERT INTO team_canonical_signals%'
                            """
                        )
                    ).all()
                if any(row[0] for row in wait_rows):
                    observed_lock_wait = True
                    break
                if second_future.done():
                    break
                time.sleep(0.05)

            assert observed_lock_wait, (
                "Session B did not expose a PostgreSQL lock wait on the "
                "Team/hash unique index while Session A held its insert"
            )
            assert not second_future.done()
            release_first.set()

            if rollback_winner:
                with pytest.raises(RuntimeError, match="injected winner rollback"):
                    first_future.result(timeout=20)
                winner_b = second_future.result(timeout=20)
            else:
                winner_a = first_future.result(timeout=20)
                second_result = second_future.result(timeout=20)
                assert second_result.outcome == "signal_ingested"
                assert second_result.signal_id != winner_a.signal_id
                assert second_result.event_id != winner_a.event_id
    finally:
        release_first.set()
        sqlalchemy_event.remove(engine, "before_cursor_execute", before_cursor_execute)
        sqlalchemy_event.remove(engine, "after_cursor_execute", after_cursor_execute)

    with session_factory() as session:
        canonical = session.scalar(
            select(TeamCanonicalSignal).where(
                TeamCanonicalSignal.team_id == prerequisites.team_id,
                TeamCanonicalSignal.content_hash
                == f"sha256:{hashlib.sha256(content).hexdigest()}",
            )
        )
        assert canonical is not None
        if rollback_winner:
            assert canonical.canonical_signal_id == winner_b.signal_id
            assert canonical.first_intake_event_id == winner_b.event_id
            assert (
                session.get(Signal, UUID("ffffffff-ffff-4fff-8fff-000000000001"))
                is None
            )
        else:
            assert canonical.canonical_signal_id == winner_a.signal_id
            assert canonical.first_intake_event_id == winner_a.event_id
            assert winner_a.signal_id.int > UUID(
                "00000000-0000-4000-8000-000000000001"
            ).int
            assert second_result.signal_id.int < winner_a.signal_id.int
            second_signal = session.get(Signal, second_result.signal_id)
            second_event = session.get(Event, second_result.event_id)
            assert second_signal is not None
            assert second_event is not None
            assert second_signal.origin_url == origin_b
            assert second_signal.fetched_at == proposal_b.fetched_at
            assert second_event.type == "signal_ingested"
            assert second_event.payload["signal_id"] == str(second_signal.id)
            assert canonical.canonical_signal_id != UUID(
                "00000000-0000-4000-8000-000000000001"
            )
            assert canonical.created_at is not None


def test_reused_signal_after_0024_upgrade_creates_missing_canonical_entry(
    isolated_db: str | None,
    database_engine: Engine,
    session_factory: sessionmaker[Session],
    snapshot_store: SnapshotStore,
    prerequisites: IngestionPrerequisites,
) -> None:
    assert isolated_db is not None
    downgrade = _run_alembic(isolated_db, "downgrade", _PREVIOUS_REVISION)
    assert downgrade.returncode == 0, downgrade.stdout + downgrade.stderr

    content = b"legacy intake row before canonical table introduction"
    signal_id, _, content_hash = _seed_attested_event(
        snapshot_store,
        session_factory,
        prerequisites.team_id,
        prerequisites.task_id,
        content=content,
        origin_url=prerequisites.origin_url,
    )
    upgrade = _run_alembic(isolated_db, "upgrade", _REVISION)
    assert upgrade.returncode == 0, upgrade.stdout + upgrade.stderr

    new_task = _add_ingestion_task(
        session_factory, prerequisites.team_id, prerequisites.origin_url
    )
    result = IngestionService(session_factory, snapshot_store).ingest(
        make_proposal(
            prerequisites,
            content,
            task_id=new_task,
            origin_url=prerequisites.origin_url,
        )
    )
    assert result.outcome == "fetch_no_change"
    assert result.signal_id == signal_id
    with session_factory() as session:
        canonical = session.scalar(
            select(TeamCanonicalSignal).where(
                TeamCanonicalSignal.team_id == prerequisites.team_id,
                TeamCanonicalSignal.content_hash == content_hash,
            )
        )
        assert canonical is not None
        assert canonical.canonical_signal_id == signal_id
        assert canonical.first_intake_event_id == result.event_id


def test_canonical_attestation_rejects_missing_invalid_legacy_and_cross_team_witnesses(
    snapshot_store: SnapshotStore,
    session_factory: sessionmaker[Session],
    database_engine: Engine,
    prerequisites: IngestionPrerequisites,
) -> None:
    signal_id, event_id, content_hash = _seed_attested_event(
        snapshot_store,
        session_factory,
        prerequisites.team_id,
        prerequisites.task_id,
        content=b"valid intake witness",
        origin_url=prerequisites.origin_url,
    )
    values = {
        "id": uuid4(),
        "team_id": prerequisites.team_id,
        "content_hash": content_hash,
        "canonical_signal_id": signal_id,
        "first_intake_event_id": event_id,
        "created_at": datetime(2000, 1, 1, tzinfo=timezone.utc),
    }

    missing_event = {**values, "id": uuid4(), "first_intake_event_id": uuid4()}
    _expect_sqlstate(
        database_engine,
        """
        INSERT INTO public.team_canonical_signals (
            id, team_id, content_hash, canonical_signal_id,
            first_intake_event_id, created_at
        )
        VALUES (
            :id, :team_id, :content_hash, :canonical_signal_id,
            :first_intake_event_id, :created_at
        )
        """,
        "23503",
        missing_event,
    )

    invalid_hash = {
        **values,
        "id": uuid4(),
        "content_hash": "sha256:not-a-lowercase-hex-digest",
    }
    _expect_sqlstate(
        database_engine,
        """
        INSERT INTO public.team_canonical_signals (
            id, team_id, content_hash, canonical_signal_id,
            first_intake_event_id, created_at
        )
        VALUES (
            :id, :team_id, :content_hash, :canonical_signal_id,
            :first_intake_event_id, :created_at
        )
        """,
        "23514",
        invalid_hash,
    )

    non_intake_event_id = _insert_event(
        session_factory, prerequisites.task_id, "proposal_rejected", {"reason": "test"}
    )
    non_intake = {
        **values,
        "id": uuid4(),
        "first_intake_event_id": non_intake_event_id,
    }
    _expect_sqlstate(
        database_engine,
        """
        INSERT INTO public.team_canonical_signals (
            id, team_id, content_hash, canonical_signal_id,
            first_intake_event_id, created_at
        )
        VALUES (
            :id, :team_id, :content_hash, :canonical_signal_id,
            :first_intake_event_id, :created_at
        )
        """,
        "23514",
        non_intake,
    )

    legacy_signal, legacy_event, legacy_hash = _seed_legacy_null_witness_event(
        database_engine,
        session_factory,
        prerequisites.team_id,
        prerequisites.task_id,
        content=b"legacy null intake witness",
        origin_url=f"https://example.test/legacy/{uuid4()}",
    )
    legacy_values = {
        **values,
        "id": uuid4(),
        "content_hash": legacy_hash,
        "canonical_signal_id": legacy_signal,
        "first_intake_event_id": legacy_event,
    }
    _expect_sqlstate(
        database_engine,
        """
        INSERT INTO public.team_canonical_signals (
            id, team_id, content_hash, canonical_signal_id,
            first_intake_event_id, created_at
        )
        VALUES (
            :id, :team_id, :content_hash, :canonical_signal_id,
            :first_intake_event_id, :created_at
        )
        """,
        "23514",
        legacy_values,
    )

    other_origin = f"https://example.test/cross-team/{uuid4()}"
    other_team_id, other_task_id = _add_team_and_task(
        session_factory, other_origin
    )
    other_signal, other_event, other_hash = _seed_attested_event(
        snapshot_store,
        session_factory,
        other_team_id,
        other_task_id,
        content=b"other team's attested signal",
        origin_url=other_origin,
    )
    cross_team = {
        **values,
        "id": uuid4(),
        "content_hash": other_hash,
        "canonical_signal_id": other_signal,
        "first_intake_event_id": other_event,
    }
    _expect_sqlstate(
        database_engine,
        """
        INSERT INTO public.team_canonical_signals (
            id, team_id, content_hash, canonical_signal_id,
            first_intake_event_id, created_at
        )
        VALUES (
            :id, :team_id, :content_hash, :canonical_signal_id,
            :first_intake_event_id, :created_at
        )
        """,
        "23514",
        cross_team,
    )


def test_canonical_signal_must_match_signal_and_event_hash_and_stamps_database_time(
    snapshot_store: SnapshotStore,
    session_factory: sessionmaker[Session],
    database_engine: Engine,
    prerequisites: IngestionPrerequisites,
) -> None:
    signal_id, event_id, content_hash = _seed_attested_event(
        snapshot_store,
        session_factory,
        prerequisites.team_id,
        prerequisites.task_id,
        content=b"database clock witness",
        origin_url=prerequisites.origin_url,
    )
    other_signal_id, _, _ = _seed_attested_event(
        snapshot_store,
        session_factory,
        prerequisites.team_id,
        prerequisites.task_id,
        content=b"database clock witness",
        origin_url=f"https://example.test/hash-twin/{uuid4()}",
    )
    signal_event_mismatch = {
        "id": uuid4(),
        "team_id": prerequisites.team_id,
        "content_hash": content_hash,
        "canonical_signal_id": other_signal_id,
        "first_intake_event_id": event_id,
        "created_at": datetime.now(timezone.utc),
    }
    _expect_sqlstate(
        database_engine,
        """
        INSERT INTO public.team_canonical_signals (
            id, team_id, content_hash, canonical_signal_id,
            first_intake_event_id, created_at
        )
        VALUES (
            :id, :team_id, :content_hash, :canonical_signal_id,
            :first_intake_event_id, :created_at
        )
        """,
        "23514",
        signal_event_mismatch,
    )

    forged_event_id = uuid4()
    payload_hash = f"sha256:{'b' * 64}"
    payload = (
        '{"origin_url":"' + prerequisites.origin_url + '",'
        '"source_type":"test_feed",'
        '"content_hash":"' + payload_hash + '",'
        '"signal_id":"' + str(signal_id) + '",'
        '"snapshot_ref":"snap://sha256/'
        + content_hash.removeprefix("sha256:")
        + '"}'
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
                    :created_at, 1
                )
                """
            ),
            {
                "id": forged_event_id,
                "task_id": prerequisites.task_id,
                "payload": payload,
                "created_at": datetime.now(timezone.utc),
            },
        )
        connection.exec_driver_sql(
            "ALTER TABLE public.events "
            "ENABLE TRIGGER trg_events_rw4_intake_attestation"
        )
    wrong_payload_hash = {
        "id": uuid4(),
        "team_id": prerequisites.team_id,
        "content_hash": content_hash,
        "canonical_signal_id": signal_id,
        "first_intake_event_id": forged_event_id,
        "created_at": datetime.now(timezone.utc),
    }
    _expect_sqlstate(
        database_engine,
        """
        INSERT INTO public.team_canonical_signals (
            id, team_id, content_hash, canonical_signal_id,
            first_intake_event_id, created_at
        )
        VALUES (
            :id, :team_id, :content_hash, :canonical_signal_id,
            :first_intake_event_id, :created_at
        )
        """,
        "23514",
        wrong_payload_hash,
    )

    other_hash = f"sha256:{'a' * 64}"
    mismatch = {
        "id": uuid4(),
        "team_id": prerequisites.team_id,
        "content_hash": other_hash,
        "canonical_signal_id": signal_id,
        "first_intake_event_id": event_id,
        "created_at": datetime(2000, 1, 1, tzinfo=timezone.utc),
    }
    _expect_sqlstate(
        database_engine,
        """
        INSERT INTO public.team_canonical_signals (
            id, team_id, content_hash, canonical_signal_id,
            first_intake_event_id, created_at
        )
        VALUES (
            :id, :team_id, :content_hash, :canonical_signal_id,
            :first_intake_event_id, :created_at
        )
        """,
        "23514",
        mismatch,
    )

    with database_engine.connect() as connection:
        before = connection.scalar(text("SELECT pg_catalog.clock_timestamp()"))
    _owner_insert(
        database_engine,
        {
            "id": uuid4(),
            "team_id": prerequisites.team_id,
            "content_hash": content_hash,
            "canonical_signal_id": signal_id,
            "first_intake_event_id": event_id,
            "created_at": datetime(2000, 1, 1, tzinfo=timezone.utc),
        },
    )
    with database_engine.connect() as connection:
        after = connection.scalar(text("SELECT pg_catalog.clock_timestamp()"))
        created_at = connection.scalar(
            text(
                "SELECT created_at FROM public.team_canonical_signals "
                "WHERE team_id = :team_id AND content_hash = :content_hash"
            ),
            {"team_id": prerequisites.team_id, "content_hash": content_hash},
        )
    assert before <= created_at <= after
    assert created_at.year > 2020


def test_canonical_unique_key_and_immutability_truncate_and_cascade_guards(
    snapshot_store: SnapshotStore,
    session_factory: sessionmaker[Session],
    database_engine: Engine,
    prerequisites: IngestionPrerequisites,
) -> None:
    content = b"one unique canonical hash"
    first_signal, first_event, content_hash = _seed_attested_event(
        snapshot_store,
        session_factory,
        prerequisites.team_id,
        prerequisites.task_id,
        content=content,
        origin_url=prerequisites.origin_url,
    )
    second_signal, second_event, _ = _seed_attested_event(
        snapshot_store,
        session_factory,
        prerequisites.team_id,
        prerequisites.task_id,
        content=content,
        origin_url=f"https://example.test/second-origin/{uuid4()}",
    )
    first_values = {
        "id": uuid4(),
        "team_id": prerequisites.team_id,
        "content_hash": content_hash,
        "canonical_signal_id": first_signal,
        "first_intake_event_id": first_event,
        "created_at": datetime.now(timezone.utc),
    }
    _owner_insert(database_engine, first_values)
    duplicate = {
        **first_values,
        "id": uuid4(),
        "canonical_signal_id": second_signal,
        "first_intake_event_id": second_event,
    }
    _expect_sqlstate(
        database_engine,
        """
        INSERT INTO public.team_canonical_signals (
            id, team_id, content_hash, canonical_signal_id,
            first_intake_event_id, created_at
        )
        VALUES (
            :id, :team_id, :content_hash, :canonical_signal_id,
            :first_intake_event_id, :created_at
        )
        """,
        "23505",
        duplicate,
    )

    _expect_sqlstate(
        database_engine,
        "UPDATE public.team_canonical_signals "
        "SET created_at = pg_catalog.clock_timestamp() WHERE id = :id",
        "55000",
        {"id": first_values["id"]},
    )
    _expect_sqlstate(
        database_engine,
        "DELETE FROM public.team_canonical_signals WHERE id = :id",
        "55000",
        {"id": first_values["id"]},
    )
    _expect_sqlstate(
        database_engine,
        "TRUNCATE TABLE public.team_canonical_signals",
        "55000",
    )
    _expect_sqlstate(
        database_engine,
        "TRUNCATE TABLE public.teams CASCADE",
        "55000",
    )


def test_assessment_receipt_index_and_immutable_event_guard(
    session_factory: sessionmaker[Session],
    database_engine: Engine,
    prerequisites: IngestionPrerequisites,
    unrelated_task: UUID,
) -> None:
    receipt_id = _insert_event(
        session_factory,
        prerequisites.task_id,
        "triage_signal_assessed",
        {"schema_version": 1, "assessment_fingerprint": "sha256:" + "a" * 64},
    )
    _insert_event(
        session_factory,
        unrelated_task,
        "triage_signal_assessed",
        {"schema_version": 1},
    )
    _expect_sqlstate(
        database_engine,
        """
        INSERT INTO public.events (id, task_id, type, payload, created_at)
        VALUES (
            :id, :task_id, 'triage_signal_assessed',
            CAST(:payload AS jsonb), :created_at
        )
        """,
        "23505",
        {
            "id": uuid4(),
            "task_id": prerequisites.task_id,
            "payload": '{"schema_version":1}',
            "created_at": datetime.now(timezone.utc),
        },
    )

    _expect_sqlstate(
        database_engine,
        "UPDATE public.events SET payload = payload || CAST(:patch AS jsonb) "
        "WHERE id = :id",
        "55000",
        {"id": receipt_id, "patch": '{"replayed":true}'},
    )
    _expect_sqlstate(
        database_engine,
        "DELETE FROM public.events WHERE id = :id",
        "55000",
        {"id": receipt_id},
    )

    mutable_event = _insert_event(
        session_factory, prerequisites.task_id, "proposal_rejected", {"reason": "test"}
    )
    _expect_sqlstate(
        database_engine,
        "UPDATE public.events SET type = 'triage_signal_assessed' WHERE id = :id",
        "55000",
        {"id": mutable_event},
    )
    _expect_sqlstate(
        database_engine,
        "UPDATE public.events SET type = 'proposal_rejected' WHERE id = :id",
        "55000",
        {"id": receipt_id},
    )


def test_ingestion_succeeds_under_watch_test_app_and_registers_canonical_signal(
    application_session_factory: sessionmaker[Session],
    snapshot_store: SnapshotStore,
    prerequisites: IngestionPrerequisites,
) -> None:
    result = IngestionService(
        application_session_factory, snapshot_store
    ).ingest(make_proposal(prerequisites))
    assert result.outcome == "signal_ingested"
    with application_session_factory() as session:
        assert session.scalar(
            select(TeamCanonicalSignal).where(
                TeamCanonicalSignal.team_id == prerequisites.team_id,
                TeamCanonicalSignal.canonical_signal_id == result.signal_id,
            )
        ) is not None
        assert session.scalar(text("SELECT current_user")) == "watch_test_app"
