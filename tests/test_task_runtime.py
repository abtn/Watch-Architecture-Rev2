"""Application-controlled pending-to-running Task admission tests."""

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from threading import Barrier
from types import SimpleNamespace
from typing import Iterator
from uuid import UUID, uuid4

import pytest
from sqlalchemy import delete, func, select, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session, sessionmaker

from core.models import Event, Objective, Plan, PlanAction, Task, Team, TeamPolicy
from core.objectives import TaskNotFound
from core.task_runtime import TaskNotEligible, TaskRuntime
import core.task_runtime as task_runtime_module


@pytest.fixture
def pending_task(session_factory: sessionmaker[Session]) -> Iterator[UUID]:
    team_id, policy_id, task_id = uuid4(), uuid4(), uuid4()
    with session_factory.begin() as session:
        session.add(Team(id=team_id, domain="runtime_test", status="active"))
        session.flush()
        session.add(TeamPolicy(id=policy_id, team_id=team_id, version=1, rules={}))
        session.flush()
        session.add(
            Task(
                id=task_id,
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
            )
        )
    try:
        yield task_id
    finally:
        with session_factory.begin() as session:
            session.execute(delete(Event).where(Event.task_id == task_id))
            session.execute(delete(Task).where(Task.id == task_id))
            session.execute(delete(TeamPolicy).where(TeamPolicy.id == policy_id))
            session.execute(delete(Team).where(Team.id == team_id))


@pytest.fixture
def linked_task_graph(request, session_factory, pending_task) -> Iterator[dict]:
    scenario = request.param
    prerequisite_ids = [uuid4(), uuid4()]
    dependent_action_id, plan_id, objective_id, owner_id = (uuid4() for _ in range(4))
    owner_event_id = uuid4()
    statuses = {
        "completed": ["done", "done"],
        "pending": ["pending"],
        "failed": ["failed"],
        "multiple": ["done", "pending"],
        "unresolved": ["done"],
    }[scenario]
    prerequisites = prerequisite_ids[:len(statuses)]
    if scenario == "unresolved":
        prerequisites = prerequisite_ids

    with session_factory.begin() as session:
        dependent = session.get(Task, pending_task)
        objective = Objective(
            id=objective_id,
            team_id=dependent.team_id,
            statement="Test Plan prerequisites",
            status="active",
        )
        owner = Task(
            id=owner_id,
            team_id=dependent.team_id,
            objective_id=objective_id,
            task_type="create_plan",
            status="running",
            policy_version=dependent.policy_version,
            allowed_writes=["Plan"],
            budget=dependent.budget,
        )
        session.add(objective)
        session.add(owner)
        session.flush()
        session.add(
            Event(
                id=owner_event_id,
                task_id=owner_id,
                type="plan_created",
                payload={},
                created_at=datetime.now(timezone.utc),
            )
        )
        session.flush()
        session.add(
            Plan(
                id=plan_id,
                team_id=dependent.team_id,
                objective_id=objective_id,
                created_by_task_id=owner_id,
                accepted_event_id=owner_event_id,
                proposal_hash="test",
                assessment_basis={},
                assessment_created_at="test",
                budget={},
                completion_condition="test",
                status="active",
            )
        )
        session.flush()
        session.add_all(
            [
                PlanAction(
                    plan_id=plan_id,
                    action_id=action_id,
                    action={"id": str(action_id), "prerequisites": []},
                )
                for action_id in prerequisite_ids
            ]
            + [
                PlanAction(
                    plan_id=plan_id,
                    action_id=dependent_action_id,
                    action={
                        "id": str(dependent_action_id),
                        "prerequisites": [
                            str(action_id) for action_id in prerequisites
                        ],
                    },
                )
            ]
        )
        session.flush()
        linked_ids = prerequisite_ids[:len(statuses)]
        session.add_all(
            [
                Task(
                    id=uuid4(),
                    team_id=dependent.team_id,
                    objective_id=objective_id,
                    plan_id=plan_id,
                    plan_action_id=action_id,
                    task_type="ingest_source",
                    status=status,
                    policy_version=dependent.policy_version,
                    allowed_writes=["Signal"],
                    budget=dependent.budget,
                )
                for action_id, status in zip(linked_ids, statuses, strict=True)
            ]
        )
        dependent.objective_id = objective_id
        dependent.plan_id = plan_id
        dependent.plan_action_id = dependent_action_id
        session.flush()

    try:
        yield {"task_id": pending_task, "plan_id": plan_id, "owner_id": owner_id}
    finally:
        with session_factory.begin() as session:
            dependent = session.get(Task, pending_task)
            dependent.plan_id = None
            dependent.plan_action_id = None
            dependent.objective_id = None
            session.flush()
            session.execute(
                delete(Task).where(Task.plan_id == plan_id, Task.id != pending_task)
            )
            session.execute(delete(PlanAction).where(PlanAction.plan_id == plan_id))
            session.execute(delete(Plan).where(Plan.id == plan_id))
            session.execute(
                delete(Event).where(Event.task_id.in_([pending_task, owner_id]))
            )
            session.execute(delete(Task).where(Task.id == owner_id))
            session.execute(delete(Objective).where(Objective.id == objective_id))


