"""Pre-R8 admission checks for linked Plans and Objectives."""

from concurrent.futures import ThreadPoolExecutor
from threading import Event as ThreadEvent
from threading import get_ident
from typing import Any
from uuid import UUID, uuid4

import pytest
from sqlalchemy import Engine, func, select
from sqlalchemy import event as sa_event
from sqlalchemy.orm import Session, sessionmaker

from core.models import Event, Objective, Plan, PlanAction, Task, Team, TeamPolicy
from core.objectives import ObjectiveService
from core.plans import PlanService
from core.snapshot_store import SnapshotStore
from core.state_assessment import StateAssessmentBuilder
from core.strategy import StrategyService
from core.strategy_proposal import FakeStrategyWorker, StrategyContext
from core.task_runtime import TaskNotEligible, TaskRuntime

pytestmark = pytest.mark.isolated_db

_BUDGET = {
    "max_tool_calls": 0,
    "max_cost_usd": 0.0,
    "deadline_seconds": 60,
}


@pytest.fixture
def plan_case(session_factory: sessionmaker[Session]) -> dict[str, UUID]:
    team_id, objective_id, strategy_id, create_plan_id = (uuid4() for _ in range(4))
    origin_url = f"https://example.test/pre-r8/{uuid4()}"
    with session_factory.begin() as session:
        session.add(Team(id=team_id, domain="pre_r8_test", status="active"))
        session.flush()
        session.add(
            TeamPolicy(
                id=uuid4(),
                team_id=team_id,
                version=1,
                rules={
                    "sources": [
                        {"origin_url": origin_url, "source_type": "feed"}
                    ]
                },
            )
        )
        session.add(
            Objective(
                id=objective_id,
                team_id=team_id,
                statement="Gather a configured source",
                status="active",
            )
        )
        session.flush()
        session.add_all(
            [
                Task(
                    id=strategy_id,
                    team_id=team_id,
                    objective_id=objective_id,
                    task_type="propose_strategy",
                    status="running",
                    attempt_count=0,
                    policy_version=1,
                    allowed_writes=[],
                    budget={**_BUDGET, "max_cost_usd": 0.05},
                    completed_at=None,
                    max_attempts=3,
                ),
                Task(
                    id=create_plan_id,
                    team_id=team_id,
                    objective_id=objective_id,
                    task_type="create_plan",
                    status="running",
                    attempt_count=0,
                    policy_version=1,
                    allowed_writes=["Plan"],
                    budget=dict(_BUDGET),
                    completed_at=None,
                    max_attempts=3,
                ),
            ]
        )

    context = StrategyContext(
        str(strategy_id),
        StateAssessmentBuilder(session_factory).build(objective_id),
    )
    proposal = FakeStrategyWorker().propose(context)
    accepted = StrategyService(session_factory).submit(
        strategy_id, proposal, context.assessment
    )
    assert accepted.accepted
    with session_factory() as session:
        accepted_event = session.get(Event, accepted.event_id)
        assert accepted_event is not None
        request = {
            "task_id": create_plan_id,
            "accepted_event_id": accepted.event_id,
            "proposal_hash": accepted_event.payload["proposal_hash"],
            "objective_id": objective_id,
            "team_id": team_id,
        }

    created = PlanService(session_factory).create(**request)
    with session_factory() as session:
        plan = session.get(Plan, created.plan_id)
        tasks = list(
            session.scalars(select(Task).where(Task.plan_id == created.plan_id))
        )
        assert plan is not None
        assert len(tasks) == 1
        assert tasks[0].plan_action_id is not None
        return {
            "team_id": team_id,
            "objective_id": objective_id,
            "plan_id": created.plan_id,
            "ingest_task_id": tasks[0].id,
            "action_id": tasks[0].plan_action_id,
        }


