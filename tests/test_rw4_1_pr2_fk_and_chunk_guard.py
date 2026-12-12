"""PostgreSQL 16 proofs for RW4-1B PR 2 FK and KnowledgeChunk guards."""

from __future__ import annotations

import hashlib
import json
import os
import threading
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from queue import Queue
from time import monotonic, sleep
from typing import Callable
from uuid import UUID, uuid4

import psycopg
import pytest
from alembic import command
from alembic.config import Config
from psycopg import sql
from sqlalchemy import create_engine, event, text
from sqlalchemy.engine import URL, Engine, make_url
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session, sessionmaker

from core.embeddings import EmbeddingBatch, EmbeddingSpace
from core.knowledge_index import SignalIndexer, content_hash, text_hash
from core.models import KnowledgeChunk, Signal

pytestmark = pytest.mark.isolated_db

_RW41 = "0021_rw4_1_signal_disposition_and_guards"
_RW42 = "0022_rw4_1_disposition_task_fk"
_RW43 = "0023_rw4_knowledge_chunk_signal_guard"
_IDENTITY = "triage_identity_v1"
_DEFERRED_REASON = "no_eligible_thread"


@dataclass(frozen=True)
class MigrationDatabase:
    engine: Engine
    admin_url: URL
    database_name: str


@dataclass(frozen=True)
class MigrationGraph:
    team_id: UUID
    policy_id: UUID
    task_id: UUID
    signal_id: UUID
    other_team_id: UUID
    other_policy_id: UUID
    other_signal_id: UUID


@dataclass(frozen=True)
class SignalProjection:
    signal_id: UUID
    content: bytes
    chunk_id: UUID | None = None


def _alembic_config(connection) -> Config:
    config = Config(str(Path(__file__).resolve().parents[1] / "alembic.ini"))
    config.attributes["connection"] = connection
    return config


def _upgrade(engine: Engine, revision: str) -> None:
    with engine.begin() as connection:
        connection.exec_driver_sql("SET LOCAL ROLE watch_owner")
        command.upgrade(_alembic_config(connection), revision)


def _downgrade(engine: Engine, revision: str) -> None:
    with engine.begin() as connection:
        connection.exec_driver_sql("SET LOCAL ROLE watch_owner")
        command.downgrade(_alembic_config(connection), revision)


def _version(engine: Engine) -> str:
    with engine.connect() as connection:
        return str(
            connection.scalar(text("SELECT version_num FROM public.alembic_version"))
        )


@pytest.fixture
def pr2_migration_database() -> MigrationDatabase:
    configured_admin_url = (
        os.environ.get("DATABASE_ADMIN_URL") or os.environ.get("TEST_DATABASE_URL")
    )
    if not configured_admin_url:
        pytest.skip(
            "DATABASE_ADMIN_URL or TEST_DATABASE_URL is required for migration proof"
        )

    admin_url = make_url(configured_admin_url)
    admin_psycopg_url = admin_url.set(drivername="postgresql").render_as_string(
        hide_password=False
    )
    database_name = f"rw41_pr2_{uuid4().hex[:12]}"
    roles_required = {
        "watch_owner",
        "watch_migrator",
        "watch_runtime",
        "watch_test_app",
    }
    created = False
    engine: Engine | None = None

    with psycopg.connect(admin_psycopg_url, autocommit=True) as admin:
        roles = {
            row[0]
            for row in admin.execute(
                """
                SELECT rolname
                FROM pg_catalog.pg_roles
                WHERE rolname = ANY(%s)
                """,
                (list(roles_required),),
            ).fetchall()
        }
        if not roles_required.issubset(roles):
            pytest.skip(
                "watch_owner, watch_migrator, watch_runtime, and "
                "watch_test_app roles must be provisioned"
            )

        admin.execute(
            sql.SQL("CREATE DATABASE {} OWNER watch_owner").format(
                sql.Identifier(database_name)
            )
        )
        created = True
        admin.execute(
            sql.SQL("REVOKE ALL ON DATABASE {} FROM PUBLIC").format(
                sql.Identifier(database_name)
            )
        )
        admin.execute(
            sql.SQL(
                "GRANT CONNECT ON DATABASE {} "
                "TO watch_migrator, watch_runtime, watch_test_app"
            ).format(sql.Identifier(database_name))
        )

    database_url = admin_url.set(database=database_name)
    database_psycopg_url = database_url.set(drivername="postgresql").render_as_string(
        hide_password=False
    )
    try:
        with psycopg.connect(database_psycopg_url, autocommit=True) as bootstrap:
            bootstrap.execute("CREATE EXTENSION IF NOT EXISTS vector")
            bootstrap.execute("ALTER SCHEMA public OWNER TO watch_owner")
            bootstrap.execute("REVOKE ALL ON SCHEMA public FROM PUBLIC")
            bootstrap.execute(
                "GRANT USAGE ON SCHEMA public "
                "TO watch_migrator, watch_runtime, watch_test_app"
            )

        engine = create_engine(database_url)
        _upgrade(engine, _RW41)
        yield MigrationDatabase(engine, database_url, database_name)
    finally:
        if engine is not None:
            engine.dispose()
        if created:
            with psycopg.connect(admin_psycopg_url, autocommit=True) as admin:
                admin.execute(
                    sql.SQL("DROP DATABASE {} WITH (FORCE)").format(
                        sql.Identifier(database_name)
                    )
                )


def _insert_task(
    connection,
    *,
    task_id: UUID,
    team_id: UUID,
    policy_version: int = 1,
    task_type: str = "ingest_source",
    signal_id: UUID | None = None,
    identity_version: str | None = None,
) -> None:
    connection.execute(
        text(
            """
            INSERT INTO public.tasks (
                id, team_id, task_type, signal_id, identity_version, status,
                policy_version, allowed_writes, budget
            )
            VALUES (
                :id, :team_id, :task_type, :signal_id, :identity_version,
                'running', :policy_version,
                CAST(:allowed_writes AS jsonb), CAST(:budget AS jsonb)
            )
            """
        ),
        {
            "id": task_id,
            "team_id": team_id,
            "task_type": task_type,
            "signal_id": signal_id,
            "identity_version": identity_version,
            "policy_version": policy_version,
            "allowed_writes": json.dumps(["Signal"]),
            "budget": json.dumps(
                {
                    "max_tool_calls": 0,
                    "max_cost_usd": 0.0,
                    "deadline_seconds": 60,
                }
            ),
        },
    )