@pytest.mark.parametrize("linked_task_graph", ["completed"], indirect=True)
def test_admission_accepts_plan_task_after_all_prerequisites_complete(
    session_factory, linked_task_graph
) -> None:
    TaskRuntime(session_factory).admit(linked_task_graph["task_id"])
    with session_factory() as session:
        task = session.get(Task, linked_task_graph["task_id"])
        assert task.status == "running" and task.attempt_count == 1


@pytest.mark.parametrize(
    "linked_task_graph",
    ["pending", "failed", "multiple", "unresolved"],
    indirect=True,
)
def test_admission_rejects_incomplete_plan_prerequisites(
    session_factory, linked_task_graph
) -> None:
    task_id = linked_task_graph["task_id"]
    with pytest.raises(TaskNotEligible, match="plan_prerequisite_not_done"):
        TaskRuntime(session_factory).admit(task_id)
    with session_factory() as session:
        task = session.get(Task, task_id)
        assert task.status == "pending" and task.attempt_count == 0
        assert (
            session.scalar(
                select(func.count())
                .select_from(Event)
                .where(Event.task_id == task_id, Event.type == "task_started")
            )
            == 0
        )


def test_admission_transitions_and_audits(session_factory, pending_task) -> None:
    result = TaskRuntime(session_factory).admit(pending_task)
    with session_factory() as session:
        task = session.get(Task, pending_task)
        events = list(
            session.scalars(select(Event).where(Event.task_id == pending_task))
        )
        assert task is not None and task.status == "running" and task.attempt_count == 1
        assert len(events) == 1 and events[0].id == result.event_id
        assert events[0].type == "task_started"
        assert events[0].payload == {
            "from_status": "pending",
            "to_status": "running",
            "attempt_count": 1,
        }


def test_admission_captures_monotonic_timestamp_used_by_worker(
    monkeypatch: pytest.MonkeyPatch,
    session_factory,
    pending_task,
) -> None:
    monkeypatch.setattr(
        "core.task_runtime.time.monotonic",
        lambda: 1234.5,
    )

    result = TaskRuntime(session_factory).admit(pending_task)

    assert result.admitted_monotonic == 1234.5


@pytest.mark.parametrize("status", ["running", "done", "failed", "unknown"])
def test_non_pending_task_cannot_be_admitted(
    session_factory, pending_task, status
) -> None:
    with session_factory.begin() as session:
        session.get(Task, pending_task).status = status
    with pytest.raises(TaskNotEligible, match="task_not_pending"):
        TaskRuntime(session_factory).admit(pending_task)
    with session_factory() as session:
        assert (
            session.scalar(
                select(func.count())
                .select_from(Event)
                .where(Event.task_id == pending_task)
            )
            == 0
        )


