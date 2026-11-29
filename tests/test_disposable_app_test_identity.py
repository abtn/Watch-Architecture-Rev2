"""PostgreSQL proof for the bounded non-superuser application test identity."""

from __future__ import annotations

from datetime import datetime, timezone
from uuid import uuid4

import pytest
from sqlalchemy import delete, select, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session, sessionmaker

from core.database_locking import scalar_for_update, scalars_for_update
from core.models import Event, Objective, Team, TeamPolicy, Thread
from tests.test_world_memory import WorldMemoryContext


def test_disposable_application_identity_is_narrow_and_non_superuser(
    application_database_engine,
) -> None:
    with application_database_engine.connect() as connection:
        assert connection.scalar(text("SELECT session_user")) == "watch_test_app"
        assert connection.scalar(text("SELECT current_user")) == "watch_test_app"
        assert connection.scalar(
            text("SELECT rolsuper FROM pg_roles WHERE rolname = current_user")
        ) is False
        assert connection.scalar(
            text(
                "SELECT has_database_privilege("
                "current_user, current_database(), 'CREATE')"
            )
        ) is False
        assert connection.scalar(
            text("SELECT has_schema_privilege(current_user, 'public', 'CREATE')")
        ) is False

        tables = connection.scalars(
            text(
                "SELECT tablename FROM pg_tables "
                "WHERE schemaname = 'public' ORDER BY tablename"
            )
        ).all()
        for table in tables:
            for privilege in ("INSERT", "UPDATE", "DELETE", "TRUNCATE"):
                assert connection.scalar(
                    text(
                        "SELECT has_table_privilege(current_user, :table, :privilege)"
                    ),
                    {"table": f"public.{table}", "privilege": privilege},
                ) is False

        for table in ("teams", "team_policies", "threads", "objectives", "events"):
            assert connection.scalar(
                text("SELECT has_table_privilege(current_user, :table, 'SELECT')"),
                {"table": f"public.{table}"},
            )
            assert connection.scalar(
                text(
                    "SELECT has_any_column_privilege(current_user, :table, 'UPDATE')"
                ),
                {"table": f"public.{table}"},
            ) is False
            assert connection.scalar(
                text("SELECT has_table_privilege(current_user, :table, 'INSERT')"),
                {"table": f"public.{table}"},
            ) is False

        for table in ("tasks", "plans", "hypotheses"):
            assert connection.scalar(
                text(
                    "SELECT has_any_column_privilege(current_user, :table, 'UPDATE')"
                ),
                {"table": f"public.{table}"},
            )
            assert connection.scalar(
                text("SELECT has_table_privilege(current_user, :table, 'UPDATE')"),
                {"table": f"public.{table}"},
            ) is False
            assert connection.scalar(
                text("SELECT has_table_privilege(current_user, :table, 'INSERT')"),
                {"table": f"public.{table}"},
            ) is False
        assert connection.scalar(
            text(
                "SELECT has_column_privilege("
                "current_user, 'public.tasks', 'status', 'UPDATE')"
            )
        )
        assert connection.scalar(
            text(
                "SELECT has_column_privilege("
                "current_user, 'public.tasks', 'id', 'UPDATE')"
            )
        ) is False
        for column in ("signal_id", "identity_version"):
            assert connection.scalar(
                text(
                    "SELECT has_column_privilege("
                    "current_user, 'public.tasks', :column, 'INSERT')"
                ),
                {"column": column},
            ) is False
        assert connection.scalar(
            text(
                "SELECT has_column_privilege("
                "current_user, 'public.tasks', 'id', 'INSERT')"
            )
        )
        assert connection.scalar(
            text(
                "SELECT has_column_privilege("
                "current_user, 'public.plans', 'status', 'UPDATE')"
            )
        )
        assert connection.scalar(
            text(
                "SELECT has_column_privilege("
                "current_user, 'public.hypotheses', 'status', 'UPDATE')"
            )
        )
        assert connection.scalar(
            text(
                "SELECT has_column_privilege("
                "current_user, 'public.plans', 'id', 'UPDATE')"
            )
        ) is False
        assert connection.scalar(
            text(
                "SELECT has_column_privilege("
                "current_user, 'public.hypotheses', 'id', 'UPDATE')"
            )
        ) is False
        assert connection.scalar(
            text(
                "SELECT has_table_privilege("
                "current_user, 'public.confidence_changes', 'INSERT')"
            )
        ) is False

        assert connection.scalar(
            text(
                "SELECT has_function_privilege("
                "current_user, 'watch_test_locks.lock_team(uuid,boolean)', 'EXECUTE')"
            )
        )
        assert connection.scalar(
            text(
                "SELECT has_schema_privilege("
                "current_user, 'watch_test_locks', 'CREATE')"
            )
        ) is False

        functions = connection.execute(
            text(
                """
                SELECT procedure.proname,
                       procedure.prosecdef,
                       pg_get_userbyid(procedure.proowner) AS owner,
                       procedure.proconfig,
                       EXISTS (
                           SELECT 1
                           FROM aclexplode(
                               COALESCE(
                                   procedure.proacl,
                                   acldefault('f', procedure.proowner)
                               )
                           ) AS acl
                           WHERE acl.grantee = 0
                             AND acl.privilege_type = 'EXECUTE'
                       ) AS public_execute
                FROM pg_proc AS procedure
                JOIN pg_namespace AS namespace
                  ON namespace.oid = procedure.pronamespace
                WHERE namespace.nspname = 'watch_test_locks'
                ORDER BY procedure.proname
                """
            )
        ).mappings().all()
        assert len(functions) == 6
        for function in functions:
            assert function["prosecdef"] is True
            assert function["owner"] == "watch_owner"
            assert function["proconfig"] is not None
            assert any(
                setting == "search_path=pg_catalog, public"
                for setting in function["proconfig"]
            )
            assert function["public_execute"] is False
            assert connection.scalar(
                text(
                    "SELECT has_function_privilege("
                    "current_user, :function, 'EXECUTE')"
                ),
                {
                    "function": (
                        f"watch_test_locks.{function['proname']}("
                        + {
                            "lock_team": "uuid,boolean",
                            "lock_team_policy": "uuid,integer,boolean",
                            "lock_team_policies": "uuid",
                            "lock_thread": "uuid,uuid",
                            "lock_objective": "uuid,boolean",
                            "lock_event": "uuid,boolean",
                        }[function["proname"]]
                        + ")"
                    )
                },
            )
        assert connection.scalar(
            text(
                "SELECT pg_get_userbyid(nspowner) = 'watch_owner' "
                "FROM pg_namespace WHERE nspname = 'watch_test_locks'"
            )
        )

        with pytest.raises(DBAPIError):
            connection.execute(
                text("SELECT * FROM public.teams WHERE false FOR UPDATE")
            )
        connection.rollback()