def _insert_disposition(
    connection,
    *,
    team_id: UUID,
    signal_id: UUID,
    task_id: UUID,
    identity_version: str = _IDENTITY,
) -> UUID:
    disposition_id = uuid4()
    connection.execute(
        text(
            """
            INSERT INTO public.signal_dispositions (
                id, team_id, signal_id, disposition, thread_id,
                duplicate_of_signal_id, reason_code, decided_by_task_id,
                identity_version
            )
            VALUES (
                :id, :team_id, :signal_id, 'deferred', NULL,
                NULL, :reason_code, :task_id, :identity_version
            )
            """
        ),
        {
            "id": disposition_id,
            "team_id": team_id,
            "signal_id": signal_id,
            "reason_code": _DEFERRED_REASON,
            "task_id": task_id,
            "identity_version": identity_version,
        },
    )
    return disposition_id


def _insert_request_event(connection, task_id: UUID) -> UUID:
    event_id = uuid4()
    connection.execute(
        text(
            """
            INSERT INTO public.events (id, task_id, type, payload, created_at)
            VALUES (:id, :task_id, 'triage_signal_requested', '{}'::jsonb, now())
            """
        ),
        {"id": event_id, "task_id": task_id},
    )
    return event_id


def _migration_graph(engine: Engine) -> MigrationGraph:
    team_id, policy_id, task_id, signal_id = (uuid4() for _ in range(4))
    other_team_id, other_policy_id, other_signal_id = (uuid4() for _ in range(3))
    now_hash = hashlib.sha256(str(uuid4()).encode()).hexdigest()
    other_hash = hashlib.sha256(str(uuid4()).encode()).hexdigest()
    with engine.begin() as connection:
        connection.exec_driver_sql("SET LOCAL ROLE watch_owner")
        connection.execute(
            text(
                "INSERT INTO public.teams (id, domain, status) "
                "VALUES (:id, :domain, 'active')"
            ),
            {"id": team_id, "domain": f"pr2-{team_id.hex}.example"},
        )
        connection.execute(
            text(
                "INSERT INTO public.team_policies (id, team_id, version, rules) "
                "VALUES (:id, :team_id, 1, '{}'::jsonb)"
            ),
            {"id": policy_id, "team_id": team_id},
        )
        connection.execute(
            text(
                "INSERT INTO public.teams (id, domain, status) "
                "VALUES (:id, :domain, 'active')"
            ),
            {"id": other_team_id, "domain": f"pr2-{other_team_id.hex}.example"},
        )
        connection.execute(
            text(
                "INSERT INTO public.team_policies (id, team_id, version, rules) "
                "VALUES (:id, :team_id, 1, '{}'::jsonb)"
            ),
            {"id": other_policy_id, "team_id": other_team_id},
        )
        connection.execute(
            text(
                """
                INSERT INTO public.signals (
                    id, domain, source_type, origin_url, fetched_at,
                    content_hash, snapshot_ref
                )
                VALUES (
                    :id, :domain, 'test_feed', :url, now(),
                    :content_hash, :snapshot_ref
                )
                """
            ),
            {
                "id": signal_id,
                "domain": f"pr2-{team_id.hex}.example",
                "url": f"https://example.test/pr2/{signal_id}",
                "content_hash": f"sha256:{now_hash}",
                "snapshot_ref": f"snap://sha256/{now_hash}",
            },
        )
        connection.execute(
            text(
                """
                INSERT INTO public.signals (
                    id, domain, source_type, origin_url, fetched_at,
                    content_hash, snapshot_ref
                )
                VALUES (
                    :id, :domain, 'test_feed', :url, now(),
                    :content_hash, :snapshot_ref
                )
                """
            ),
            {
                "id": other_signal_id,
                "domain": f"pr2-{other_team_id.hex}.example",
                "url": f"https://example.test/pr2/{other_signal_id}",
                "content_hash": f"sha256:{other_hash}",
                "snapshot_ref": f"snap://sha256/{other_hash}",
            },
        )
        _insert_task(
            connection,
            task_id=task_id,
            team_id=team_id,
        )
    return MigrationGraph(
        team_id,
        policy_id,
        task_id,
        signal_id,
        other_team_id,
        other_policy_id,
        other_signal_id,
    )


def _new_triage_task(
    engine: Engine,
    graph: MigrationGraph,
    *,
    team_id: UUID | None = None,
    signal_id: UUID | None = None,
    identity_version: str = _IDENTITY,
    drop_identity_check: bool = False,
) -> UUID:
    task_id = uuid4()
    with engine.begin() as connection:
        connection.exec_driver_sql("SET LOCAL ROLE watch_owner")
        if drop_identity_check:
            connection.exec_driver_sql(
                "ALTER TABLE public.tasks "
                "DROP CONSTRAINT ck_tasks_triage_identity"
            )
        _insert_task(
            connection,
            task_id=task_id,
            team_id=team_id or graph.team_id,
            task_type="triage_signal",
            signal_id=signal_id or graph.signal_id,
            identity_version=identity_version,
        )
    return task_id


def _assert_sqlstate(
    engine: Engine,
    statement: str,
    parameters: dict[str, object],
    expected_sqlstate: str,
) -> None:
    with engine.connect() as connection:
        transaction = connection.begin()
        try:
            connection.execute(text(statement), parameters)
        except DBAPIError as error:
            transaction.rollback()
            actual = getattr(error.orig, "sqlstate", None)
            assert actual == expected_sqlstate, repr(error)
        else:
            transaction.rollback()
            pytest.fail(f"expected SQLSTATE {expected_sqlstate}: {statement}")


