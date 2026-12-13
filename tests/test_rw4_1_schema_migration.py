"""PostgreSQL integration proof for the forward-only RW4-1 physical cutover."""

from __future__ import annotations

import json
import os
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from uuid import UUID, uuid4

import psycopg
import pytest
from alembic import command
from alembic.config import Config
from psycopg import sql
from sqlalchemy import create_engine, text
from sqlalchemy.engine import URL, Engine, make_url
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session

from core.models import Event, Signal, Task, TeamPolicy


@dataclass(frozen=True)
class RW41Database:
    engine: Engine
    admin_url: URL
    database_name: str
    legacy_event_id: UUID
    bootstrap_task_id: UUID
    bootstrap_payload: dict[str, str]
    app_task_id: UUID
    app_payload: dict[str, str]
    nowait_sqlstate: str


def _alembic_config(connection) -> Config:
    config = Config(str(Path(__file__).resolve().parents[1] / "alembic.ini"))
    config.attributes["connection"] = connection
    return config


def _upgrade(engine: Engine, revision: str) -> None:
    with engine.begin() as connection:
        connection.exec_driver_sql("SET LOCAL ROLE watch_owner")
        command.upgrade(_alembic_config(connection), revision)


def _assert_downgrade_refused(engine: Engine) -> None:
    refused = False
    try:
        with engine.begin() as connection:
            connection.exec_driver_sql("SET LOCAL ROLE watch_owner")
            command.downgrade(_alembic_config(connection), "0020_rw4_task_identity")
    except RuntimeError as error:
        refused = "forward-only" in str(error)
    assert refused, "RW4-1 downgrade must refuse unconditionally"


def _valid_payload(signal: Signal) -> dict[str, str]:
    return {
        "origin_url": signal.origin_url,
        "source_type": signal.source_type,
        "content_hash": signal.content_hash,
        "signal_id": str(signal.id),
        "snapshot_ref": signal.snapshot_ref,
    }