def _add_task(
    session_factory: sessionmaker[Session],
    case: dict[str, UUID],
    task_type: str,
    *,
    status: str = "pending",
    objective_id: UUID | None = None,
    plan_id: UUID | None = None,
    plan_action_id: UUID | None = None,
    allowed_writes: list[str] | None = None,
) -> UUID:
    task_id = uuid4()
    with session_factory.begin() as session:
        session.add(
            Task(
                id=task_id,
                team_id=case["team_id"],
                objective_id=objective_id,
                plan_id=plan_id,
                plan_action_id=plan_action_id,
                task_type=task_type,
                status=status,
                attempt_count=0,
                policy_version=1,
                allowed_writes=list(allowed_writes or ["Signal"]),
                budget=dict(_BUDGET),
                completed_at=None,
                max_attempts=3,
            )
        )
    return task_id


def _set_daily_quota(
    session_factory: sessionmaker[Session], team_id: UUID
) -> None:
    with session_factory.begin() as session:
        policy = session.scalar(
            select(TeamPolicy).where(
                TeamPolicy.team_id == team_id, TeamPolicy.version == 1
            )
        )
        assert policy is not None
        policy.rules = {
            **policy.rules,
            "budgets": {"max_tasks_per_day": 1},
        }


def _assert_rejection_left_no_start(
    session_factory: sessionmaker[Session],
    task_id: UUID,
    team_id: UUID,
) -> None:
    with session_factory() as session:
        task = session.get(Task, task_id)
        assert task is not None
        assert task.status == "pending"
        assert task.attempt_count == 0
        assert session.scalar(
            select(func.count(Event.id)).where(
                Event.task_id == task_id, Event.type == "task_started"
            )
        ) == 0
        assert session.scalar(
            select(func.count(Event.id))
            .join(Task, Task.id == Event.task_id)
            .where(Task.team_id == team_id, Event.type == "task_started")
        ) == 0
        policy = session.scalar(
            select(TeamPolicy).where(
                TeamPolicy.team_id == team_id, TeamPolicy.version == 1
            )
        )
        assert policy is not None
        assert policy.rules["budgets"]["max_tasks_per_day"] == 1


def _set_objective_status(
    session_factory: sessionmaker[Session], objective_id: UUID, status: str
) -> None:
    with session_factory.begin() as session:
        objective = session.get(Objective, objective_id)
        assert objective is not None
        objective.status = status


def _stop_plan(session_factory: sessionmaker[Session], case: dict[str, UUID]) -> None:
    transition_task_id = _add_task(
        session_factory,
        case,
        "transition_plan",
        status="running",
        allowed_writes=["Plan"],
    )
    PlanService(session_factory).transition(
        transition_task_id,
        case["plan_id"],
        "active",
        "stopped",
        "abandoned",
    )


def _complete_plan(
    session_factory: sessionmaker[Session], case: dict[str, UUID]
) -> None:
    with session_factory.begin() as session:
        task = session.get(Task, case["ingest_task_id"])
        assert task is not None
        task.status = "done"
        ObjectiveService._add_event(
            session,
            task.id,
            "signal_ingested",
            {"test_evidence": "configured source ingested"},
        )
    transition_task_id = _add_task(
        session_factory,
        case,
        "transition_plan",
        status="running",
        allowed_writes=["Plan"],
    )
    PlanService(session_factory).transition(
        transition_task_id,
        case["plan_id"],
        "active",
        "completed",
    )


def test_active_plan_and_objective_allow_plan_bound_ingest_admission(
    session_factory: sessionmaker[Session],
    snapshot_store: SnapshotStore,
    plan_case: dict[str, UUID],
) -> None:
    result = TaskRuntime(session_factory, snapshot_store).admit(
        plan_case["ingest_task_id"]
    )
    assert result.attempt_count == 1
    with session_factory() as session:
        task = session.get(Task, plan_case["ingest_task_id"])
        assert task is not None
        assert task.status == "running"
        assert task.objective_id == plan_case["objective_id"]
        assert task.plan_id == plan_case["plan_id"]