def test_missing_task_fails(session_factory) -> None:
    with pytest.raises(TaskNotFound):
        TaskRuntime(session_factory).admit(uuid4())


@pytest.mark.parametrize("mutation", ["inactive_team", "bad_budget"])
def test_eligibility_prerequisites(session_factory, pending_task, mutation) -> None:
    with session_factory.begin() as session:
        task = session.get(Task, pending_task)
        if mutation == "inactive_team":
            session.get(Team, task.team_id).status = "paused"
        else:
            task.budget = {
                "max_tool_calls": -1,
                "max_cost_usd": 0.0,
                "deadline_seconds": 60,
            }
    with pytest.raises(TaskNotEligible):
        TaskRuntime(session_factory).admit(pending_task)
    with session_factory() as session:
        task = session.get(Task, pending_task)
        assert task.status == "pending" and task.attempt_count == 0
        assert (
            session.scalar(
                select(func.count())
                .select_from(Event)
                .where(Event.task_id == pending_task)
            )
            == 0
        )


def test_concurrent_admission_has_one_winner(session_factory, pending_task) -> None:
    barrier = Barrier(2)

    def claim() -> bool:
        barrier.wait(timeout=5)
        try:
            TaskRuntime(session_factory).admit(pending_task)
            return True
        except TaskNotEligible:
            return False

    with ThreadPoolExecutor(max_workers=2) as pool:
        outcomes = list(pool.map(lambda _: claim(), range(2)))
    assert outcomes.count(True) == 1
    with session_factory() as session:
        task = session.get(Task, pending_task)
        assert task.status == "running" and task.attempt_count == 1
        assert (
            session.scalar(
                select(func.count())
                .select_from(Event)
                .where(Event.task_id == pending_task, Event.type == "task_started")
            )
            == 1
        )


def test_transaction_failure_rolls_back_task_and_event(
    session_factory, database_engine, pending_task
) -> None:
    from uuid import uuid4

    from sqlalchemy import text

    suffix = uuid4().hex
    function, trigger = f"fail_task_start_{suffix}", f"fail_task_start_tr_{suffix}"
    with database_engine.begin() as connection:
        connection.execute(
            text(
                f"CREATE FUNCTION {function}() RETURNS trigger AS $$ BEGIN "
                "RAISE EXCEPTION 'injected Event failure'; END; $$ LANGUAGE plpgsql"
            )
        )
        connection.execute(
            text(
                f"CREATE TRIGGER {trigger} BEFORE INSERT ON events "
                f"FOR EACH ROW WHEN (NEW.type = 'task_started') "
                f"EXECUTE FUNCTION {function}()"
            )
        )
    try:
        with pytest.raises(DBAPIError):
            TaskRuntime(session_factory).admit(pending_task)
        with session_factory() as session:
            task = session.get(Task, pending_task)
            assert task.status == "pending" and task.attempt_count == 0
            assert (
                session.scalar(
                    select(func.count())
                    .select_from(Event)
                    .where(Event.task_id == pending_task)
                )
                == 0
            )
    finally:
        with database_engine.begin() as connection:
            connection.execute(text(f"DROP TRIGGER {trigger} ON events"))
            connection.execute(text(f"DROP FUNCTION {function}()"))


def test_retry_requires_runtime_redelivery_not_second_claim(
    session_factory, pending_task
) -> None:
    service = TaskRuntime(session_factory)
    first = service.admit(pending_task)
    with pytest.raises(TaskNotEligible, match="task_not_pending"):
        service.admit(pending_task)
    with session_factory() as session:
        task = session.get(Task, pending_task)
        assert task.attempt_count == 1 and task.status == "running"
        assert (
            session.scalar(
                select(func.count())
                .select_from(Event)
                .where(Event.task_id == pending_task, Event.type == "task_started")
            )
            == 1
        )
    assert first.attempt_count == 1
    