def _assert_fk_exists(engine: Engine, expected: bool) -> None:
    with engine.connect() as connection:
        exists = connection.scalar(
            text(
                """
                SELECT EXISTS (
                    SELECT 1
                    FROM pg_catalog.pg_constraint
                    WHERE conrelid = 'public.signal_dispositions'::regclass
                      AND conname = 'fk_signal_dispositions_task_identity'
                )
                """
            )
        )
    assert bool(exists) is expected


def _assert_no_pr2_functions(engine: Engine) -> None:
    with engine.connect() as connection:
        count = connection.scalar(
            text(
                """
                SELECT count(*)
                FROM pg_catalog.pg_proc AS procedure_row
                JOIN pg_catalog.pg_namespace AS namespace
                  ON namespace.oid = procedure_row.pronamespace
                WHERE namespace.nspname = 'public'
                  AND procedure_row.proname IN (
                      'lock_rw4_knowledge_chunk_parent_signal',
                      'reject_rw4_knowledge_chunk_truncate'
                  )
                """
            )
        )
    assert count == 0


def test_0022_upgrade_and_empty_downgrade_round_trip(
    pr2_migration_database: MigrationDatabase,
) -> None:
    engine = pr2_migration_database.engine
    _upgrade(engine, _RW42)
    assert _version(engine) == _RW42
    _assert_fk_exists(engine, True)

    _downgrade(engine, _RW41)
    assert _version(engine) == _RW41
    _assert_fk_exists(engine, False)


@pytest.mark.parametrize(
    "failure_case",
    ["disposition", "triage_task", "request_event", "nowait"],
)
def test_0022_upgrade_fails_closed_without_partial_ddl(
    pr2_migration_database: MigrationDatabase,
    failure_case: str,
) -> None:
    engine = pr2_migration_database.engine
    graph = _migration_graph(engine)
    blocker = None
    blocker_transaction = None

    if failure_case == "disposition":
        with engine.begin() as connection:
            connection.exec_driver_sql("SET LOCAL ROLE watch_owner")
            _insert_disposition(
                connection,
                team_id=graph.team_id,
                signal_id=graph.signal_id,
                task_id=graph.task_id,
            )
    elif failure_case == "triage_task":
        _new_triage_task(engine, graph)
    elif failure_case == "request_event":
        with engine.begin() as connection:
            connection.exec_driver_sql("SET LOCAL ROLE watch_owner")
            _insert_request_event(connection, graph.task_id)
    else:
        blocker = engine.connect()
        blocker_transaction = blocker.begin()
        blocker.exec_driver_sql(
            "LOCK TABLE public.tasks IN SHARE ROW EXCLUSIVE MODE"
        )

    try:
        if failure_case == "nowait":
            with pytest.raises(DBAPIError) as lock_error:
                _upgrade(engine, _RW42)
            assert getattr(lock_error.value.orig, "sqlstate", None) == "55P03"
        else:
            with pytest.raises(RuntimeError):
                _upgrade(engine, _RW42)
        assert _version(engine) == _RW41
        _assert_fk_exists(engine, False)
    finally:
        if blocker_transaction is not None:
            blocker_transaction.rollback()
        if blocker is not None:
            blocker.close()

    if failure_case == "nowait":
        _upgrade(engine, _RW42)
        assert _version(engine) == _RW42


@pytest.mark.parametrize(
    "history_case",
    ["disposition", "triage_task", "request_event"],
)
def test_0022_downgrade_refuses_after_triage_or_disposition_history(
    pr2_migration_database: MigrationDatabase,
    history_case: str,
) -> None:
    engine = pr2_migration_database.engine
    graph = _migration_graph(engine)
    _upgrade(engine, _RW42)

    if history_case == "triage_task":
        _new_triage_task(engine, graph)
    elif history_case == "request_event":
        with engine.begin() as connection:
            connection.exec_driver_sql("SET LOCAL ROLE watch_owner")
            _insert_request_event(connection, graph.task_id)
    else:
        triage_task_id = _new_triage_task(engine, graph)
        with engine.begin() as connection:
            connection.exec_driver_sql("SET LOCAL ROLE watch_owner")
            _insert_disposition(
                connection,
                team_id=graph.team_id,
                signal_id=graph.signal_id,
                task_id=triage_task_id,
            )

    with pytest.raises(RuntimeError):
        _downgrade(engine, _RW41)
    assert _version(engine) == _RW42
    _assert_fk_exists(engine, True)