def test_disposable_lock_helpers_preserve_row_lock_lifetime(
    session_factory: sessionmaker[Session],
    application_session_factory: sessionmaker[Session],
    world_memory_context: WorldMemoryContext,
) -> None:
    objective_id = uuid4()
    event_id = uuid4()
    with session_factory.begin() as admin:
        admin.add(
            Objective(
                id=objective_id,
                team_id=world_memory_context.team_id,
                statement="Lock helper verification",
                status="active",
            )
        )
        admin.add(
            Event(
                id=event_id,
                task_id=world_memory_context.source_task_id,
                type="lock_helper_test",
                payload={},
                created_at=datetime.now(timezone.utc),
            )
        )

    try:
        with application_session_factory.begin() as app:
            assert app.scalar(text("SELECT current_user")) == "watch_test_app"

            team = scalar_for_update(
                app,
                select(Team).where(Team.id == world_memory_context.team_id),
                model=Team,
                test_lock_sql=(
                    "SELECT * FROM watch_test_locks.lock_team(:id, true)"
                ),
                params={"id": world_memory_context.team_id},
            )
            shared_team = scalar_for_update(
                app,
                select(Team).where(Team.id == world_memory_context.team_id),
                model=Team,
                read=True,
                test_lock_sql=(
                    "SELECT * FROM watch_test_locks.lock_team(:id, false)"
                ),
                params={"id": world_memory_context.team_id},
            )
            policy = scalar_for_update(
                app,
                select(TeamPolicy).where(
                    TeamPolicy.team_id == world_memory_context.team_id,
                    TeamPolicy.version == 1,
                ),
                model=TeamPolicy,
                read=True,
                test_lock_sql=(
                    "SELECT * FROM watch_test_locks.lock_team_policy("
                    ":team_id, :version, false)"
                ),
                params={"team_id": world_memory_context.team_id, "version": 1},
            )
            latest_policy = scalar_for_update(
                app,
                select(TeamPolicy)
                .where(TeamPolicy.team_id == world_memory_context.team_id)
                .order_by(TeamPolicy.version.desc())
                .limit(1),
                model=TeamPolicy,
                read=True,
                test_lock_sql=(
                    "SELECT * FROM watch_test_locks.lock_team_policy("
                    ":team_id, NULL, true)"
                ),
                params={"team_id": world_memory_context.team_id},
            )
            all_policies = list(
                scalars_for_update(
                    app,
                    select(TeamPolicy)
                    .where(TeamPolicy.team_id == world_memory_context.team_id)
                    .order_by(TeamPolicy.id),
                    model=TeamPolicy,
                    read=True,
                    test_lock_sql=(
                        "SELECT * FROM watch_test_locks.lock_team_policies(:team_id)"
                    ),
                    params={"team_id": world_memory_context.team_id},
                )
            )
            thread = scalar_for_update(
                app,
                select(Thread).where(
                    Thread.id == world_memory_context.thread_id,
                    Thread.team_id == world_memory_context.team_id,
                ),
                model=Thread,
                test_lock_sql=(
                    "SELECT * FROM watch_test_locks.lock_thread(:id, :team_id)"
                ),
                params={
                    "id": world_memory_context.thread_id,
                    "team_id": world_memory_context.team_id,
                },
            )
            objective = scalar_for_update(
                app,
                select(Objective).where(Objective.id == objective_id),
                model=Objective,
                test_lock_sql=(
                    "SELECT * FROM watch_test_locks.lock_objective(:id, true)"
                ),
                params={"id": objective_id},
            )
            shared_objective = scalar_for_update(
                app,
                select(Objective).where(Objective.id == objective_id),
                model=Objective,
                read=True,
                test_lock_sql=(
                    "SELECT * FROM watch_test_locks.lock_objective(:id, false)"
                ),
                params={"id": objective_id},
            )
            event = scalar_for_update(
                app,
                select(Event).where(Event.id == event_id),
                model=Event,
                test_lock_sql=(
                    "SELECT * FROM watch_test_locks.lock_event(:id, true)"
                ),
                params={"id": event_id},
            )

            assert team is not None
            assert shared_team is not None
            assert policy is not None
            assert latest_policy is not None
            assert len(all_policies) == 1
            assert thread is not None
            assert objective is not None
            assert shared_objective is not None
            assert event is not None

            with session_factory() as competing:
                with pytest.raises(DBAPIError):
                    competing.execute(
                        select(Team)
                        .where(Team.id == world_memory_context.team_id)
                        .with_for_update(nowait=True)
                    )
                competing.rollback()

        with session_factory() as after_commit:
            assert after_commit.scalar(
                select(Team)
                .where(Team.id == world_memory_context.team_id)
                .with_for_update(nowait=True)
            ) is not None
    finally:
        with session_factory.begin() as admin:
            admin.execute(delete(Event).where(Event.id == event_id))
            admin.execute(delete(Objective).where(Objective.id == objective_id))