def test_daily_task_quota_allows_admission_below_limit(
    session_factory, pending_task
) -> None:
    with session_factory.begin() as session:
        task = session.get(Task, pending_task)
        policy = session.scalar(
            select(TeamPolicy).where(
                TeamPolicy.team_id == task.team_id,
                TeamPolicy.version == task.policy_version,
            )
        )
        policy.rules = {"budgets": {"max_tasks_per_day": 2}}

    result = TaskRuntime(session_factory).admit(pending_task)

    with session_factory() as session:
        task = session.get(Task, pending_task)
        assert task.status == "running"
        assert task.attempt_count == 1
        assert session.get(Event, result.event_id).type == "task_started"


def test_daily_quota_query_preserves_paired_admission_deadline(
    session_factory, pending_task, monkeypatch
) -> None:
    with session_factory.begin() as session:
        task = session.get(Task, pending_task)
        policy = session.scalar(
            select(TeamPolicy).where(
                TeamPolicy.team_id == task.team_id,
                TeamPolicy.version == task.policy_version,
            )
        )
        policy.rules = {"budgets": {"max_tasks_per_day": 2}}

    original_scalar = Session.scalar
    timeline: list[str] = []
    quota_query_completed: list[datetime] = []

    def monotonic_clock() -> float:
        timeline.append("monotonic_sampled")
        return 1234.5

    def tracked_scalar(self, statement, *args, **kwargs):
        if "count(events.id)" in str(statement).lower():
            timeline.append("quota_query_started")
            result = original_scalar(self, statement, *args, **kwargs)
            quota_query_completed.append(datetime.now(timezone.utc))
            timeline.append("quota_query_completed")
            return result
        return original_scalar(self, statement, *args, **kwargs)

    # Replace the module's clock reference, not time.monotonic globally:
    # SQLAlchemy and pytest may also use the shared time module.
    monkeypatch.setattr(
        "core.task_runtime.time",
        SimpleNamespace(monotonic=monotonic_clock),
    )
    monkeypatch.setattr(Session, "scalar", tracked_scalar)
    admission = TaskRuntime(session_factory).admit(pending_task)

    assert timeline == [
        "monotonic_sampled",
        "quota_query_started",
        "quota_query_completed",
    ]
    assert admission.admitted_monotonic == 1234.5
    assert len(quota_query_completed) == 1
    assert admission.admitted_at < quota_query_completed[0]
    with session_factory() as session:
        started = session.get(Event, admission.event_id)
        assert started is not None
        assert started.type == "task_started"
        assert started.created_at == admission.admitted_at


def test_daily_task_quota_rejects_without_partial_changes(
    session_factory, pending_task
) -> None:
    with session_factory.begin() as session:
        task = session.get(Task, pending_task)
        policy = session.scalar(
            select(TeamPolicy).where(
                TeamPolicy.team_id == task.team_id,
                TeamPolicy.version == task.policy_version,
            )
        )
        policy.rules = {"budgets": {"max_tasks_per_day": 1}}
        session.add(
            Event(
                id=uuid4(),
                task_id=pending_task,
                type="task_started",
                payload={"test": "quota already consumed"},
                created_at=datetime.now(timezone.utc),
            )
        )

    with pytest.raises(
        TaskNotEligible, match="team_daily_task_quota_exhausted"
    ):
        TaskRuntime(session_factory).admit(pending_task)

    with session_factory() as session:
        task = session.get(Task, pending_task)
        assert task.status == "pending"
        assert task.attempt_count == 0
        assert (
            session.scalar(
                select(func.count())
                .select_from(Event)
                .where(
                    Event.task_id == pending_task,
                    Event.type == "task_started",
                )
            )
            == 1
        )


