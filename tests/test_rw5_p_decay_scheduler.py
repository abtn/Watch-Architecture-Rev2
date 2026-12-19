"""PostgreSQL proofs for the single-tick RW5-P decay schedule trigger."""

from __future__ import annotations

import ast
import json
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path
from threading import Barrier
from types import SimpleNamespace
from typing import Any
from uuid import UUID, uuid4

import pytest
from sqlalchemy import func, select
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session, sessionmaker

import core.decay_scheduler as scheduler
from core.decay import bootstrap_decay_epoch
from core.models import (
    ConfidenceChange,
    DecayEvent,
    Event,
    Task,
    Team,
    TeamPolicy,
)
from core.operator_application import (
    OperatorGrant,
    TrustedOperatorPrincipal,
)
from core.snapshot_store import SnapshotStore

pytestmark = pytest.mark.isolated_db

_BASE_RULES = {"decay": {"decay_window_seconds": 3600}}


def _principal(team_id: UUID, *actions: str) -> TrustedOperatorPrincipal:
    return TrustedOperatorPrincipal(
        issuer="https://host.example/identity",
        subject="rw5p-scheduler-test",
        grants=frozenset(
            OperatorGrant(team_id=team_id, action=action)
            for action in actions
        ),
    )


def _seed_team(
    session_factory: sessionmaker[Session],
    *,
    status: str = "active",
    rules: dict[str, Any] | None = None,
    include_policy: bool = True,
    active_epoch: bool = True,
) -> UUID:
    team_id = uuid4()
    with session_factory.begin() as session:
        session.add(
            Team(
                id=team_id,
                domain=f"rw5p-test-{team_id}",
                status=status,
                world_memory_revision=0,
            )
        )
        if include_policy:
            session.add(
                TeamPolicy(
                    id=uuid4(),
                    team_id=team_id,
                    version=1,
                    rules=rules if rules is not None else _BASE_RULES,
                )
            )
    if active_epoch:
        with session_factory.begin() as session:
            bootstrap_decay_epoch(
                session,
                principal=_principal(team_id, "bootstrap_decay_epoch"),
                team_id=team_id,
            )
    return team_id


def _active_principals(*team_ids: UUID) -> dict[UUID, TrustedOperatorPrincipal]:
    return {
        team_id: _principal(team_id, "apply_decay") for team_id in team_ids
    }


def _fixed_clock(
    monkeypatch: pytest.MonkeyPatch,
    value: datetime | None = None,
) -> datetime:
    clock = value or datetime(
        2032, 6, 7, 12, 37, 15, tzinfo=timezone.utc
    )
    monkeypatch.setattr(scheduler, "_read_database_clock", lambda _factory: clock)
    return clock


def _count(
    session_factory: sessionmaker[Session],
    model: type[Any],
    *where: Any,
) -> int:
    with session_factory() as session:
        value = session.scalar(
            select(func.count()).select_from(model).where(*where)
        )
    return int(value or 0)