def test_0022_composite_fk_enforces_all_four_identity_columns(
    pr2_migration_database: MigrationDatabase,
) -> None:
    engine = pr2_migration_database.engine
    graph = _migration_graph(engine)
    _upgrade(engine, _RW42)

    normal_task_id = graph.task_id
    valid_task_id = _new_triage_task(engine, graph)
    other_team_task_id = _new_triage_task(
        engine,
        graph,
        team_id=graph.other_team_id,
        signal_id=graph.signal_id,
    )
    other_signal_task_id = _new_triage_task(
        engine,
        graph,
        signal_id=graph.other_signal_id,
    )

    with engine.connect() as connection:
        transaction = connection.begin()
        try:
            connection.exec_driver_sql(
                "SET LOCAL ROLE watch_owner"
            )
            with pytest.raises(DBAPIError) as wrong_type:
                _insert_disposition(
                    connection,
                    team_id=graph.team_id,
                    signal_id=graph.signal_id,
                    task_id=normal_task_id,
                )
            assert getattr(wrong_type.value.orig, "sqlstate", None) == "23503"
            transaction.rollback()
        except BaseException:
            transaction.rollback()
            raise

    with engine.connect() as connection:
        transaction = connection.begin()
        try:
            connection.exec_driver_sql("SET LOCAL ROLE watch_owner")
            with pytest.raises(DBAPIError) as wrong_team:
                _insert_disposition(
                    connection,
                    team_id=graph.team_id,
                    signal_id=graph.signal_id,
                    task_id=other_team_task_id,
                )
            assert getattr(wrong_team.value.orig, "sqlstate", None) == "23503"
            transaction.rollback()
        except BaseException:
            transaction.rollback()
            raise

    with engine.connect() as connection:
        transaction = connection.begin()
        try:
            connection.exec_driver_sql("SET LOCAL ROLE watch_owner")
            with pytest.raises(DBAPIError) as wrong_signal:
                _insert_disposition(
                    connection,
                    team_id=graph.team_id,
                    signal_id=graph.signal_id,
                    task_id=other_signal_task_id,
                )
            assert getattr(wrong_signal.value.orig, "sqlstate", None) == "23503"
            transaction.rollback()
        except BaseException:
            transaction.rollback()
            raise

    wrong_identity_task_id = uuid4()
    with engine.connect() as connection:
        transaction = connection.begin()
        try:
            connection.exec_driver_sql("SET LOCAL ROLE watch_owner")
            connection.exec_driver_sql(
                "ALTER TABLE public.tasks "
                "DROP CONSTRAINT ck_tasks_triage_identity"
            )
            _insert_task(
                connection,
                task_id=wrong_identity_task_id,
                team_id=graph.team_id,
                task_type="triage_signal",
                signal_id=graph.signal_id,
                identity_version="triage_identity_v2",
            )
            with pytest.raises(DBAPIError) as wrong_identity:
                _insert_disposition(
                    connection,
                    team_id=graph.team_id,
                    signal_id=graph.signal_id,
                    task_id=wrong_identity_task_id,
                )
            assert getattr(wrong_identity.value.orig, "sqlstate", None) == "23503"
            transaction.rollback()
        except BaseException:
            transaction.rollback()
            raise

    disposition_id = uuid4()
    with engine.begin() as connection:
        connection.exec_driver_sql("SET LOCAL ROLE watch_owner")
        disposition_id = _insert_disposition(
            connection,
            team_id=graph.team_id,
            signal_id=graph.signal_id,
            task_id=valid_task_id,
        )
    _assert_sqlstate(
        engine,
        "DELETE FROM public.tasks WHERE id = :task_id",
        {"task_id": valid_task_id},
        "23503",
    )
    _assert_sqlstate(
        engine,
        "UPDATE public.tasks SET signal_id = :other_signal WHERE id = :task_id",
        {"other_signal": graph.other_signal_id, "task_id": valid_task_id},
        "23514",
    )

    with engine.connect() as connection:
        roles = ("watch_runtime", "watch_test_app")
        public_grants = connection.scalar(
            text(
                """
                SELECT count(*)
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
                  AND relation.relname = 'signal_dispositions'
                  AND privilege.grantee = 0
                """
            )
        )
        assert public_grants == 0
        for role_name in roles:
            assert connection.scalar(
                text(
                    "SELECT pg_catalog.has_table_privilege("
                    ":role_name, 'public.signal_dispositions', 'SELECT')"
                ),
                {"role_name": role_name},
            )
            for privilege in ("INSERT", "UPDATE", "DELETE", "TRUNCATE"):
                assert not connection.scalar(
                    text(
                        "SELECT pg_catalog.has_table_privilege("
                        ":role_name, 'public.signal_dispositions', :privilege)"
                    ),
                    {"role_name": role_name, "privilege": privilege},
                )
            assert not connection.scalar(
                text(
                    "SELECT pg_catalog.has_any_column_privilege("
                    ":role_name, 'public.signal_dispositions', 'INSERT')"
                ),
                {"role_name": role_name},
            )
        assert connection.scalar(
            text(
                "SELECT count(*) FROM public.signal_dispositions "
                "WHERE id = :disposition_id"
            ),
            {"disposition_id": disposition_id},
        ) == 1