def test_daily_task_quota_counts_successful_retries_as_new_starts(
    session_factory, pending_task
) -> None:
    with session_factory.begin() as session:
        task = session.get(Task, pending_task)
        policy = session.scalar(
            select(TeamPolicy).where(
                TeamPolicy.team_id == task.team_id,
                TeamPolicy.version == task.policy_version,
            )
        )
        policy.rules = {"budgets": {"max_tasks_per_day": 2}}

    service = TaskRuntime(session_factory)
    first = service.admit(pending_task)

    # Simulate a retry being made eligible again by the existing runtime.
    with session_factory.begin() as session:
        task = session.get(Task, pending_task)
        task.status = "pending"

    second = service.admit(pending_task)

    assert first.attempt_count == 1
    assert second.attempt_count == 2

    with session_factory() as session:
        task = session.get(Task, pending_task)
        assert task.status == "running"
        assert task.attempt_count == 2
        assert (
            session.scalar(
                select(func.count())
                .select_from(Event)
                .where(
                    Event.task_id == pending_task,
                    Event.type == "task_started",
                )
            )
            == 2
        )


def test_concurrent_admissions_cannot_exceed_daily_team_quota(
    session_factory, pending_task
) -> None:
    second_task_id = uuid4()

    with session_factory.begin() as session:
        first_task = session.get(Task, pending_task)
        policy = session.scalar(
            select(TeamPolicy).where(
                TeamPolicy.team_id == first_task.team_id,
                TeamPolicy.version == first_task.policy_version,
            )
        )
        policy.rules = {"budgets": {"max_tasks_per_day": 1}}

        second_task = Task(
            id=second_task_id,
            team_id=first_task.team_id,
            task_type=first_task.task_type,
            status="pending",
            policy_version=first_task.policy_version,
            allowed_writes=list(first_task.allowed_writes),
            budget=dict(first_task.budget),
        )
        session.add(second_task)

    barrier = Barrier(2)

    def claim(task_id: UUID) -> bool:
        barrier.wait(timeout=5)
        try:
            TaskRuntime(session_factory).admit(task_id)
            return True
        except TaskNotEligible as error:
            if str(error) == "team_daily_task_quota_exhausted":
                return False
            raise

    try:
        with ThreadPoolExecutor(max_workers=2) as pool:
            outcomes = list(
                pool.map(claim, [pending_task, second_task_id])
            )

        assert outcomes.count(True) == 1
        assert outcomes.count(False) == 1

        with session_factory() as session:
            tasks = list(
                session.scalars(
                    select(Task).where(
                        Task.id.in_([pending_task, second_task_id])
                    )
                )
            )
            assert sum(task.status == "running" for task in tasks) == 1
            assert sum(task.attempt_count for task in tasks) == 1
            assert (
                session.scalar(
                    select(func.count())
                    .select_from(Event)
                    .join(Task, Task.id == Event.task_id)
                    .where(
                        Task.team_id == tasks[0].team_id,
                        Event.type == "task_started",
                    )
                )
                == 1
            )
    finally:
        with session_factory.begin() as session:
            session.execute(
                delete(Event).where(Event.task_id == second_task_id)
            )
            session.execute(delete(Task).where(Task.id == second_task_id))


def test_missing_daily_task_quota_preserves_unlimited_admission(
    session_factory, pending_task
) -> None:
    with session_factory.begin() as session:
        task = session.get(Task, pending_task)
        policy = session.scalar(
            select(TeamPolicy).where(
                TeamPolicy.team_id == task.team_id,
                TeamPolicy.version == task.policy_version,
            )
        )
        policy.rules = {}

    result = TaskRuntime(session_factory).admit(pending_task)

    with session_factory() as session:
        task = session.get(Task, pending_task)
        assert task.status == "running"
        assert task.attempt_count == 1
        assert session.get(Event, result.event_id).type == "task_started"