@pytest.mark.parametrize("plan_status", ["stopped", "completed"])
def test_non_active_plan_rejects_admission_without_consuming_quota(
    plan_status: str,
    session_factory: sessionmaker[Session],
    snapshot_store: SnapshotStore,
    plan_case: dict[str, UUID],
) -> None:
    if plan_status == "stopped":
        _stop_plan(session_factory, plan_case)
    else:
        _complete_plan(session_factory, plan_case)
    _set_daily_quota(session_factory, plan_case["team_id"])

    with pytest.raises(TaskNotEligible, match="plan_not_active"):
        TaskRuntime(session_factory, snapshot_store).admit(
            plan_case["ingest_task_id"]
        )
    _assert_rejection_left_no_start(
        session_factory, plan_case["ingest_task_id"], plan_case["team_id"]
    )


@pytest.mark.parametrize(
    "objective_status", ["paused", "blocked", "draft", "completed", "cancelled"]
)
def test_non_active_objective_rejects_admission_without_consuming_quota(
    objective_status: str,
    session_factory: sessionmaker[Session],
    snapshot_store: SnapshotStore,
    plan_case: dict[str, UUID],
) -> None:
    _set_objective_status(
        session_factory, plan_case["objective_id"], objective_status
    )
    _set_daily_quota(session_factory, plan_case["team_id"])

    with pytest.raises(TaskNotEligible, match="objective_not_active"):
        TaskRuntime(session_factory, snapshot_store).admit(
            plan_case["ingest_task_id"]
        )
    _assert_rejection_left_no_start(
        session_factory, plan_case["ingest_task_id"], plan_case["team_id"]
    )


@pytest.mark.parametrize("objective_status", ["paused", "blocked"])
def test_transition_objective_can_reactivate_and_retry_pending_task(
    objective_status: str,
    session_factory: sessionmaker[Session],
    snapshot_store: SnapshotStore,
    plan_case: dict[str, UUID],
) -> None:
    _set_objective_status(
        session_factory, plan_case["objective_id"], objective_status
    )
    runtime = TaskRuntime(session_factory, snapshot_store)
    with pytest.raises(TaskNotEligible, match="objective_not_active"):
        runtime.admit(plan_case["ingest_task_id"])

    control_task_id = _add_task(
        session_factory,
        plan_case,
        "transition_objective",
        objective_id=plan_case["objective_id"],
        allowed_writes=["Objective"],
    )
    control_admission = runtime.admit(control_task_id)
    assert control_admission.attempt_count == 1
    transitioned = ObjectiveService(session_factory).transition(
        control_task_id,
        plan_case["objective_id"],
        objective_status,
        "active",
    )
    assert transitioned.status == "active"

    retried = runtime.admit(plan_case["ingest_task_id"])
    assert retried.attempt_count == 1
    with session_factory() as session:
        task = session.get(Task, plan_case["ingest_task_id"])
        assert task is not None and task.status == "running"


def test_transition_plan_admits_while_objective_is_paused_and_stops_plan(
    session_factory: sessionmaker[Session],
    snapshot_store: SnapshotStore,
    plan_case: dict[str, UUID],
) -> None:
    _set_objective_status(session_factory, plan_case["objective_id"], "paused")
    transition_task_id = _add_task(
        session_factory,
        plan_case,
        "transition_plan",
        objective_id=plan_case["objective_id"],
        plan_id=plan_case["plan_id"],
        plan_action_id=plan_case["action_id"],
        allowed_writes=["Plan"],
    )
    result = TaskRuntime(session_factory, snapshot_store).admit(transition_task_id)
    assert result.attempt_count == 1
    stopped = PlanService(session_factory).transition(
        transition_task_id,
        plan_case["plan_id"],
        "active",
        "stopped",
        "abandoned",
    )
    assert stopped.status == "stopped"