def test_0023_upgrade_nowait_and_downgrade_remove_guard_objects(
    pr2_migration_database: MigrationDatabase,
) -> None:
    engine = pr2_migration_database.engine
    _upgrade(engine, _RW42)

    blocker = engine.connect()
    blocker_transaction = blocker.begin()
    blocker.exec_driver_sql(
        "LOCK TABLE public.knowledge_chunks IN SHARE MODE"
    )
    try:
        with pytest.raises(DBAPIError) as lock_error:
            _upgrade(engine, _RW43)
        assert getattr(lock_error.value.orig, "sqlstate", None) == "55P03"
        assert _version(engine) == _RW42
        _assert_no_pr2_functions(engine)
        with engine.connect() as probe:
            probe_transaction = probe.begin()
            probe.exec_driver_sql(
                "LOCK TABLE public.signals IN ACCESS SHARE MODE NOWAIT"
            )
            probe_transaction.rollback()
    finally:
        blocker_transaction.rollback()
        blocker.close()

    _upgrade(engine, _RW43)
    assert _version(engine) == _RW43
    with engine.connect() as connection:
        functions = connection.execute(
            text(
                """
                SELECT procedure_row.proname,
                       pg_catalog.pg_get_userbyid(procedure_row.proowner),
                       procedure_row.prosecdef,
                       procedure_row.provolatile,
                       procedure_row.proconfig
                FROM pg_catalog.pg_proc AS procedure_row
                JOIN pg_catalog.pg_namespace AS namespace
                  ON namespace.oid = procedure_row.pronamespace
                WHERE namespace.nspname = 'public'
                  AND procedure_row.proname IN (
                      'lock_rw4_knowledge_chunk_parent_signal',
                      'reject_rw4_knowledge_chunk_truncate'
                  )
                ORDER BY procedure_row.proname
                """
            )
        ).all()
        assert [(row[0], row[1], row[2], row[3]) for row in functions] == [
            ("lock_rw4_knowledge_chunk_parent_signal", "watch_owner", True, "v"),
            ("reject_rw4_knowledge_chunk_truncate", "watch_owner", False, "v"),
        ]
        assert all("search_path=pg_catalog" in row[4] for row in functions)
        trigger_rows = connection.execute(
            text(
                """
                SELECT trigger_row.tgname, trigger_row.tgtype,
                       pg_catalog.pg_get_triggerdef(trigger_row.oid, true)
                FROM pg_catalog.pg_trigger AS trigger_row
                WHERE trigger_row.tgrelid = 'public.knowledge_chunks'::regclass
                  AND NOT trigger_row.tgisinternal
                ORDER BY trigger_row.tgname
                """
            )
        ).all()
        assert [(row[0], row[1]) for row in trigger_rows] == [
            ("trg_knowledge_chunks_rw4_no_truncate", 34),
            ("trg_knowledge_chunks_rw4_parent_signal_lock", 31),
        ]
        assert "BEFORE TRUNCATE" in trigger_rows[0][2]
        assert "FOR EACH STATEMENT" in trigger_rows[0][2]
        assert "EXECUTE FUNCTION" in trigger_rows[0][2]
        assert "reject_rw4_knowledge_chunk_truncate()" in trigger_rows[0][2]
        assert all(
            term in trigger_rows[1][2]
            for term in (
                "BEFORE",
                "INSERT",
                "UPDATE",
                "DELETE",
                "FOR EACH ROW",
                "EXECUTE FUNCTION",
                "lock_rw4_knowledge_chunk_parent_signal()",
            )
        )
        assert connection.scalar(
            text(
                """
                SELECT count(*)
                FROM pg_catalog.pg_proc AS procedure_row
                CROSS JOIN LATERAL pg_catalog.aclexplode(
                    COALESCE(
                        procedure_row.proacl,
                        pg_catalog.acldefault('f', procedure_row.proowner)
                    )
                ) AS privilege
                WHERE procedure_row.oid IN (
                    'public.lock_rw4_knowledge_chunk_parent_signal()'::regprocedure,
                    'public.reject_rw4_knowledge_chunk_truncate()'::regprocedure
                )
                  AND privilege.grantee = 0
                  AND privilege.privilege_type = 'EXECUTE'
                """
            )
        ) == 0

    _downgrade(engine, _RW42)
    assert _version(engine) == _RW42
    _assert_no_pr2_functions(engine)


def _new_signal(
    session_factory: sessionmaker[Session],
    *,
    label: str,
    content: bytes | None = None,
) -> SignalProjection:
    payload = content or f"signal content {label}".encode()
    digest = content_hash(payload)
    signal = Signal(
        id=uuid4(),
        domain=f"guard-{uuid4().hex}.example",
        source_type="test_feed",
        origin_url=f"https://example.test/guard/{label}/{uuid4()}",
        fetched_at=datetime.now(timezone.utc),
        content_hash=digest,
        snapshot_ref=f"snap://sha256/{digest.removeprefix('sha256:')}",
    )
    with session_factory.begin() as session:
        session.add(signal)
    return SignalProjection(signal.id, payload)


def _new_chunk(
    signal_id: UUID,
    *,
    chunk_index: int = 0,
    label: str = "projection",
    chunk_text: str | None = None,
) -> KnowledgeChunk:
    value = chunk_text or f"chunk {label}"
    return KnowledgeChunk(
        id=uuid4(),
        signal_id=signal_id,
        chunk_index=chunk_index,
        chunk_text=value,
        chunk_hash=text_hash(value),
        source_snapshot_ref=f"snap://sha256/{'a' * 64}",
        source_content_hash=f"sha256:{'a' * 64}",
        chunking_version="rw41-pr2-test-v1",
        embedding=[0.1, 0.2],
        embedding_provider="rw41-pr2-test",
        embedding_model="deterministic",
        embedding_revision="v1",
        embedding_configuration="test",
        embedding_dimensions=2,
        embedding_space_key=f"sha256:{'b' * 64}",
    )


def _seed_chunk(
    session_factory: sessionmaker[Session],
    signal_id: UUID,
    *,
    chunk_index: int = 0,
    label: str = "projection",
    chunk_text: str | None = None,
) -> UUID:
    chunk = _new_chunk(
        signal_id,
        chunk_index=chunk_index,
        label=label,
        chunk_text=chunk_text,
    )
    with session_factory.begin() as session:
        session.add(chunk)
    return chunk.id


def _insert_chunk(connection, chunk: KnowledgeChunk) -> None:
    connection.execute(
        text(
            """
            INSERT INTO public.knowledge_chunks (
                id, signal_id, chunk_index, chunk_text, chunk_hash,
                source_snapshot_ref, source_content_hash, chunking_version,
                embedding, embedding_provider, embedding_model,
                embedding_revision, embedding_configuration,
                embedding_dimensions, embedding_space_key
            )
            VALUES (
                :id, :signal_id, :chunk_index, :chunk_text, :chunk_hash,
                :snapshot_ref, :content_hash, :chunking_version,
                CAST(:embedding AS public.vector), :provider, :model,
                :revision, :configuration, :dimensions, :space_key
            )
            """
        ),
        {
            "id": chunk.id,
            "signal_id": chunk.signal_id,
            "chunk_index": chunk.chunk_index,
            "chunk_text": chunk.chunk_text,
            "chunk_hash": chunk.chunk_hash,
            "snapshot_ref": chunk.source_snapshot_ref,
            "content_hash": chunk.source_content_hash,
            "chunking_version": chunk.chunking_version,
            "embedding": "[0.1,0.2]",
            "provider": chunk.embedding_provider,
            "model": chunk.embedding_model,
            "revision": chunk.embedding_revision,
            "configuration": chunk.embedding_configuration,
            "dimensions": chunk.embedding_dimensions,
            "space_key": chunk.embedding_space_key,
        },
    )


def _read_committed_engine(engine: Engine) -> Engine:
    return engine.execution_options(isolation_level="READ COMMITTED")


def _assert_read_committed(connection) -> None:
    assert connection.scalar(text("SHOW transaction_isolation")) == "read committed"