def test_zero_daily_task_quota_permits_no_start(
    session_factory, pending_task
) -> None:
    with session_factory.begin() as session:
        task = session.get(Task, pending_task)
        policy = session.scalar(
            select(TeamPolicy).where(
                TeamPolicy.team_id == task.team_id,
                TeamPolicy.version == task.policy_version,
            )
        )
        policy.rules = {"budgets": {"max_tasks_per_day": 0}}

    with pytest.raises(
        TaskNotEligible, match="team_daily_task_quota_exhausted"
    ):
        TaskRuntime(session_factory).admit(pending_task)

    with session_factory() as session:
        task = session.get(Task, pending_task)
        assert task.status == "pending"
        assert task.attempt_count == 0
        assert (
            session.scalar(
                select(func.count())
                .select_from(Event)
                .where(Event.task_id == pending_task, Event.type == "task_started")
            )
            == 0
        )


@pytest.mark.parametrize("quota", [True, False, -1, 2.5, 2.0, "5", None])
def test_invalid_daily_task_quota_is_rejected(
    session_factory, pending_task, quota
) -> None:
    with session_factory.begin() as session:
        task = session.get(Task, pending_task)
        policy = session.scalar(
            select(TeamPolicy).where(
                TeamPolicy.team_id == task.team_id,
                TeamPolicy.version == task.policy_version,
            )
        )
        policy.rules = {"budgets": {"max_tasks_per_day": quota}}

    with pytest.raises(
        TaskNotEligible, match="invalid_team_policy_daily_task_quota"
    ):
        TaskRuntime(session_factory).admit(pending_task)

    with session_factory() as session:
        task = session.get(Task, pending_task)
        assert task.status == "pending"
        assert task.attempt_count == 0
        assert (
            session.scalar(
                select(func.count())
                .select_from(Event)
                .where(Event.task_id == pending_task, Event.type == "task_started")
            )
            == 0
        )


def test_daily_task_quota_window_is_the_current_utc_day(
    session_factory, pending_task
) -> None:
    """A start before the current UTC day does not consume today's quota."""
    now = datetime.now(timezone.utc)
    day_start = now.replace(hour=0, minute=0, second=0, microsecond=0)
    with session_factory.begin() as session:
        task = session.get(Task, pending_task)
        policy = session.scalar(
            select(TeamPolicy).where(
                TeamPolicy.team_id == task.team_id,
                TeamPolicy.version == task.policy_version,
            )
        )
        policy.rules = {"budgets": {"max_tasks_per_day": 1}}
        session.add(
            Event(
                id=uuid4(),
                task_id=pending_task,
                type="task_started",
                payload={"from": "previous_utc_day"},
                created_at=day_start - timedelta(microseconds=1),
            )
        )

    result = TaskRuntime(session_factory).admit(pending_task)

    with session_factory() as session:
        task = session.get(Task, pending_task)
        assert task.status == "running" and task.attempt_count == 1
        assert session.get(Event, result.event_id).created_at >= day_start


def test_daily_task_quota_counts_a_start_at_the_utc_day_boundary(
    session_factory, pending_task
) -> None:
    """A start at exactly 00:00:00 UTC belongs to the current UTC day."""
    now = datetime.now(timezone.utc)
    day_start = now.replace(hour=0, minute=0, second=0, microsecond=0)
    with session_factory.begin() as session:
        task = session.get(Task, pending_task)
        policy = session.scalar(
            select(TeamPolicy).where(
                TeamPolicy.team_id == task.team_id,
                TeamPolicy.version == task.policy_version,
            )
        )
        policy.rules = {"budgets": {"max_tasks_per_day": 1}}
        session.add(
            Event(
                id=uuid4(),
                task_id=pending_task,
                type="task_started",
                payload={"from": "utc_day_start"},
                created_at=day_start,
            )
        )

    with pytest.raises(
        TaskNotEligible, match="team_daily_task_quota_exhausted"
    ):
        TaskRuntime(session_factory).admit(pending_task)

    with session_factory() as session:
        task = session.get(Task, pending_task)
        assert task.status == "pending"
        assert task.attempt_count == 0