class _MemorySession:
    def __init__(
        self,
        task: Task,
        team: Team,
        policy: TeamPolicy,
        objective: Objective | None,
        plan: Plan | None,
        plan_action: PlanAction | None,
    ) -> None:
        self.task = task
        self.rows = {
            Team: team,
            TeamPolicy: policy,
            Objective: objective,
            Plan: plan,
        }
        self.plan_action = plan_action
        self.info: dict[str, Any] = {}

    def scalar(self, statement: Any, params: Any = None) -> Any:
        expression = statement.column_descriptions[0]["expr"]
        if getattr(expression, "key", None) == "task_type":
            return self.task.task_type
        entity = statement.column_descriptions[0]["entity"]
        if entity is Task:
            return self.task
        return self.rows.get(entity)

    def get(self, entity: type[Any], identity: Any) -> Any:
        if entity is PlanAction:
            return self.plan_action
        return None

    def scalars(self, statement: Any) -> list[Any]:
        return []

    def flush(self) -> None:
        raise AssertionError("Rejected admission must not flush")


class _MemoryBegin:
    def __init__(self, session: _MemorySession) -> None:
        self.session = session

    def __enter__(self) -> _MemorySession:
        return self.session

    def __exit__(self, exc_type: Any, exc: Any, traceback: Any) -> bool:
        return False


class _MemorySessionFactory:
    def __init__(self, session: _MemorySession) -> None:
        self.session = session

    def begin(self) -> _MemoryBegin:
        return _MemoryBegin(self.session)


@pytest.mark.parametrize(
    ("mismatch", "expected"),
    [
        ("objective_team", "objective_team_mismatch"),
        ("plan_team", "plan_team_mismatch"),
        ("plan_objective", "plan_objective_mismatch"),
    ],
)
def test_linked_ownership_mismatches_fail_closed(
    mismatch: str, expected: str
) -> None:
    team_id, other_team_id, objective_id, other_objective_id = (
        uuid4() for _ in range(4)
    )
    plan_id, action_id = uuid4(), uuid4()
    task = Task(
        id=uuid4(),
        team_id=team_id,
        objective_id=None if mismatch == "plan_team" else objective_id,
        plan_id=None if mismatch == "objective_team" else plan_id,
        plan_action_id=None if mismatch == "objective_team" else action_id,
        task_type="ingest_source",
        status="pending",
        attempt_count=0,
        max_attempts=3,
        policy_version=1,
        allowed_writes=["Signal"],
        budget=dict(_BUDGET),
        completed_at=None,
    )
    team = Team(id=team_id, domain="pre_r8_test", status="active")
    policy = TeamPolicy(id=uuid4(), team_id=team_id, version=1, rules={})
    objective = Objective(
        id=objective_id,
        team_id=other_team_id if mismatch == "objective_team" else team_id,
        statement="Objective",
        status="active",
    )
    plan = Plan(
        id=plan_id,
        team_id=other_team_id if mismatch == "plan_team" else team_id,
        objective_id=(
            other_objective_id if mismatch == "plan_objective" else objective_id
        ),
        created_by_task_id=uuid4(),
        accepted_event_id=uuid4(),
        proposal_hash="a" * 64,
        assessment_basis={},
        assessment_created_at="2026-12-19T00:00:00Z",
        budget={},
        completion_condition="configured_source_ingested",
        status="active",
    )
    plan_action = (
        PlanAction(
            plan_id=plan_id,
            action_id=action_id,
            action={"id": str(action_id), "prerequisites": []},
        )
        if task.plan_id is not None
        else None
    )
    fake_session = _MemorySession(
        task, team, policy, objective, plan, plan_action
    )
    runtime = TaskRuntime(_MemorySessionFactory(fake_session))  # type: ignore[arg-type]

    with pytest.raises(TaskNotEligible, match=expected):
        runtime.admit(task.id)