def _wait_until_blocked(engine: Engine, pid: int) -> None:
    deadline = monotonic() + 10
    while monotonic() < deadline:
        with engine.connect() as monitor:
            blockers = monitor.scalar(
                text("SELECT cardinality(pg_catalog.pg_blocking_pids(:pid))"),
                {"pid": pid},
            )
        if blockers:
            return
        sleep(0.01)
    raise AssertionError(f"backend {pid} did not enter a PostgreSQL lock wait")


def _assert_chunk_insert_sqlstate(
    engine: Engine,
    chunk: KnowledgeChunk,
    expected_sqlstate: str,
) -> None:
    with engine.connect() as connection:
        transaction = connection.begin()
        try:
            _insert_chunk(connection, chunk)
        except DBAPIError as error:
            transaction.rollback()
            assert getattr(error.orig, "sqlstate", None) == expected_sqlstate
        else:
            transaction.rollback()
            pytest.fail(
                f"expected SQLSTATE {expected_sqlstate} for KnowledgeChunk insert"
            )


def test_knowledge_chunk_rejects_parent_reassociation_and_missing_signal(
    database_engine: Engine,
    session_factory: sessionmaker[Session],
) -> None:
    projection = _new_signal(session_factory, label="parent-immutable")
    other = _new_signal(session_factory, label="other-parent")
    chunk_id = _seed_chunk(session_factory, projection.signal_id)

    _assert_sqlstate(
        database_engine,
        "UPDATE public.knowledge_chunks SET signal_id = :new_id WHERE id = :id",
        {"new_id": other.signal_id, "id": chunk_id},
        "55000",
    )
    missing_chunk = _new_chunk(uuid4(), label="missing-parent")
    _assert_chunk_insert_sqlstate(database_engine, missing_chunk, "23503")

    with database_engine.connect() as connection:
        assert connection.scalar(
            text(
                "SELECT signal_id FROM public.knowledge_chunks WHERE id = :id"
            ),
            {"id": chunk_id},
        ) == projection.signal_id


@pytest.mark.parametrize(
    "statement",
    [
        "TRUNCATE TABLE public.knowledge_chunks",
        "TRUNCATE TABLE public.knowledge_chunks CASCADE",
    ],
)
def test_knowledge_chunk_truncate_and_cascade_are_rejected(
    database_engine: Engine,
    session_factory: sessionmaker[Session],
    statement: str,
) -> None:
    projection = _new_signal(session_factory, label="truncate-protected")
    _seed_chunk(session_factory, projection.signal_id)
    _assert_sqlstate(database_engine, statement, {}, "55000")
    with database_engine.connect() as connection:
        assert connection.scalar(
            text(
                "SELECT count(*) FROM public.knowledge_chunks "
                "WHERE signal_id = :signal_id"
            ),
            {"signal_id": projection.signal_id},
        ) == 1