def test_daily_task_quota_counts_only_the_owning_team(
    session_factory, pending_task
) -> None:
    """Another Team's starts never consume this Team's quota."""
    other_team_id, other_policy_id, other_task_id = uuid4(), uuid4(), uuid4()
    with session_factory.begin() as session:
        task = session.get(Task, pending_task)
        policy = session.scalar(
            select(TeamPolicy).where(
                TeamPolicy.team_id == task.team_id,
                TeamPolicy.version == task.policy_version,
            )
        )
        policy.rules = {"budgets": {"max_tasks_per_day": 1}}
        session.add(Team(id=other_team_id, domain="other", status="active"))
        session.flush()
        session.add(
            TeamPolicy(id=other_policy_id, team_id=other_team_id, version=1, rules={})
        )
        session.flush()
        session.add(
            Task(
                id=other_task_id,
                team_id=other_team_id,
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
        session.flush()
        session.add(
            Event(
                id=uuid4(),
                task_id=other_task_id,
                type="task_started",
                payload={"from": "other_team"},
                created_at=datetime.now(timezone.utc),
            )
        )
    try:
        TaskRuntime(session_factory).admit(pending_task)
    finally:
        with session_factory.begin() as session:
            session.execute(delete(Event).where(Event.task_id == other_task_id))
            session.execute(delete(Task).where(Task.id == other_task_id))
            session.execute(delete(TeamPolicy).where(TeamPolicy.id == other_policy_id))
            session.execute(delete(Team).where(Team.id == other_team_id))

    with session_factory() as session:
        task = session.get(Task, pending_task)
        assert task.status == "running" and task.attempt_count == 1

def test_non_operator_task_still_requires_positive_deadline(
    session_factory: sessionmaker[Session],
    pending_task: UUID,
) -> None:
    with session_factory.begin() as session:
        task = session.get(Task, pending_task)
        assert task is not None
        task.budget = {"max_tool_calls": 0, "max_cost_usd": 0.0}

    with pytest.raises(TaskNotEligible, match="invalid_task_budget"):
        TaskRuntime(session_factory).admit(pending_task)


@pytest.mark.parametrize("linked_task_graph", ["completed"], indirect=True)
def test_p2_11_opposite_prerequisite_orders_lock_tasks_by_uuid_under_contention(
    monkeypatch: pytest.MonkeyPatch,
    session_factory: sessionmaker[Session],
    linked_task_graph,
) -> None:
    """Opposite PlanAction JSON orders wait on and lock predecessor Tasks identically."""
    from collections import defaultdict
    from queue import Queue
    from threading import Lock, Thread
    import time

    graph = linked_task_graph
    second_task_id = uuid4()
    second_action_id = uuid4()
    with session_factory.begin() as session:
        first_dependent = session.get(Task, graph["task_id"])
        assert first_dependent is not None
        plan_id = first_dependent.plan_id
        assert plan_id is not None
        current_action = session.get(
            PlanAction, (plan_id, first_dependent.plan_action_id)
        )
        assert current_action is not None
        action_ids = [UUID(value) for value in current_action.action["prerequisites"]]
        predecessors = list(
            session.scalars(
                select(Task).where(
                    Task.plan_id == plan_id,
                    Task.plan_action_id.in_(action_ids),
                )
            )
        )
        assert len(predecessors) == 2
        ordered_predecessors = sorted(predecessors, key=lambda row: row.id)
        ordered_action_ids = [row.plan_action_id for row in ordered_predecessors]
        assert all(action_id is not None for action_id in ordered_action_ids)

        current_action.action = {
            **current_action.action,
            "prerequisites": [str(item) for item in reversed(ordered_action_ids)],
        }
        session.add(
            PlanAction(
                plan_id=plan_id,
                action_id=second_action_id,
                action={
                    "id": str(second_action_id),
                    "prerequisites": [str(item) for item in ordered_action_ids],
                },
            )
        )
        session.add(
            Task(
                id=second_task_id,
                team_id=first_dependent.team_id,
                objective_id=first_dependent.objective_id,
                plan_id=plan_id,
                plan_action_id=second_action_id,
                task_type=first_dependent.task_type,
                status="pending",
                policy_version=first_dependent.policy_version,
                allowed_writes=list(first_dependent.allowed_writes),
                budget=dict(first_dependent.budget),
                max_attempts=first_dependent.max_attempts,
            )
        )

    predecessor_ids = [row.id for row in ordered_predecessors]
    assert predecessor_ids == sorted(predecessor_ids)
    original_scalar_with_lock = task_runtime_module.scalar_with_lock
    orders: dict[UUID, list[UUID]] = defaultdict(list)
    order_lock = Lock()

    def tracked_scalar_with_lock(
        session,
        statement,
        *,
        model,
        lock_mode,
        test_lock_sql=None,
        params=None,
    ):
        if model is Task and params and isinstance(params.get("id"), UUID):
            with order_lock:
                worker_task = session.info["p2_11_worker_task_id"]
                orders[worker_task].append(params["id"])
        return original_scalar_with_lock(
            session,
            statement,
            model=model,
            lock_mode=lock_mode,
            test_lock_sql=test_lock_sql,
            params=params,
        )

    monkeypatch.setattr(
        task_runtime_module, "scalar_with_lock", tracked_scalar_with_lock
    )
    blocker = session_factory()
    blocker.execute(
        select(Task).where(Task.id == predecessor_ids[0]).with_for_update()
    )

    pids: Queue[tuple[UUID, int]] = Queue()
    results: Queue[tuple[UUID, BaseException | None]] = Queue()

    def check_prerequisites(dependent_id: UUID) -> None:
        try:
            with session_factory.begin() as session:
                session.info["p2_11_worker_task_id"] = dependent_id
                pid = session.scalar(text("SELECT pg_backend_pid()"))
                assert pid is not None
                pids.put((dependent_id, pid))
                dependent = session.get(Task, dependent_id)
                assert dependent is not None
                TaskRuntime._require_prerequisites(session, dependent)
            results.put((dependent_id, None))
        except BaseException as error:
            results.put((dependent_id, error))

    workers = [
        Thread(target=check_prerequisites, args=(task_id,))
        for task_id in (graph["task_id"], second_task_id)
    ]
    try:
        for worker in workers:
            worker.start()
        worker_pids = [pids.get(timeout=5) for _ in workers]

        deadline = time.monotonic() + 5
        blocked: set[UUID] = set()
        while time.monotonic() < deadline and len(blocked) < 2:
            with session_factory() as observer:
                for dependent_id, pid in worker_pids:
                    if observer.scalar(
                        text("SELECT cardinality(pg_blocking_pids(:pid))"),
                        {"pid": pid},
                    ):
                        blocked.add(dependent_id)
            if len(blocked) < 2:
                time.sleep(0.02)
        assert blocked == {graph["task_id"], second_task_id}

        with session_factory() as observer:
            waiting_locks = observer.execute(
                text(
                    "SELECT COUNT(*) FROM pg_locks "
                    "WHERE pid IN (:pid_one, :pid_two) AND NOT granted"
                ),
                {
                    "pid_one": worker_pids[0][1],
                    "pid_two": worker_pids[1][1],
                },
            ).scalar_one()
            assert waiting_locks >= 2

        blocker.commit()
        completed = [results.get(timeout=8) for _ in workers]
        assert all(error is None for _, error in completed), completed
        assert orders[graph["task_id"]] == predecessor_ids
        assert orders[second_task_id] == predecessor_ids
    finally:
        blocker.rollback()
        blocker.close()
        for worker in workers:
            worker.join(timeout=5)