def _race_task_ids(
    session_factory: sessionmaker[Session],
    plan_case: dict[str, UUID],
    kind: str,
) -> tuple[UUID, UUID]:
    if kind == "plan":
        admission_task_id = plan_case["ingest_task_id"]
        transition_task_id = _add_task(
            session_factory,
            plan_case,
            "transition_plan",
            status="running",
            allowed_writes=["Plan"],
        )
    else:
        admission_task_id = _add_task(
            session_factory,
            plan_case,
            "ingest_source",
            objective_id=plan_case["objective_id"],
        )
        transition_task_id = _add_task(
            session_factory,
            plan_case,
            "transition_objective",
            status="running",
            objective_id=plan_case["objective_id"],
            allowed_writes=["Objective"],
        )
    return admission_task_id, transition_task_id


def _run_transition(
    session_factory: sessionmaker[Session],
    plan_case: dict[str, UUID],
    transition_task_id: UUID,
    kind: str,
) -> Any:
    if kind == "plan":
        return PlanService(session_factory).transition(
            transition_task_id,
            plan_case["plan_id"],
            "active",
            "stopped",
            "abandoned",
        )
    return ObjectiveService(session_factory).transition(
        transition_task_id,
        plan_case["objective_id"],
        "active",
        "paused",
    )


def _race_connection_id(connection: Any) -> int:
    return id(connection.connection.driver_connection)


@pytest.mark.parametrize("kind", ["plan", "objective"])
def test_transition_lock_wins_before_admission_and_admission_rechecks_state(
    kind: str,
    session_factory: sessionmaker[Session],
    snapshot_store: SnapshotStore,
    database_engine: Engine,
    plan_case: dict[str, UUID],
) -> None:
    admission_task_id, transition_task_id = _race_task_ids(
        session_factory, plan_case, kind
    )
    target_table = "plans" if kind == "plan" else "objectives"
    expected = "plan_not_active" if kind == "plan" else "objective_not_active"
    transition_locked = ThreadEvent()
    admission_at_team_lock = ThreadEvent()
    release_transition = ThreadEvent()
    thread_ids: dict[str, int] = {}
    connection_ids: dict[str, int] = {}

    def after_cursor_execute(
        connection: Any,
        cursor: Any,
        statement: str,
        parameters: Any,
        context: Any,
        executemany: bool,
    ) -> None:
        upper = statement.upper()
        if (
            thread_ids.get("transition") == get_ident()
            and f"FROM {target_table.upper()}" in upper
            and "FOR UPDATE" in upper
        ):
            connection_ids["transition"] = _race_connection_id(connection)
            transition_locked.set()
            if not release_transition.wait(timeout=20):
                raise TimeoutError("transition lock release was not signalled")

    def before_cursor_execute(
        connection: Any,
        cursor: Any,
        statement: str,
        parameters: Any,
        context: Any,
        executemany: bool,
    ) -> None:
        upper = statement.upper()
        if (
            thread_ids.get("admission") == get_ident()
            and "FROM TEAMS" in upper
            and "FOR NO KEY UPDATE" in upper
        ):
            connection_ids["admission"] = _race_connection_id(connection)
            admission_at_team_lock.set()

    def transition_worker() -> Any:
        thread_ids["transition"] = get_ident()
        return _run_transition(
            session_factory, plan_case, transition_task_id, kind
        )

    def admission_worker() -> Any:
        thread_ids["admission"] = get_ident()
        return TaskRuntime(session_factory, snapshot_store).admit(
            admission_task_id
        )

    sa_event.listen(database_engine, "after_cursor_execute", after_cursor_execute)
    sa_event.listen(database_engine, "before_cursor_execute", before_cursor_execute)
    try:
        with ThreadPoolExecutor(max_workers=2) as pool:
            transition_future = pool.submit(transition_worker)
            assert transition_locked.wait(timeout=10)
            admission_future = pool.submit(admission_worker)
            assert admission_at_team_lock.wait(timeout=10)
            release_transition.set()
            transitioned = transition_future.result(timeout=20)
            with pytest.raises(TaskNotEligible, match=expected):
                admission_future.result(timeout=20)
    finally:
        release_transition.set()
        sa_event.remove(
            database_engine, "after_cursor_execute", after_cursor_execute
        )
        sa_event.remove(
            database_engine, "before_cursor_execute", before_cursor_execute
        )

    assert connection_ids["transition"] != connection_ids["admission"]
    assert transitioned.status == ("stopped" if kind == "plan" else "paused")
    with session_factory() as session:
        task = session.get(Task, admission_task_id)
        assert task is not None
        assert task.status == "pending"
        assert task.attempt_count == 0
        assert session.scalar(
            select(func.count(Event.id)).where(
                Event.task_id == admission_task_id, Event.type == "task_started"
            )
        ) == 0