def test_knowledge_chunk_roles_have_no_truncate_or_trigger_execute(
    database_engine: Engine,
) -> None:
    with database_engine.connect() as connection:
        public_truncate = connection.execute(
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
        for role_name in ("watch_runtime", "watch_test_app"):
            assert connection.scalar(
                text(
                    """
                    SELECT count(*)
                    FROM pg_catalog.pg_class AS relation
                    JOIN pg_catalog.pg_namespace AS namespace
                      ON namespace.oid = relation.relnamespace
                    WHERE namespace.nspname = 'public'
                      AND relation.relkind IN ('r', 'p', 'f')
                      AND pg_catalog.has_table_privilege(
                          :role_name, relation.oid, 'TRUNCATE'
                      )
                    """
                ),
                {"role_name": role_name},
            ) == 0
            assert not connection.scalar(
                text(
                    """
                    SELECT
                        pg_catalog.has_function_privilege(
                            :role_name,
                            'public.lock_rw4_knowledge_chunk_parent_signal()',
                            'EXECUTE'
                        )
                        OR pg_catalog.has_function_privilege(
                            :role_name,
                            'public.reject_rw4_knowledge_chunk_truncate()',
                            'EXECUTE'
                        )
                    """
                ),
                {"role_name": role_name},
            )
        public_execute = connection.scalar(
            text(
                """
                SELECT count(*)
                FROM pg_catalog.pg_proc AS procedure_row
                CROSS JOIN LATERAL pg_catalog.aclexplode(
                    COALESCE(
                        procedure_row.proacl,
                        pg_catalog.acldefault('f', procedure_row.proowner)
                    )
                ) AS privilege
                WHERE procedure_row.oid IN (
                    'public.lock_rw4_knowledge_chunk_parent_signal()'::regprocedure,
                    'public.reject_rw4_knowledge_chunk_truncate()'::regprocedure
                )
                  AND privilege.grantee = 0
                  AND privilege.privilege_type = 'EXECUTE'
                """
            )
        )
        assert public_execute == 0


def test_parent_signal_delete_cascades_unreferenced_chunks(
    database_engine: Engine,
    session_factory: sessionmaker[Session],
) -> None:
    projection = _new_signal(session_factory, label="cascade-delete")
    _seed_chunk(session_factory, projection.signal_id)
    with database_engine.begin() as connection:
        connection.execute(
            text("DELETE FROM public.signals WHERE id = :signal_id"),
            {"signal_id": projection.signal_id},
        )
    with database_engine.connect() as connection:
        assert connection.scalar(
            text(
                "SELECT count(*) FROM public.knowledge_chunks "
                "WHERE signal_id = :signal_id"
            ),
            {"signal_id": projection.signal_id},
        ) == 0


def _direct_dml_worker(
    engine: Engine,
    operation: str,
    signal_id: UUID,
    chunk_id: UUID,
    started: Queue,
    results: Queue,
) -> None:
    try:
        with _read_committed_engine(engine).connect() as connection:
            transaction = connection.begin()
            _assert_read_committed(connection)
            pid = connection.scalar(text("SELECT pg_backend_pid()"))
            started.put(pid)
            if operation == "insert":
                _insert_chunk(
                    connection,
                    _new_chunk(
                        signal_id,
                        chunk_index=1,
                        label="concurrent-insert",
                    ),
                )
            elif operation == "update":
                connection.execute(
                    text(
                        "UPDATE public.knowledge_chunks "
                        "SET chunk_text = :value, chunk_hash = :hash "
                        "WHERE id = :id"
                    ),
                    {
                        "value": "concurrent update",
                        "hash": text_hash("concurrent update"),
                        "id": chunk_id,
                    },
                )
            else:
                connection.execute(
                    text("DELETE FROM public.knowledge_chunks WHERE id = :id"),
                    {"id": chunk_id},
                )
            transaction.commit()
        results.put(None)
    except BaseException as error:
        results.put(error)


@pytest.mark.parametrize("operation", ["insert", "update", "delete"])
def test_direct_knowledge_chunk_dml_waits_for_signal_share_lock(
    database_engine: Engine,
    session_factory: sessionmaker[Session],
    operation: str,
) -> None:
    projection = _new_signal(session_factory, label=f"direct-{operation}")
    chunk_id = _seed_chunk(session_factory, projection.signal_id)
    reader = _read_committed_engine(database_engine).connect()
    reader_transaction = reader.begin()
    _assert_read_committed(reader)
    reader.execute(
        text("SELECT id FROM public.signals WHERE id = :id FOR SHARE"),
        {"id": projection.signal_id},
    )

    started: Queue = Queue()
    results: Queue = Queue()
    worker = threading.Thread(
        target=_direct_dml_worker,
        args=(
            database_engine,
            operation,
            projection.signal_id,
            chunk_id,
            started,
            results,
        ),
        daemon=True,
    )
    try:
        worker.start()
        backend_pid = started.get(timeout=5)
        _wait_until_blocked(database_engine, backend_pid)
        assert results.empty()
        reader_transaction.commit()
        worker.join(timeout=10)
        assert not worker.is_alive()
        result = results.get(timeout=2)
        if isinstance(result, BaseException):
            raise result
    finally:
        if reader_transaction.is_active:
            reader_transaction.rollback()
        reader.close()
        if worker.is_alive():
            worker.join(timeout=10)


class _FixedSnapshotStore:
    def __init__(self, content: bytes) -> None:
        self._content = content

    def read(self, reference: str) -> bytes:
        return self._content


class _FixedEmbeddingProvider:
    def __init__(self) -> None:
        self._space = EmbeddingSpace(
            provider="rw41-pr2-test",
            model="deterministic",
            revision="v1",
            dimensions=2,
            configuration="rw41-pr2",
        )

    def current_space(self) -> EmbeddingSpace:
        return self._space

    def embed(self, chunks) -> EmbeddingBatch:
        return EmbeddingBatch(
            self._space,
            tuple((0.1, 0.2) for _ in chunks),
        )


def _indexer(
    engine: Engine,
    content: bytes,
    *,
    session_class: type[Session] = Session,
) -> SignalIndexer:
    factory = sessionmaker(
        bind=_read_committed_engine(engine),
        class_=session_class,
        expire_on_commit=False,
    )
    return SignalIndexer(
        factory,
        _FixedSnapshotStore(content),
        _FixedEmbeddingProvider(),
    )


def _start_indexer(
    indexer: SignalIndexer,
    signal_id: UUID,
) -> tuple[threading.Thread, Queue]:
    results: Queue = Queue()

    def run() -> None:
        try:
            results.put(indexer.index_signal(signal_id))
        except BaseException as error:
            results.put(error)

    worker = threading.Thread(target=run, daemon=True)
    worker.start()
    return worker, results


def _observed_indexer(
    engine: Engine,
    content: bytes,
    backend_ids: Queue,
) -> tuple[SignalIndexer, type[Session], Callable[[], None]]:
    class ObservedSession(Session):
        pass

    def observe_lock(orm_state) -> None:
        if getattr(orm_state.statement, "_for_update_arg", None) is not None:
            connection = orm_state.session.connection()
            _assert_read_committed(connection)
            backend_ids.put(
                connection.exec_driver_sql("SELECT pg_backend_pid()").scalar_one()
            )

    event.listen(ObservedSession, "do_orm_execute", observe_lock)
    indexer = _indexer(
        engine,
        content,
        session_class=ObservedSession,
    )

    def remove_listener() -> None:
        event.remove(ObservedSession, "do_orm_execute", observe_lock)

    return indexer, ObservedSession, remove_listener


def test_indexer_signal_for_update_blocks_later_share_reader(
    database_engine: Engine,
    session_factory: sessionmaker[Session],
) -> None:
    content = b"fresh Signal projection for indexer-first lock proof"
    projection = _new_signal(
        session_factory,
        label="indexer-first",
        content=content,
    )
    entered = threading.Event()
    release = threading.Event()

    class PausedSession(Session):
        pass

    def pause_after_flush(session: Session, flush_context) -> None:
        _assert_read_committed(session.connection())
        entered.set()
        if not release.wait(timeout=15):
            raise TimeoutError("indexer test did not release its post-flush pause")

    event.listen(PausedSession, "after_flush", pause_after_flush)
    indexer = _indexer(
        database_engine,
        content,
        session_class=PausedSession,
    )
    worker, indexer_results = _start_indexer(indexer, projection.signal_id)
    reader_started: Queue = Queue()
    reader_results: Queue = Queue()

    def read_share() -> None:
        try:
            with _read_committed_engine(database_engine).connect() as connection:
                transaction = connection.begin()
                _assert_read_committed(connection)
                reader_started.put(
                    connection.scalar(text("SELECT pg_backend_pid()"))
                )
                connection.execute(
                    text(
                        "SELECT id FROM public.signals "
                        "WHERE id = :id FOR SHARE"
                    ),
                    {"id": projection.signal_id},
                )
                count = connection.scalar(
                    text(
                        "SELECT count(*) FROM public.knowledge_chunks "
                        "WHERE signal_id = :id"
                    ),
                    {"id": projection.signal_id},
                )
                transaction.commit()
                reader_results.put(count)
        except BaseException as error:
            reader_results.put(error)

    reader = threading.Thread(target=read_share, daemon=True)
    try:
        assert entered.wait(timeout=10), "SignalIndexer did not flush its rebuild"
        reader.start()
        reader_pid = reader_started.get(timeout=5)
        _wait_until_blocked(database_engine, reader_pid)
        assert reader_results.empty()
        release.set()
        worker.join(timeout=15)
        reader.join(timeout=15)
        assert not worker.is_alive()
        assert not reader.is_alive()
        index_result = indexer_results.get(timeout=2)
        if isinstance(index_result, BaseException):
            raise index_result
        reader_result = reader_results.get(timeout=2)
        if isinstance(reader_result, BaseException):
            raise reader_result
        assert reader_result > 0
        assert index_result.outcome == "indexed"
    finally:
        release.set()
        worker.join(timeout=15)
        reader.join(timeout=15)
        event.remove(PausedSession, "after_flush", pause_after_flush)


def test_receipt_indexer_finalizer_observes_rebuilt_projection_ids(
    database_engine: Engine,
    session_factory: sessionmaker[Session],
) -> None:
    content = b"receipt indexer finalizer observes rebuilt chunks"
    projection = _new_signal(
        session_factory,
        label="receipt-indexer-finalizer",
        content=content,
    )
    old_chunk_id = _seed_chunk(
        session_factory,
        projection.signal_id,
        label="old-receipt-projection",
        chunk_text="stale projection",
    )
    receipt = _read_committed_engine(database_engine).connect()
    receipt_transaction = receipt.begin()
    _assert_read_committed(receipt)
    receipt.execute(
        text("SELECT id FROM public.signals WHERE id = :id FOR SHARE"),
        {"id": projection.signal_id},
    )
    old_ids = set(
        receipt.scalars(
            text(
                "SELECT id FROM public.knowledge_chunks WHERE signal_id = :id"
            ),
            {"id": projection.signal_id},
        ).all()
    )
    assert old_ids == {old_chunk_id}

    backend_ids: Queue = Queue()
    indexer, _, remove_listener = _observed_indexer(
        database_engine,
        content,
        backend_ids,
    )
    worker, results = _start_indexer(indexer, projection.signal_id)
    try:
        backend_pid = backend_ids.get(timeout=8)
        _wait_until_blocked(database_engine, backend_pid)
        assert results.empty()
        receipt_transaction.commit()
        worker.join(timeout=15)
        assert not worker.is_alive()
        result = results.get(timeout=2)
        if isinstance(result, BaseException):
            raise result
        with _read_committed_engine(database_engine).connect() as finalizer:
            finalizer_transaction = finalizer.begin()
            _assert_read_committed(finalizer)
            finalizer.execute(
                text("SELECT id FROM public.signals WHERE id = :id FOR SHARE"),
                {"id": projection.signal_id},
            )
            new_ids = set(
                finalizer.scalars(
                    text(
                        "SELECT id FROM public.knowledge_chunks "
                        "WHERE signal_id = :id"
                    ),
                    {"id": projection.signal_id},
                ).all()
            )
            new_texts = finalizer.scalars(
                text(
                    "SELECT chunk_text FROM public.knowledge_chunks "
                    "WHERE signal_id = :id ORDER BY chunk_index"
                ),
                {"id": projection.signal_id},
            ).all()
            finalizer_transaction.commit()
        assert new_ids
        assert new_ids.isdisjoint(old_ids)
        assert "receipt indexer finalizer observes rebuilt chunks" in " ".join(
            new_texts
        )
    finally:
        if receipt_transaction.is_active:
            receipt_transaction.rollback()
        receipt.close()
        worker.join(timeout=15)
        remove_listener()


def test_finalizer_signal_share_blocks_indexer_for_update(
    database_engine: Engine,
    session_factory: sessionmaker[Session],
) -> None:
    content = b"finalizer first blocks indexer projection replacement"
    projection = _new_signal(
        session_factory,
        label="finalizer-first",
        content=content,
    )
    old_chunk_id = _seed_chunk(
        session_factory,
        projection.signal_id,
        label="old-finalizer-projection",
        chunk_text="old before finalization",
    )

    finalizer = _read_committed_engine(database_engine).connect()
    finalizer_transaction = finalizer.begin()
    _assert_read_committed(finalizer)
    finalizer.execute(
        text("SELECT id FROM public.signals WHERE id = :id FOR SHARE"),
        {"id": projection.signal_id},
    )
    assert finalizer.scalar(
        text(
            "SELECT count(*) FROM public.knowledge_chunks WHERE id = :id"
        ),
        {"id": old_chunk_id},
    ) == 1

    backend_ids: Queue = Queue()
    indexer, _, remove_listener = _observed_indexer(
        database_engine,
        content,
        backend_ids,
    )
    worker, results = _start_indexer(indexer, projection.signal_id)
    try:
        backend_pid = backend_ids.get(timeout=8)
        _wait_until_blocked(database_engine, backend_pid)
        assert results.empty()
        finalizer_transaction.commit()
        worker.join(timeout=15)
        assert not worker.is_alive()
        result = results.get(timeout=2)
        if isinstance(result, BaseException):
            raise result
        with _read_committed_engine(database_engine).connect() as connection:
            rows = connection.execute(
                text(
                    "SELECT id, chunk_text FROM public.knowledge_chunks "
                    "WHERE signal_id = :id ORDER BY chunk_index"
                ),
                {"id": projection.signal_id},
            ).all()
        assert rows
        assert all(row.id != old_chunk_id for row in rows)
        assert "finalizer first blocks indexer" in " ".join(
            row.chunk_text for row in rows
        )
    finally:
        if finalizer_transaction.is_active:
            finalizer_transaction.rollback()
        finalizer.close()
        worker.join(timeout=15)
        remove_listener()
