"""PostgreSQL tests for Operator-authorized Team activation."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from threading import Barrier
from typing import Any
from uuid import UUID, uuid4

import pytest
from sqlalchemy import delete, func, select

from core.context_assembly import TaskContextAssembler
from core.database_locking import CanonicalLockCoordinator
from core.models import Event, Outcome, Task, Team, TeamPolicy, Thread
from core.operator_application import (
    InvalidOperatorPrincipal,
    OperatorGrant,
    OperatorNotAuthorized,
    TrustedOperatorPrincipal,
)
from core.operator_approval import canonical_operator_identity
from core.task_runtime import (
    TaskNotEligible,
    TaskNotFinalizable,
    TaskRuntime,
    TerminalObservation,
)
from core.team_activation import (
    MAX_STARTER_THREADS,
    MAX_THREAD_TITLE_LENGTH,
    ActivateTeamConflictError,
    ActivateTeamRequest,
    ActivateTeamValidationError,
    StarterThreadSpec,
    TeamActivationService,
    create_activate_team_task,
)
from tests.test_team_experience import (
    experience_env as activation_base_fixture,  # noqa: F401
)

pytestmark = pytest.mark.isolated_db


@pytest.fixture
def activation_env(request: pytest.FixtureRequest) -> Any:
    env = request.getfixturevalue("activation_base_fixture")
    with env.session_factory.begin() as session:
        team = session.get(Team, env.team_id)
        assert team is not None
        team.status = "configuring"
        team.world_memory_revision = 0
    try:
        yield env
    finally:
        with env.session_factory.begin() as session:
            task_ids = select(Task.id).where(
                Task.team_id == env.team_id,
                Task.task_type.in_(("activate_team", "operator_update")),
            )
            session.execute(delete(Event).where(Event.task_id.in_(task_ids)))
            session.execute(
                delete(Outcome).where(Outcome.recorded_by_task_id.in_(task_ids))
            )
            session.execute(
                delete(Task).where(
                    Task.team_id == env.team_id,
                    Task.task_type.in_(("activate_team", "operator_update")),
                )
            )
            session.execute(delete(Thread).where(Thread.team_id == env.team_id))


def _principal(team_id: UUID, extras: tuple[OperatorGrant, ...] = ()):
    grants = {OperatorGrant(team_id, "activate_team"), *extras}
    return TrustedOperatorPrincipal(
        "https://host.example/identity", "activation-test", frozenset(grants)
    )


def _request(team_id: UUID, key: str = "activation-key", *titles: str):
    return ActivateTeamRequest(
        team_id, key, tuple(StarterThreadSpec(title) for title in titles)
    )


def _create(env: Any, request: ActivateTeamRequest | None = None):
    return create_activate_team_task(
        env.session_factory,
        principal=_principal(env.team_id),
        request=request or _request(env.team_id),
    )


def _runtime(env: Any):
    return TaskRuntime(env.session_factory, env.snapshot_store)


def _observation(task_id: UUID, attempt: int, at: datetime):
    return TerminalObservation(
        task_id=task_id,
        attempt=attempt,
        result_category="success_team_activated",
        observed_at=at,
    )


def test_authorization_and_request_validation_fail_closed(activation_env: Any):
    env = activation_env
    request = _request(env.team_id)
    with pytest.raises(InvalidOperatorPrincipal):
        create_activate_team_task(
            env.session_factory, principal=object(), request=request
        )
    wrong = TrustedOperatorPrincipal(
        "https://host.example/identity",
        "wrong",
        frozenset({OperatorGrant(env.team_id, "wrong_action")}),
    )
    with pytest.raises(OperatorNotAuthorized):
        create_activate_team_task(env.session_factory, principal=wrong, request=request)
    with pytest.raises(OperatorNotAuthorized):
        create_activate_team_task(
            env.session_factory, principal=_principal(uuid4()), request=request
        )
    multi = _principal(env.team_id, (OperatorGrant(uuid4(), "activate_team"),))
    with pytest.raises(OperatorNotAuthorized):
        create_activate_team_task(env.session_factory, principal=multi, request=request)

    bad_requests = (
        _request(env.team_id, ""),
        _request(env.team_id, " padded "),
        _request(env.team_id, "x" * 129),
        _request(env.team_id, "blank", ""),
        _request(env.team_id, "space", " padded "),
        _request(env.team_id, "long", "x" * (MAX_THREAD_TITLE_LENGTH + 1)),
        _request(env.team_id, "dupe", "Same", "same"),
        _request(
            env.team_id, "limit",
            *(f"Thread {i}" for i in range(MAX_STARTER_THREADS + 1))
        ),
    )
    for bad_request in bad_requests:
        with pytest.raises(ActivateTeamValidationError):
            _create(env, bad_request)
    mismatch = ActivateTeamRequest(
        env.team_id, "wrong-domain",
        (StarterThreadSpec("Wrong domain", domain="other"),),
    )
    with pytest.raises(ActivateTeamValidationError, match="thread_domain_mismatch"):
        _create(env, mismatch)
    with env.session_factory() as session:
        assert session.scalar(
            select(func.count(Task.id)).where(Task.task_type == "activate_team")
        ) == 0


def test_team_status_and_policy_are_validated(activation_env: Any):
    env = activation_env
    with env.session_factory.begin() as session:
        team = session.get(Team, env.team_id)
        assert team is not None
        team.status = "active"
    with pytest.raises(ActivateTeamValidationError, match="team_not_configuring"):
        _create(env, _request(env.team_id, "active"))
    with env.session_factory.begin() as session:
        team = session.get(Team, env.team_id)
        assert team is not None
        team.status = "configuring"
        session.execute(delete(TeamPolicy).where(TeamPolicy.team_id == env.team_id))
    with pytest.raises(ActivateTeamValidationError, match="team_policy_missing"):
        _create(env, _request(env.team_id, "no-policy"))


def test_policy_rules_must_be_dict_and_decay_valid(activation_env: Any):
    env = activation_env
    with env.session_factory.begin() as session:
        policy = session.get(TeamPolicy, env.policy_id)
        assert policy is not None
        policy.rules = []  # type: ignore[assignment]
    with pytest.raises(ActivateTeamValidationError, match="invalid_team_policy"):
        _create(env, _request(env.team_id, "bad-rules"))
    with env.session_factory.begin() as session:
        policy = session.get(TeamPolicy, env.policy_id)
        assert policy is not None
        policy.rules = {"decay": {"decay_window_seconds": 0}}
    with pytest.raises(ActivateTeamValidationError, match="invalid_team_policy"):
        _create(env, _request(env.team_id, "bad-decay"))


def test_creator_replay_conflict_and_concurrent_race(activation_env: Any):
    env = activation_env
    request = _request(env.team_id, "same-key", "Alpha", "Beta")
    first = _create(env, request)
    replay = _create(env, request)
    assert first.outcome == "created" and replay.outcome == "replayed"
    assert first.task_id == replay.task_id
    assert first.request_event_id == replay.request_event_id
    changed = _request(env.team_id, "same-key", "Alpha", "Changed")
    with pytest.raises(ActivateTeamConflictError, match="request_conflict"):
        _create(env, changed)

    barrier = Barrier(2)
    concurrent_request = _request(env.team_id, "race-key", "Concurrent")

    def concurrent_create():
        barrier.wait(timeout=15)
        return _create(env, concurrent_request)

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda _: concurrent_create(), range(2)))
    assert sorted(item.outcome for item in results) == ["created", "replayed"]
    assert len({item.task_id for item in results}) == 1
    with env.session_factory() as session:
        assert session.scalar(
            select(func.count(Task.id)).where(
                Task.task_type == "activate_team", Task.team_id == env.team_id
            )
        ) == 2
        assert session.scalar(
            select(func.count(Event.id)).where(
                Event.task_id == results[0].task_id,
                Event.type == "activate_team_requested",
            )
        ) == 1


def test_three_starters_revision_context_and_lifecycle_replay(activation_env: Any):
    env = activation_env
    request = _request(
        env.team_id, "three-starters",
        "Core concepts", "Evidence review", "Open questions",
    )
    created = _create(env, request)
    runtime = _runtime(env)
    admission = runtime.admit(created.task_id)
    service = TeamActivationService(env.session_factory)
    committed = service.commit(created.task_id, attempt=admission.attempt_count)
    commit_replay = service.commit(created.task_id, attempt=admission.attempt_count)
    assert committed.team_revision == 1
    assert len(committed.starter_thread_ids) == 3
    assert not committed.replayed and commit_replay.replayed
    observation = _observation(
        created.task_id, admission.attempt_count, committed.committed_at
    )
    assert runtime.finalize(observation).status == "done"
    assert runtime.finalize(observation).replayed

    with env.session_factory() as session:
        team = session.get(Team, env.team_id)
        task = session.get(Task, created.task_id)
        threads = list(session.scalars(
            select(Thread).where(Thread.team_id == env.team_id)
        ))
        outcome_count = session.scalar(
            select(func.count(Outcome.id)).where(
                Outcome.recorded_by_task_id == created.task_id
            )
        )
        commit_count = session.scalar(
            select(func.count(Event.id)).where(
                Event.task_id == created.task_id, Event.type == "team_activated"
            )
        )
        completed_count = session.scalar(
            select(func.count(Event.id)).where(
                Event.task_id == created.task_id, Event.type == "task_completed"
            )
        )
    assert team is not None and team.status == "active"
    assert team.world_memory_revision == 1
    assert task is not None and task.status == "done"
    assert len(threads) == 3
    assert {row.id for row in threads} == set(committed.starter_thread_ids)
    assert all(row.status == "active" and row.domain == "science" for row in threads)
    assert {row.title for row in threads} == {
        "Core concepts", "Evidence review", "Open questions"
    }
    assert outcome_count == commit_count == completed_count == 1

    class _EmptyRetriever:
        def retrieve(self, team_id: UUID, query: str) -> tuple[Any, ...]:
            return ()

    context_task = env.add_strategy_task("Use the starter Threads.")
    context = TaskContextAssembler(
        env.session_factory, env.snapshot_store, _EmptyRetriever()
    ).assemble(context_task)
    world_memory = context.document["world_memory"]
    assert world_memory["team_world_memory_revision"] == 1
    assert {row["id"] for row in world_memory["threads"]} == {
        str(item) for item in committed.starter_thread_ids
    }


def test_zero_thread_activation_leaves_revision_unchanged(activation_env: Any):
    env = activation_env
    created = _create(env, _request(env.team_id, "zero-threads"))
    runtime = _runtime(env)
    admission = runtime.admit(created.task_id)
    committed = TeamActivationService(env.session_factory).commit(
        created.task_id, attempt=admission.attempt_count
    )
    assert committed.starter_thread_ids == () and committed.team_revision == 0
    assert runtime.finalize(
        _observation(created.task_id, admission.attempt_count, committed.committed_at)
    ).status == "done"
    with env.session_factory() as session:
        team = session.get(Team, env.team_id)
        count = session.scalar(
            select(func.count(Thread.id)).where(Thread.team_id == env.team_id)
        )
    assert team is not None and team.status == "active"
    assert team.world_memory_revision == 0 and count == 0


def test_finalize_replay_after_resolve_thread_resolution(activation_env: Any):
    from core.world_memory import (
        ResolveThreadRequest,
        WorldMemoryCommitService,
        build_request_event_payload,
        task_id_for_request,
    )

    env = activation_env
    created = _create(env, _request(env.team_id, "resolve-replay", "To resolve"))
    runtime = _runtime(env)
    admission = runtime.admit(created.task_id)
    committed = TeamActivationService(env.session_factory).commit(
        created.task_id, attempt=admission.attempt_count
    )
    observation = _observation(
        created.task_id, admission.attempt_count, committed.committed_at
    )
    runtime.finalize(observation)
    operator_id = canonical_operator_identity(
        "https://host.example/identity", "resolve-test"
    )
    resolve = ResolveThreadRequest(
        thread_id=committed.starter_thread_ids[0],
        idempotency_key=uuid4(),
        reason="Starter discussion completed.",
    )
    resolve_task = task_id_for_request(env.team_id, resolve.idempotency_key)
    payload = build_request_event_payload(
        task_id=resolve_task, team_id=env.team_id,
        policy_version=env.policy_version, operator_id=operator_id,
        request=resolve,
    )
    with env.session_factory.begin() as session:
        session.add(Task(
            id=resolve_task, team_id=env.team_id, task_type="operator_update",
            status="running", attempt_count=1, policy_version=env.policy_version,
            objective_id=None, plan_id=None, plan_action_id=None,
            allowed_writes=[], budget={"max_tool_calls": 0, "max_cost_usd": 0.0},
            completed_at=None, max_attempts=3,
        ))
        session.flush()
        session.add(Event(
            id=uuid4(), task_id=resolve_task,
            type="operator_update_requested", payload=payload,
            created_at=datetime.now(timezone.utc),
        ))
    WorldMemoryCommitService(
        env.session_factory, env.snapshot_store
    ).commit(resolve_task, 1, operator_id)
    with env.session_factory() as session:
        thread = session.get(Thread, committed.starter_thread_ids[0])
        assert thread is not None and thread.status == "resolved"
    assert runtime.finalize(observation).replayed


def test_activation_failure_rolls_back_team_threads_revision_and_event(
    activation_env: Any, monkeypatch: pytest.MonkeyPatch
):
    env = activation_env
    created = _create(env, _request(env.team_id, "rollback", "No partial write"))
    admission = _runtime(env).admit(created.task_id)

    def fail_revision(self: CanonicalLockCoordinator, team_id: UUID) -> int:
        raise RuntimeError("injected activation failure")

    monkeypatch.setattr(
        CanonicalLockCoordinator, "allocate_world_memory_revision", fail_revision
    )
    with pytest.raises(RuntimeError, match="injected activation failure"):
        TeamActivationService(env.session_factory).commit(
            created.task_id, attempt=admission.attempt_count
        )
    with env.session_factory() as session:
        team = session.get(Team, env.team_id)
        threads = session.scalar(
            select(func.count(Thread.id)).where(Thread.team_id == env.team_id)
        )
        markers = session.scalar(
            select(func.count(Event.id)).where(
                Event.task_id == created.task_id, Event.type == "team_activated"
            )
        )
    assert team is not None and team.status == "configuring"
    assert team.world_memory_revision == 0
    assert threads == markers == 0


def test_second_activation_rejected_at_admit_and_commit(activation_env: Any):
    env = activation_env
    first = _create(env, _request(env.team_id, "first"))
    second = _create(env, _request(env.team_id, "second"))
    third = _create(env, _request(env.team_id, "third"))
    runtime = _runtime(env)
    first_admission = runtime.admit(first.task_id)
    second_admission = runtime.admit(second.task_id)
    committed = TeamActivationService(env.session_factory).commit(
        first.task_id, attempt=first_admission.attempt_count
    )
    with pytest.raises(ActivateTeamValidationError, match="team_not_configuring"):
        TeamActivationService(env.session_factory).commit(
            second.task_id, attempt=second_admission.attempt_count
        )
    runtime.finalize(
        _observation(
            first.task_id, first_admission.attempt_count, committed.committed_at
        )
    )
    with pytest.raises(TaskNotEligible, match="team_not_configuring"):
        runtime.admit(third.task_id)


def test_finalize_rejects_missing_corrupt_marker_and_wrong_task_type(
    activation_env: Any,
):
    env = activation_env
    runtime = _runtime(env)
    missing = _create(env, _request(env.team_id, "missing-marker"))
    admission = runtime.admit(missing.task_id)
    with pytest.raises(
        TaskNotFinalizable, match="activate_team_commit_event_missing"
    ):
        runtime.finalize(_observation(
            missing.task_id, admission.attempt_count, datetime.now(timezone.utc)
        ))

    corrupt = _create(env, _request(env.team_id, "corrupt-marker", "Corrupt"))
    admission = runtime.admit(corrupt.task_id)
    committed = TeamActivationService(env.session_factory).commit(
        corrupt.task_id, attempt=admission.attempt_count
    )
    with env.session_factory.begin() as session:
        marker = session.scalar(
            select(Event).where(
                Event.task_id == corrupt.task_id, Event.type == "team_activated"
            )
        )
        assert marker is not None
        marker.payload = {**marker.payload, "starter_thread_ids": []}
    with pytest.raises(
        TaskNotFinalizable, match="activate_team_commit_event_invalid"
    ):
        runtime.finalize(_observation(
            corrupt.task_id, admission.attempt_count, committed.committed_at
        ))

    wrong_id = uuid4()
    with env.session_factory.begin() as session:
        session.add(Task(
            id=wrong_id, team_id=env.team_id, task_type="operator_update",
            status="running", attempt_count=1, policy_version=env.policy_version,
            objective_id=None, plan_id=None, plan_action_id=None,
            allowed_writes=[], budget={"max_tool_calls": 0, "max_cost_usd": 0.0},
            completed_at=None, max_attempts=3,
        ))
    with pytest.raises(
        TaskNotFinalizable, match="activate_team_result_wrong_task_type"
    ):
        runtime.finalize(TerminalObservation(
            task_id=wrong_id, attempt=1,
            result_category="success_team_activated",
            observed_at=datetime.now(timezone.utc),
        ))