@pytest.mark.parametrize("kind", ["plan", "objective"])
def test_admission_lock_wins_before_transition_without_deadlock(
    kind: str,
    session_factory: sessionmaker[Session],
    snapshot_store: SnapshotStore,
    database_engine: Engine,
    plan_case: dict[str, UUID],
) -> None:
    admission_task_id, transition_task_id = _race_task_ids(
        session_factory, plan_case, kind
    )
    admission_locked_team = ThreadEvent()
    transition_at_team_lock = ThreadEvent()
    release_admission = ThreadEvent()
    thread_ids: dict[str, int] = {}
    connection_ids: dict[str, int] = {}

    def after_cursor_execute(
        connection: Any,
        cursor: Any,
        statement: str,
        parameters: Any,
        context: Any,
        executemany: bool,
    ) -> None:
        upper = statement.upper()
        if (
            thread_ids.get("admission") == get_ident()
            and "FROM TEAMS" in upper
            and "FOR NO KEY UPDATE" in upper
        ):
            connection_ids["admission"] = _race_connection_id(connection)
            admission_locked_team.set()
            if not release_admission.wait(timeout=20):
                raise TimeoutError("admission lock release was not signalled")

    def before_cursor_execute(
        connection: Any,
        cursor: Any,
        statement: str,
        parameters: Any,
        context: Any,
        executemany: bool,
    ) -> None:
        upper = statement.upper()
        if (
            thread_ids.get("transition") == get_ident()
            and "FROM TEAMS" in upper
            and "FOR SHARE" in upper
        ):
            connection_ids["transition"] = _race_connection_id(connection)
            transition_at_team_lock.set()

    def admission_worker() -> Any:
        thread_ids["admission"] = get_ident()
        return TaskRuntime(session_factory, snapshot_store).admit(
            admission_task_id
        )

    def transition_worker() -> Any:
        thread_ids["transition"] = get_ident()
        return _run_transition(
            session_factory, plan_case, transition_task_id, kind
        )

    sa_event.listen(database_engine, "after_cursor_execute", after_cursor_execute)
    sa_event.listen(database_engine, "before_cursor_execute", before_cursor_execute)
    try:
        with ThreadPoolExecutor(max_workers=2) as pool:
            admission_future = pool.submit(admission_worker)
            assert admission_locked_team.wait(timeout=10)
            transition_future = pool.submit(transition_worker)
            assert transition_at_team_lock.wait(timeout=10)
            release_admission.set()
            admitted = admission_future.result(timeout=20)
            transitioned = transition_future.result(timeout=20)
    finally:
        release_admission.set()
        sa_event.remove(
            database_engine, "after_cursor_execute", after_cursor_execute
        )
        sa_event.remove(
            database_engine, "before_cursor_execute", before_cursor_execute
        )

    assert connection_ids["admission"] != connection_ids["transition"]
    assert admitted.attempt_count == 1
    assert transitioned.status == ("stopped" if kind == "plan" else "paused")