def _slot_start(value: datetime, cadence: int = 3600) -> datetime:
    epoch = datetime(1970, 1, 1, tzinfo=timezone.utc)
    seconds = int((value - epoch).total_seconds())
    return epoch + timedelta(seconds=(seconds // cadence) * cadence)


def test_disabled_tick_has_zero_database_and_creator_calls(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def fail_database(*_args: Any, **_kwargs: Any) -> Any:
        raise AssertionError("disabled tick accessed the database")

    def fail_creator(*_args: Any, **_kwargs: Any) -> Any:
        raise AssertionError("disabled tick invoked the Task creator")

    monkeypatch.setattr(scheduler, "create_apply_decay_task_with_retry", fail_creator)
    report = scheduler.run_decay_schedule_tick(
        fail_database,  # type: ignore[arg-type]
        object(),  # type: ignore[arg-type]
        scheduler.DecayScheduleConfig(enabled=False),
        {},
    )
    data = report.to_json_dict()
    assert data["status"] == "disabled"
    assert data["schedule_slot"] is None
    assert data["db_clock_utc"] is None
    assert data["total_candidates"] == 0
    assert data["counts"]["created"] == 0


def test_dry_run_preflights_real_teams_without_task_or_event_writes(
    session_factory: sessionmaker[Session],
    snapshot_store: SnapshotStore,
) -> None:
    team_id = _seed_team(session_factory)
    principal = _principal(team_id, "apply_decay")
    before_tasks = _count(session_factory, Task, Task.team_id == team_id)
    before_decay_events = _count(
        session_factory, DecayEvent, DecayEvent.team_id == team_id
    )
    before_events = _count(session_factory, Event, Event.task_id.is_not(None))

    report = scheduler.run_decay_schedule_tick(
        session_factory,
        snapshot_store,
        scheduler.DecayScheduleConfig(dry_run=True),
        {team_id: principal},
    )
    data = report.to_json_dict()

    assert report.status == "dry_run"
    assert report.schedule_slot is not None
    assert report.team_results[0].outcome == "would_create"
    assert data["team_results"][0]["team_id"] == str(team_id)
    assert data["team_results"][0]["outcome"] == "would_create"
    assert sum(data["counts"].values()) == data["total_candidates"] == 1
    assert _count(session_factory, Task, Task.team_id == team_id) == before_tasks
    assert (
        _count(session_factory, DecayEvent, DecayEvent.team_id == team_id)
        == before_decay_events
    )
    assert (
        _count(session_factory, Event, Event.task_id.is_not(None))
        == before_events
    )


@pytest.mark.parametrize(
    "kwargs",
    [
        {"cadence_seconds": True},
        {"cadence_seconds": 59},
        {"cadence_seconds": 86_401},
        {"max_teams": False},
        {"max_teams": 0},
        {"max_teams": 501},
        {"creator_max_attempts": True},
        {"creator_max_attempts": 0},
        {"creator_max_attempts": 4},
        {"max_team_retries": True},
        {"max_team_retries": -1},
        {"max_team_retries": 4},
        {"backoff_base_seconds": -0.1},
        {"backoff_cap_seconds": -0.1},
        {"backoff_base_seconds": float("inf")},
        {"backoff_cap_seconds": float("nan")},
        {"backoff_base_seconds": 2.0, "backoff_cap_seconds": 1.0},
        {"last_slot_start_utc": datetime(2030, 1, 1)},
    ],
)
def test_config_rejects_invalid_bounds_and_types(kwargs: dict[str, Any]) -> None:
    with pytest.raises(scheduler.DecayScheduleConfigError):
        scheduler.DecayScheduleConfig(**kwargs)


def test_team_allowlist_is_deduplicated_sorted_and_overflow_fails_closed(
    session_factory: sessionmaker[Session],
    snapshot_store: SnapshotStore,
) -> None:
    first, second = uuid4(), uuid4()
    config = scheduler.DecayScheduleConfig(team_ids=(second, first, second))
    assert config.team_ids == tuple(sorted((first, second)))

    overflow = scheduler.DecayScheduleConfig(
        max_teams=1, team_ids=(first, second)
    )
    with pytest.raises(
        scheduler.DecaySchedulerError,
        match="decay_schedule_team_limit_exceeded",
    ):
        scheduler.run_decay_schedule_tick(
            session_factory, snapshot_store, overflow, {}
        )


def test_unfiltered_team_limit_overflow_fails_closed(
    session_factory: sessionmaker[Session],
    snapshot_store: SnapshotStore,
) -> None:
    _seed_team(session_factory, active_epoch=False)
    _seed_team(session_factory, active_epoch=False)
    with pytest.raises(
        scheduler.DecaySchedulerError,
        match="decay_schedule_team_limit_exceeded",
    ):
        scheduler.run_decay_schedule_tick(
            session_factory,
            snapshot_store,
            scheduler.DecayScheduleConfig(max_teams=1),
            {},
        )


def test_utc_slot_alignment_and_missed_slot_coalescing_create_one_task(
    session_factory: sessionmaker[Session],
    snapshot_store: SnapshotStore,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    team_id = _seed_team(session_factory)
    clock = _fixed_clock(monkeypatch)
    slot_start = _slot_start(clock)
    last_slot = slot_start - timedelta(hours=5)

    report = scheduler.run_decay_schedule_tick(
        session_factory,
        snapshot_store,
        scheduler.DecayScheduleConfig(last_slot_start_utc=last_slot),
        _active_principals(team_id),
    )

    assert report.db_clock_utc == clock
    assert report.slot_start_utc == slot_start
    assert report.schedule_slot == (
        "rw5p-v1-cadence-3600s-" + slot_start.strftime("%Y%m%dT%H%M%SZ")
    )
    assert report.missed_slots_since_last == 4
    assert report.counts["created"] == 1
    assert _count(
        session_factory,
        Task,
        Task.team_id == team_id,
        Task.task_type == "apply_decay",
    ) == 1


def test_per_team_fanout_isolated_skips_and_authorization_errors(
    session_factory: sessionmaker[Session],
    snapshot_store: SnapshotStore,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _fixed_clock(monkeypatch)
    eligible_a = _seed_team(session_factory)
    eligible_b = _seed_team(session_factory)
    inactive = _seed_team(session_factory, status="inactive", active_epoch=False)
    paused = _seed_team(session_factory)
    no_epoch = _seed_team(session_factory, active_epoch=False)
    no_policy = _seed_team(session_factory, rules={}, active_epoch=False)
    missing_principal = _seed_team(session_factory)

    wrong_team_owner = _seed_team(session_factory)
    multi_grant_owner = _seed_team(session_factory)
    wrong_team = uuid4()
    principals: dict[UUID, TrustedOperatorPrincipal | None] = {
        eligible_a: _principal(eligible_a, "apply_decay"),
        eligible_b: _principal(eligible_b, "apply_decay"),
        paused: _principal(paused, "apply_decay"),
        no_epoch: _principal(no_epoch, "apply_decay"),
        no_policy: _principal(no_policy, "apply_decay"),
        wrong_team_owner: _principal(wrong_team, "apply_decay"),
        multi_grant_owner: TrustedOperatorPrincipal(
            issuer="https://host.example/identity",
            subject="rw5p-multi-grant",
            grants=frozenset(
                {
                    OperatorGrant(
                        team_id=multi_grant_owner, action="apply_decay"
                    ),
                    OperatorGrant(team_id=wrong_team, action="apply_decay"),
                }
            ),
        ),
    }

    report = scheduler.run_decay_schedule_tick(
        session_factory,
        snapshot_store,
        scheduler.DecayScheduleConfig(paused_team_ids=frozenset({paused})),
        principals,
    )
    outcomes = {item.team_id: item.outcome for item in report.team_results}

    assert outcomes[eligible_a] == "created"
    assert outcomes[eligible_b] == "created"
    assert outcomes[inactive] == "skipped_team_inactive"
    assert outcomes[paused] == "skipped_team_paused"
    assert outcomes[no_epoch] == "skipped_no_active_epoch"
    assert outcomes[no_policy] == "skipped_no_decay_policy"
    assert outcomes[missing_principal] == "skipped_missing_principal"
    assert outcomes[wrong_team_owner] == "error"
    assert outcomes[multi_grant_owner] == "error"
    assert report.counts["created"] == 2
    assert report.counts["error"] == 2
    assert report.all_ok is False
    assert _count(
        session_factory,
        Task,
        Task.task_type == "apply_decay",
    ) == 2


def test_second_tick_in_same_slot_replays_without_lifecycle_side_effects(
    session_factory: sessionmaker[Session],
    snapshot_store: SnapshotStore,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    team_id = _seed_team(session_factory)
    _fixed_clock(monkeypatch)
    config = scheduler.DecayScheduleConfig()
    principals = _active_principals(team_id)

    first = scheduler.run_decay_schedule_tick(
        session_factory, snapshot_store, config, principals
    )
    second = scheduler.run_decay_schedule_tick(
        session_factory, snapshot_store, config, principals
    )

    first_result, second_result = first.team_results[0], second.team_results[0]
    assert first_result.outcome == "created"
    assert second_result.outcome == "replayed"
    assert first_result.task_id == second_result.task_id
    assert second_result.task_id is not None
    with session_factory() as session:
        task = session.get(Task, second_result.task_id)
        team = session.get(Team, team_id)
        assert task is not None and team is not None
        assert task.status == "pending"
        assert task.attempt_count == 0
        assert team.world_memory_revision == 0
        assert session.scalar(
            select(func.count())
            .select_from(Task)
            .where(Task.team_id == team_id, Task.task_type == "apply_decay")
        ) == 1
        assert session.scalar(
            select(func.count())
            .select_from(ConfidenceChange)
            .where(ConfidenceChange.team_id == team_id)
        ) == 0


def test_retry_required_retries_with_capped_exponential_backoff(
    session_factory: sessionmaker[Session],
    snapshot_store: SnapshotStore,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    team_id = _seed_team(session_factory)
    _fixed_clock(monkeypatch)
    outcomes = iter(
        [SimpleNamespace(outcome="retry_required"), SimpleNamespace(
            outcome="created", task_id=uuid4()
        )]
    )
    calls = 0

    def fake_creator(*_args: Any, **_kwargs: Any) -> Any:
        nonlocal calls
        calls += 1
        return next(outcomes)

    monkeypatch.setattr(
        scheduler, "create_apply_decay_task_with_retry", fake_creator
    )
    delays: list[float] = []
    report = scheduler.run_decay_schedule_tick(
        session_factory,
        snapshot_store,
        scheduler.DecayScheduleConfig(
            max_team_retries=2,
            backoff_base_seconds=0.25,
            backoff_cap_seconds=0.3,
        ),
        _active_principals(team_id),
        sleeper=delays.append,
    )
    result = report.team_results[0]
    assert result.outcome == "created"
    assert result.attempts == calls == 2
    assert delays == [0.25]


@pytest.mark.parametrize("sqlstate", ["40001", "40P01"])
def test_sqlstate_transient_error_retries_with_injected_sleeper(
    session_factory: sessionmaker[Session],
    snapshot_store: SnapshotStore,
    monkeypatch: pytest.MonkeyPatch,
    sqlstate: str,
) -> None:
    team_id = _seed_team(session_factory)
    _fixed_clock(monkeypatch)
    class FakeDriverError(Exception):
        def __init__(self, state: str) -> None:
            super().__init__("serialization failure")
            self.sqlstate = state

    transient = DBAPIError(
        "statement", {}, FakeDriverError(sqlstate)
    )
    outcomes = iter([transient, SimpleNamespace(outcome="created", task_id=uuid4())])
    calls = 0

    def fake_creator(*_args: Any, **_kwargs: Any) -> Any:
        nonlocal calls
        calls += 1
        value = next(outcomes)
        if isinstance(value, DBAPIError):
            raise value
        return value

    monkeypatch.setattr(
        scheduler, "create_apply_decay_task_with_retry", fake_creator
    )
    delays: list[float] = []
    report = scheduler.run_decay_schedule_tick(
        session_factory,
        snapshot_store,
        scheduler.DecayScheduleConfig(),
        _active_principals(team_id),
        sleeper=delays.append,
    )
    result = report.team_results[0]
    assert result.outcome == "created"
    assert result.attempts == calls == 2
    assert delays == [0.25]


def test_retry_exhaustion_and_rejection_are_not_retried(
    session_factory: sessionmaker[Session],
    snapshot_store: SnapshotStore,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    team_id = _seed_team(session_factory)
    _fixed_clock(monkeypatch)
    calls = 0

    def exhaust(*_args: Any, **_kwargs: Any) -> Any:
        nonlocal calls
        calls += 1
        return SimpleNamespace(outcome="retry_required")

    monkeypatch.setattr(scheduler, "create_apply_decay_task_with_retry", exhaust)
    delays: list[float] = []
    exhausted = scheduler.run_decay_schedule_tick(
        session_factory,
        snapshot_store,
        scheduler.DecayScheduleConfig(max_team_retries=2),
        _active_principals(team_id),
        sleeper=delays.append,
    )
    assert exhausted.team_results[0].outcome == "retry_exhausted"
    assert exhausted.team_results[0].attempts == calls == 3
    assert delays == [0.25, 0.5]
    assert exhausted.all_ok is False

    rejection_event_id = uuid4()
    rejection_calls = 0

    def reject(*_args: Any, **_kwargs: Any) -> Any:
        nonlocal rejection_calls
        rejection_calls += 1
        return SimpleNamespace(
            outcome="rejected",
            task_id=None,
            rejection_reason="decay_manifest_overflow",
            rejection_event_id=rejection_event_id,
        )

    monkeypatch.setattr(scheduler, "create_apply_decay_task_with_retry", reject)
    rejected = scheduler.run_decay_schedule_tick(
        session_factory,
        snapshot_store,
        scheduler.DecayScheduleConfig(max_team_retries=3),
        _active_principals(team_id),
        sleeper=delays.append,
    )
    result = rejected.team_results[0]
    assert result.outcome == "rejected"
    assert result.rejection_reason == "decay_manifest_overflow"
    assert result.rejection_event_id == rejection_event_id
    assert result.attempts == rejection_calls == 1


def test_two_concurrent_ticks_create_once_and_replay_once(
    session_factory: sessionmaker[Session],
    snapshot_store: SnapshotStore,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    team_id = _seed_team(session_factory)
    _fixed_clock(monkeypatch)
    barrier = Barrier(2)
    real_creator = scheduler.create_apply_decay_task_with_retry

    def synchronized_creator(*args: Any, **kwargs: Any) -> Any:
        barrier.wait(timeout=15)
        return real_creator(*args, **kwargs)

    monkeypatch.setattr(
        scheduler, "create_apply_decay_task_with_retry", synchronized_creator
    )
    config = scheduler.DecayScheduleConfig()
    principals = _active_principals(team_id)

    def tick() -> scheduler.DecayScheduleTickReport:
        return scheduler.run_decay_schedule_tick(
            session_factory, snapshot_store, config, principals
        )

    with ThreadPoolExecutor(max_workers=2) as pool:
        reports = list(pool.map(lambda _index: tick(), range(2)))

    results = [report.team_results[0] for report in reports]
    assert sorted(item.outcome for item in results) == ["created", "replayed"]
    assert results[0].task_id == results[1].task_id
    assert _count(
        session_factory,
        Task,
        Task.team_id == team_id,
        Task.task_type == "apply_decay",
    ) == 1


def test_report_is_json_serializable_counts_sum_and_all_ok_is_accurate(
    session_factory: sessionmaker[Session],
    snapshot_store: SnapshotStore,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _fixed_clock(monkeypatch)
    good = _seed_team(session_factory)
    bad_owner = _seed_team(session_factory)
    other = uuid4()
    principals = {
        good: _principal(good, "apply_decay"),
        bad_owner: _principal(other, "apply_decay"),
    }
    report = scheduler.run_decay_schedule_tick(
        session_factory, snapshot_store, scheduler.DecayScheduleConfig(),
        principals,
    )
    data = report.to_json_dict()

    json.dumps(data)
    assert sum(data["counts"].values()) == data["total_candidates"] == 2
    assert data["counts"]["created"] == 1
    assert data["counts"]["error"] == 1
    assert report.all_ok is False
    assert report.to_json_dict()["all_ok"] is False


def test_scheduler_module_has_no_runtime_executor_or_dispatcher_imports() -> None:
    module_path = Path(scheduler.__file__)
    tree = ast.parse(module_path.read_text(encoding="utf-8"))
    imported: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported.extend(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module is not None:
            imported.append(node.module)
            imported.extend(alias.name for alias in node.names)
    prohibited = ("TaskRuntime", "decay_executor", "world_memory", "TaskDispatcher")
    assert not any(
        name == forbidden or forbidden in name.split(".")
        for name in imported
        for forbidden in prohibited
    )
