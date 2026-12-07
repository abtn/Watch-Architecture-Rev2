"""PostgreSQL proof for the bounded non-superuser application test identity."""

from __future__ import annotations

import time
from dataclasses import dataclass
from datetime import datetime, timezone
from queue import Queue
from threading import Event as ThreadEvent
from threading import Thread as WorkerThread
from typing import Iterator
from uuid import UUID, uuid4

import pytest
from sqlalchemy import delete, select, text, update
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session, sessionmaker

from core.database_locking import (
    CanonicalLockCoordinator,
    LockAcquisitionError,
    LockOrderViolation,
    RowLockMode,
    require_locked_task,
    scalar_for_update,
    scalar_with_lock,
    scalars_for_update,
    scalars_with_lock,
)
from core.models import Event, Hypothesis, Objective, Task, Team, TeamPolicy, Thread
from scripts.provision_disposable_test_app import validate_disposable_target


@dataclass(frozen=True)
class LockTestContext:
    team_id: UUID
    source_task_id: UUID
    thread_id: UUID
    thread_ids: tuple[UUID, ...]
    hypothesis_ids: tuple[UUID, ...]
    hypothesis_thread_ids: tuple[UUID, ...]


@pytest.fixture
def lock_test_context(
    session_factory: sessionmaker[Session],
) -> Iterator[LockTestContext]:
    team_id, policy_id, task_id = (uuid4() for _ in range(3))
    thread_ids = tuple(uuid4() for _ in range(3))
    hypothesis_ids = tuple(uuid4() for _ in range(4))
    hypothesis_thread_ids = tuple(thread_ids[index % 3] for index in range(4))
    now = datetime.now(timezone.utc)
    context = LockTestContext(
        team_id,
        task_id,
        thread_ids[0],
        thread_ids,
        hypothesis_ids,
        hypothesis_thread_ids,
    )
    with session_factory.begin() as admin:
        admin.add(Team(id=team_id, domain="lock_helper_test", status="active"))
        admin.flush()
        admin.add(
            TeamPolicy(id=policy_id, team_id=team_id, version=1, rules={})
        )
        admin.flush()
        admin.add(
            Task(
                id=task_id,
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
        admin.add_all(
            [
                Thread(
                    id=thread_id,
                    team_id=team_id,
                    domain="lock_helper_test",
                    title=f"Lock helper verification {index}",
                    status="active",
                )
                for index, thread_id in enumerate(thread_ids)
            ]
        )
        admin.flush()
        admin.add_all(
            [
                Hypothesis(
                    id=hypothesis_id,
                    team_id=team_id,
                    thread_id=thread_id,
                    statement=f"Lock helper hypothesis {index}",
                )
                for index, (hypothesis_id, thread_id) in enumerate(
                    zip(hypothesis_ids, hypothesis_thread_ids, strict=True)
                )
            ]
        )
    try:
        yield context
    finally:
        with session_factory.begin() as admin:
            admin.execute(delete(Event).where(Event.task_id == task_id))
            admin.execute(
                delete(Hypothesis).where(Hypothesis.id.in_(hypothesis_ids))
            )
            admin.execute(delete(Thread).where(Thread.id.in_(thread_ids)))
            admin.execute(delete(Task).where(Task.id == task_id))
            admin.execute(delete(TeamPolicy).where(TeamPolicy.id == policy_id))
            admin.execute(delete(Team).where(Team.id == team_id))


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
        for column in (
            "id",
            "team_id",
            "task_type",
            "signal_id",
            "identity_version",
            "status",
            "attempt_count",
            "policy_version",
            "objective_id",
            "plan_id",
            "plan_action_id",
            "allowed_writes",
            "budget",
            "completed_at",
            "max_attempts",
        ):
            assert connection.scalar(
                text(
                    "SELECT has_column_privilege("
                    "current_user, 'public.tasks', :column, 'INSERT')"
                ),
                {"column": column},
            ), f"watch_test_app lacks tasks.{column} INSERT privilege"
        expected_plan_insert_columns = {
            "id",
            "team_id",
            "objective_id",
            "created_by_task_id",
            "accepted_event_id",
            "proposal_hash",
            "assessment_basis",
            "assessment_created_at",
            "budget",
            "completion_condition",
            "status",
            "stopped_reason",
            "successor_plan_id",
        }
        plan_columns = connection.scalars(
            text(
                "SELECT column_name FROM information_schema.columns "
                "WHERE table_schema = 'public' AND table_name = 'plans'"
            )
        ).all()
        actual_plan_insert_columns = {
            column
            for column in plan_columns
            if connection.scalar(
                text(
                    "SELECT has_column_privilege("
                    "current_user, 'public.plans', :column, 'INSERT')"
                ),
                {"column": column},
            )
        }
        assert actual_plan_insert_columns == expected_plan_insert_columns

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
        assert len(functions) == 7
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
                            "lock_team_mode": "uuid,text",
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
    lock_test_context: LockTestContext,
) -> None:
    objective_id = uuid4()
    event_id = uuid4()
    with session_factory.begin() as admin:
        admin.add(
            Objective(
                id=objective_id,
                team_id=lock_test_context.team_id,
                statement="Lock helper verification",
                status="active",
            )
        )
        admin.add(
            Event(
                id=event_id,
                task_id=lock_test_context.source_task_id,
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
                select(Team).where(Team.id == lock_test_context.team_id),
                model=Team,
                test_lock_sql=(
                    "SELECT * FROM watch_test_locks.lock_team(:id, true)"
                ),
                params={"id": lock_test_context.team_id},
            )
            shared_team = scalar_for_update(
                app,
                select(Team).where(Team.id == lock_test_context.team_id),
                model=Team,
                read=True,
                test_lock_sql=(
                    "SELECT * FROM watch_test_locks.lock_team(:id, false)"
                ),
                params={"id": lock_test_context.team_id},
            )
            policy = scalar_for_update(
                app,
                select(TeamPolicy).where(
                    TeamPolicy.team_id == lock_test_context.team_id,
                    TeamPolicy.version == 1,
                ),
                model=TeamPolicy,
                read=True,
                test_lock_sql=(
                    "SELECT * FROM watch_test_locks.lock_team_policy("
                    ":team_id, :version, false)"
                ),
                params={"team_id": lock_test_context.team_id, "version": 1},
            )
            latest_policy = scalar_for_update(
                app,
                select(TeamPolicy)
                .where(TeamPolicy.team_id == lock_test_context.team_id)
                .order_by(TeamPolicy.version.desc())
                .limit(1),
                model=TeamPolicy,
                read=True,
                test_lock_sql=(
                    "SELECT * FROM watch_test_locks.lock_team_policy("
                    ":team_id, :version, true)"
                ),
                params={"team_id": lock_test_context.team_id, "version": 0},
            )
            all_policies = list(
                scalars_for_update(
                    app,
                    select(TeamPolicy)
                    .where(TeamPolicy.team_id == lock_test_context.team_id)
                    .order_by(TeamPolicy.id),
                    model=TeamPolicy,
                    read=True,
                    test_lock_sql=(
                        "SELECT * FROM watch_test_locks.lock_team_policies(:team_id)"
                    ),
                    params={"team_id": lock_test_context.team_id},
                )
            )
            thread = scalar_for_update(
                app,
                select(Thread).where(
                    Thread.id == lock_test_context.thread_id,
                    Thread.team_id == lock_test_context.team_id,
                ),
                model=Thread,
                test_lock_sql=(
                    "SELECT * FROM watch_test_locks.lock_thread(:id, :team_id)"
                ),
                params={
                    "id": lock_test_context.thread_id,
                    "team_id": lock_test_context.team_id,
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
                        .where(Team.id == lock_test_context.team_id)
                        .with_for_update(nowait=True)
                    )
                competing.rollback()

            with session_factory() as competing:
                with pytest.raises(DBAPIError):
                    competing.execute(
                        select(TeamPolicy)
                        .where(
                            TeamPolicy.team_id == lock_test_context.team_id,
                            TeamPolicy.version == 1,
                        )
                        .with_for_update(nowait=True)
                    )
                competing.rollback()

        with session_factory() as after_commit:
            assert after_commit.scalar(
                select(Team)
                .where(Team.id == lock_test_context.team_id)
                .with_for_update(nowait=True)
            ) is not None
    finally:
        with session_factory.begin() as admin:
            admin.execute(delete(Event).where(Event.id == event_id))
            admin.execute(delete(Objective).where(Objective.id == objective_id))


@pytest.mark.parametrize("use_test_helper", [False, True])
@pytest.mark.parametrize("held_mode", list(RowLockMode))
@pytest.mark.parametrize("probe_mode", list(RowLockMode))
def test_scalar_with_lock_maps_all_postgres_row_lock_modes(
    session_factory: sessionmaker[Session],
    application_session_factory: sessionmaker[Session],
    lock_test_context: LockTestContext,
    use_test_helper: bool,
    held_mode: RowLockMode,
    probe_mode: RowLockMode,
) -> None:
    """Both execution paths preserve PostgreSQL's complete row-lock matrix."""
    conflicts = {
        RowLockMode.UPDATE: set(RowLockMode),
        RowLockMode.NO_KEY_UPDATE: {
            RowLockMode.UPDATE,
            RowLockMode.NO_KEY_UPDATE,
            RowLockMode.SHARE,
        },
        RowLockMode.SHARE: {
            RowLockMode.UPDATE,
            RowLockMode.NO_KEY_UPDATE,
        },
        RowLockMode.KEY_SHARE: {RowLockMode.UPDATE},
    }
    probe_options = {
        RowLockMode.UPDATE: {"read": False, "key_share": False},
        RowLockMode.NO_KEY_UPDATE: {"read": False, "key_share": True},
        RowLockMode.SHARE: {"read": True, "key_share": False},
        RowLockMode.KEY_SHARE: {"read": True, "key_share": True},
    }
    owner_factory = (
        application_session_factory if use_test_helper else session_factory
    )
    with owner_factory.begin() as owner:
        statement = select(Team).where(Team.id == lock_test_context.team_id)
        if use_test_helper:
            locked = scalar_with_lock(
                owner,
                statement,
                model=Team,
                lock_mode=held_mode,
                test_lock_sql=(
                    "SELECT * FROM watch_test_locks.lock_team_mode(:id, :lock_mode)"
                ),
                params={
                    "id": lock_test_context.team_id,
                    "lock_mode": held_mode.value,
                },
            )
        else:
            locked = scalar_with_lock(
                owner, statement, model=Team, lock_mode=held_mode
            )
        assert locked is not None

        with session_factory() as competing:
            statement = (
                select(Team)
                .where(Team.id == lock_test_context.team_id)
                .with_for_update(nowait=True, **probe_options[probe_mode])
            )
            if probe_mode in conflicts[held_mode]:
                with pytest.raises(DBAPIError):
                    competing.scalar(statement)
                competing.rollback()
            else:
                assert competing.scalar(statement) is not None
                competing.rollback()


def _wait_until_blocked(
    session_factory: sessionmaker[Session], backend_pid: int
) -> None:
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        with session_factory() as observer:
            blocked = observer.scalar(
                text(
                    "SELECT cardinality(pg_blocking_pids(:pid)) > 0"
                ),
                {"pid": backend_pid},
            )
        if blocked:
            return
        time.sleep(0.01)
    pytest.fail(f"backend {backend_pid} did not block on the expected row lock")


@pytest.mark.parametrize("use_test_helper", [False, True])
def test_scalar_with_lock_refreshes_preloaded_thread_after_lock_wait(
    session_factory: sessionmaker[Session],
    application_session_factory: sessionmaker[Session],
    lock_test_context: LockTestContext,
    use_test_helper: bool,
) -> None:
    """A waiter sees the committed Thread state after its lock is granted."""
    owner_factory = (
        application_session_factory if use_test_helper else session_factory
    )
    waiter_started = ThreadEvent()
    waiter_pid: Queue[int] = Queue()
    waiter_result: Queue[object] = Queue()

    with session_factory() as blocker:
        blocker.execute(
            select(Thread)
            .where(Thread.id == lock_test_context.thread_id)
            .with_for_update()
        )
        blocker.execute(
            update(Thread)
            .where(Thread.id == lock_test_context.thread_id)
            .values(status="resolved")
        )

        def wait_for_thread_lock() -> None:
            try:
                with owner_factory() as owner:
                    stale = owner.get(Thread, lock_test_context.thread_id)
                    assert stale is not None
                    assert stale.status == "active"
                    backend_pid = owner.scalar(text("SELECT pg_backend_pid()"))
                    assert backend_pid is not None
                    waiter_pid.put(backend_pid)
                    waiter_started.set()

                    statement = select(Thread).where(
                        Thread.id == lock_test_context.thread_id,
                        Thread.team_id == lock_test_context.team_id,
                    )
                    if use_test_helper:
                        locked = scalar_with_lock(
                            owner,
                            statement,
                            model=Thread,
                            lock_mode=RowLockMode.UPDATE,
                            test_lock_sql=(
                                "SELECT * FROM watch_test_locks.lock_thread("
                                ":id, :team_id)"
                            ),
                            params={
                                "id": lock_test_context.thread_id,
                                "team_id": lock_test_context.team_id,
                            },
                        )
                    else:
                        locked = scalar_with_lock(
                            owner,
                            statement,
                            model=Thread,
                            lock_mode=RowLockMode.UPDATE,
                        )
                    assert locked is not None
                    waiter_result.put((locked.status, locked is stale))
            except BaseException as error:
                waiter_result.put(error)

        worker = WorkerThread(target=wait_for_thread_lock)
        worker.start()
        assert waiter_started.wait(5), "waiter did not start"
        _wait_until_blocked(session_factory, waiter_pid.get(timeout=1))
        blocker.commit()

    worker.join(timeout=5)
    assert not worker.is_alive(), "row-lock waiter did not finish"
    result = waiter_result.get(timeout=1)
    if isinstance(result, BaseException):
        raise result
    assert result == ("resolved", True)

    with session_factory.begin() as admin:
        admin.execute(
            update(Thread)
            .where(Thread.id == lock_test_context.thread_id)
            .values(status="active")
        )


@pytest.mark.parametrize("use_test_helper", [False, True])
def test_scalars_with_lock_loads_locked_policy_set(
    session_factory: sessionmaker[Session],
    application_session_factory: sessionmaker[Session],
    lock_test_context: LockTestContext,
    use_test_helper: bool,
) -> None:
    owner_factory = (
        application_session_factory if use_test_helper else session_factory
    )
    with owner_factory.begin() as owner:
        statement = (
            select(TeamPolicy)
            .where(TeamPolicy.team_id == lock_test_context.team_id)
            .order_by(TeamPolicy.id)
        )
        if use_test_helper:
            policies = list(
                scalars_with_lock(
                    owner,
                    statement,
                    model=TeamPolicy,
                    lock_mode=RowLockMode.SHARE,
                    test_lock_sql=(
                        "SELECT * FROM watch_test_locks.lock_team_policies(:team_id)"
                    ),
                    params={"team_id": lock_test_context.team_id},
                )
            )
        else:
            policies = list(
                scalars_with_lock(
                    owner, statement, model=TeamPolicy, lock_mode=RowLockMode.SHARE
                )
            )
        assert len(policies) == 1
        assert policies[0].team_id == lock_test_context.team_id


@pytest.mark.parametrize(
    ("admin_url", "app_url", "opt_in"),
    [
        (
            "postgresql+psycopg://admin:secret@localhost:5432/watch_local_disposable",
            "postgresql+psycopg://watch_test_app:secret@localhost:5432/watch_local_disposable",
            "",
        ),
        (
            "postgresql+psycopg://admin:secret@localhost:5432/customer_prod",
            "postgresql+psycopg://watch_test_app:secret@localhost:5432/customer_prod",
            "1",
        ),
        (
            "postgresql+psycopg://admin:secret@localhost:5432/watch",
            "postgresql+psycopg://watch_test_app:secret@localhost:5432/watch",
            "1",
        ),
        (
            "postgresql+psycopg://admin:secret@localhost:5432/watch_ci",
            "postgresql+psycopg://other:secret@localhost:5432/watch_ci",
            "1",
        ),
        (
            "postgresql+psycopg://admin:secret@localhost:5432/watch_ci",
            "postgresql+psycopg://watch_test_app:secret@otherhost:5432/watch_ci",
            "1",
        ),
        (
            "postgresql+psycopg://admin:secret@localhost:5432/watch_ci",
            "postgresql+psycopg://watch_test_app:secret@localhost:5432/watch_local_disposable",
            "1",
        ),
    ],
)
def test_disposable_grant_target_rejects_unapproved_targets(
    admin_url: str, app_url: str, opt_in: str
) -> None:
    with pytest.raises(ValueError):
        validate_disposable_target(admin_url, app_url, opt_in)


def test_disposable_grant_target_accepts_only_runner_marked_ci_database() -> None:
    validate_disposable_target(
        "postgresql+psycopg://admin:secret@localhost:5432/watch_ci",
        "postgresql+psycopg://watch_test_app:secret@localhost:5432/watch_ci",
        "1",
    )


def test_grant_script_refuses_unmarked_target_before_connect(
    monkeypatch, capsys
) -> None:
    from scripts import provision_disposable_test_app as provisioner

    monkeypatch.setenv(
        "DATABASE_ADMIN_URL",
        "postgresql+psycopg://admin:secret@localhost:5432/customer_prod",
    )
    monkeypatch.setenv(
        "WATCH_TEST_APP_DATABASE_URL",
        "postgresql+psycopg://watch_test_app:secret@localhost:5432/customer_prod",
    )
    monkeypatch.delenv("WATCH_DISPOSABLE_TEST_DB", raising=False)

    def unexpected_connect(*args, **kwargs):
        raise AssertionError("database connection must not be attempted")

    monkeypatch.setattr(provisioner.psycopg, "connect", unexpected_connect)
    assert provisioner.main() == 2
    assert "WATCH_DISPOSABLE_TEST_DB=1" in capsys.readouterr().err