@pytest.fixture(scope="module")
def rw4_1_database():
    configured_admin_url = (
        os.environ.get("DATABASE_ADMIN_URL")
        or os.environ.get("TEST_DATABASE_URL")
    )
    if not configured_admin_url:
        pytest.skip(
            "DATABASE_ADMIN_URL or TEST_DATABASE_URL is required for migration proof"
        )

    admin_url = make_url(configured_admin_url)
    admin_psycopg_url = admin_url.set(drivername="postgresql").render_as_string(
        hide_password=False
    )
    database_name = f"rw4_1_cutover_{uuid4().hex[:12]}"
    created = False
    engine: Engine | None = None

    with psycopg.connect(admin_psycopg_url, autocommit=True) as admin:
        roles = {
            row[0]
            for row in admin.execute(
                """
                SELECT rolname
                FROM pg_catalog.pg_roles
                WHERE rolname IN (
                    'watch_owner', 'watch_migrator', 'watch_runtime',
                    'watch_test_app'
                )
                """
            ).fetchall()
        }
        if not {"watch_owner", "watch_migrator", "watch_runtime"}.issubset(roles):
            pytest.skip("Watch owner, migrator, and runtime roles must be provisioned")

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
                "GRANT CONNECT ON DATABASE {} TO watch_migrator, watch_runtime"
            ).format(sql.Identifier(database_name))
        )
        if "watch_test_app" in roles:
            admin.execute(
                sql.SQL(
                    "GRANT CONNECT ON DATABASE {} TO watch_test_app"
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
                "GRANT USAGE ON SCHEMA public TO watch_migrator, watch_runtime"
            )
            if "watch_test_app" in roles:
                bootstrap.execute(
                    "GRANT USAGE ON SCHEMA public TO watch_test_app"
                )

        engine = create_engine(database_url)
        _upgrade(engine, "0020_rw4_task_identity")

        team_id = uuid4()
        policy_id = uuid4()
        legacy_task_id = uuid4()
        legacy_event_id = uuid4()
        bootstrap_task_id = uuid4()
        bootstrap_signal_id = uuid4()
        app_task_id = uuid4()
        app_signal_id = uuid4()
        domain = "rw4_migration_cutover_test"
        now = datetime.now(timezone.utc)
        with Session(engine) as session, session.begin():
            session.execute(
                text(
                    "INSERT INTO public.teams (id, domain, status) "
                    "VALUES (:id, :domain, :status)"
                ),
                {"id": team_id, "domain": domain, "status": "active"},
            )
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
            session.add_all(
                [
                    Task(
                        id=legacy_task_id,
                        team_id=team_id,
                        task_type="ingest_source",
                        status="pending",
                        policy_version=1,
                        allowed_writes=["Signal"],
                        budget={
                            "max_tool_calls": 0,
                            "max_cost_usd": 0.0,
                            "deadline_seconds": 60,
                        },
                    ),
                    Task(
                        id=bootstrap_task_id,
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
                    ),
                    Task(
                        id=app_task_id,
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
                    ),
                ]
            )
            session.add_all(
                [
                    Signal(
                        id=bootstrap_signal_id,
                        domain=domain,
                        source_type="feed",
                        origin_url=(
                            f"https://example.test/bootstrap/{bootstrap_signal_id}"
                        ),
                        fetched_at=now,
                        content_hash="sha256:" + "a" * 64,
                        snapshot_ref="snap://sha256/" + "a" * 64,
                    ),
                    Signal(
                        id=app_signal_id,
                        domain=domain,
                        source_type="feed",
                        origin_url=f"https://example.test/app/{app_signal_id}",
                        fetched_at=now,
                        content_hash="sha256:" + "b" * 64,
                        snapshot_ref="snap://sha256/" + "b" * 64,
                    ),
                ]
            )
            session.flush()
            bootstrap_signal = session.get(Signal, bootstrap_signal_id)
            app_signal = session.get(Signal, app_signal_id)
            assert bootstrap_signal is not None and app_signal is not None
            bootstrap_payload = _valid_payload(bootstrap_signal)
            app_payload = _valid_payload(app_signal)

        # This deliberately invalid historical Event predates attestation.
        # The cutover must leave its new marker NULL and must not repair it.
        with engine.begin() as connection:
            connection.execute(
                text(
                    """
                    INSERT INTO public.events (id, task_id, type, payload, created_at)
                    VALUES (
                        :id, :task_id, 'signal_ingested',
                        CAST(:payload AS jsonb), :created_at
                    )
                    """
                ),
                {
                    "id": legacy_event_id,
                    "task_id": legacy_task_id,
                    "payload": json.dumps({"legacy_payload": "untouched"}),
                    "created_at": now,
                },
            )

        blocker = engine.connect()
        blocker_transaction = blocker.begin()
        try:
            blocker.exec_driver_sql(
                "LOCK TABLE public.events IN ACCESS EXCLUSIVE MODE"
            )
            with pytest.raises(DBAPIError) as lock_error:
                _upgrade(engine, "0021_rw4_1_signal_disposition_and_guards")
            nowait_sqlstate = getattr(lock_error.value.orig, "sqlstate", None)
        finally:
            blocker_transaction.rollback()
            blocker.close()
        assert nowait_sqlstate == "55P03"

        _upgrade(engine, "0021_rw4_1_signal_disposition_and_guards")

        if "watch_test_app" in roles:
            with engine.begin() as connection:
                connection.exec_driver_sql(
                    "GRANT SELECT ON ALL TABLES IN SCHEMA public TO watch_test_app"
                )
                connection.exec_driver_sql(
                    """
                    GRANT INSERT (id, task_id, type, payload, created_at)
                    ON TABLE public.events TO watch_test_app
                    """
                )

        with engine.connect() as connection:
            legacy_marker = connection.scalar(
                text(
                    "SELECT intake_witness_version FROM public.events "
                    "WHERE id = :event_id"
                ),
                {"event_id": legacy_event_id},
            )
            assert legacy_marker is None
            assert connection.scalar(
                text("SELECT version_num FROM public.alembic_version")
            ) == "0021_rw4_1_signal_disposition_and_guards"

        yield RW41Database(
            engine=engine,
            admin_url=database_url,
            database_name=database_name,
            legacy_event_id=legacy_event_id,
            bootstrap_task_id=bootstrap_task_id,
            bootstrap_payload=bootstrap_payload,
            app_task_id=app_task_id,
            app_payload=app_payload,
            nowait_sqlstate=nowait_sqlstate,
        )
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


def test_rw4_1_upgrade_is_forward_only_and_preserves_legacy_events(
    rw4_1_database: RW41Database,
) -> None:
    assert rw4_1_database.nowait_sqlstate == "55P03"
    with rw4_1_database.engine.connect() as connection:
        marker = connection.scalar(
            text(
                "SELECT intake_witness_version FROM public.events "
                "WHERE id = :event_id"
            ),
            {"event_id": rw4_1_database.legacy_event_id},
        )
        assert marker is None
        assert connection.scalar(
            text("SELECT version_num FROM public.alembic_version")
        ) == "0021_rw4_1_signal_disposition_and_guards"
    _assert_downgrade_refused(rw4_1_database.engine)


def test_event_orm_insert_returns_database_attested_witness(
    rw4_1_database: RW41Database,
) -> None:
    event = Event(
        id=uuid4(),
        task_id=rw4_1_database.bootstrap_task_id,
        type="signal_ingested",
        payload=rw4_1_database.bootstrap_payload,
        created_at=datetime.now(timezone.utc),
    )
    with Session(rw4_1_database.engine) as session, session.begin():
        session.add(event)
        session.flush()
        assert event.intake_witness_version == 1


def test_event_orm_insert_returns_witness_for_watch_test_app(
    rw4_1_database: RW41Database,
) -> None:
    configured_app_url = os.environ.get("WATCH_TEST_APP_DATABASE_URL")
    password = os.environ.get("WATCH_TEST_APP_PASSWORD")
    if not configured_app_url and not password:
        pytest.skip(
            "WATCH_TEST_APP_DATABASE_URL or WATCH_TEST_APP_PASSWORD is required"
        )

    with psycopg.connect(
        rw4_1_database.admin_url.set(drivername="postgresql").render_as_string(
            hide_password=False
        ),
        autocommit=True,
    ) as admin:
        role_exists = admin.execute(
            "SELECT EXISTS (SELECT 1 FROM pg_catalog.pg_roles "
            "WHERE rolname = 'watch_test_app')"
        ).fetchone()[0]
    if not role_exists:
        pytest.skip("watch_test_app role is not provisioned")

    app_url = (
        make_url(configured_app_url).set(database=rw4_1_database.database_name)
        if configured_app_url
        else rw4_1_database.admin_url.set(
            username="watch_test_app",
            password=password,
        )
    )
    app_engine = create_engine(app_url)
    try:
        event = Event(
            id=uuid4(),
            task_id=rw4_1_database.app_task_id,
            type="signal_ingested",
            payload=rw4_1_database.app_payload,
            created_at=datetime.now(timezone.utc),
        )
        with Session(app_engine) as session, session.begin():
            session.add(event)
            session.flush()
            assert event.intake_witness_version == 1
    finally:
        app_engine.dispose()
