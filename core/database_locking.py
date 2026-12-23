"""Database row-lock compatibility for production and disposable test sessions."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, TypeVar
from uuid import UUID

from sqlalchemy import Select, event, select, text
from sqlalchemy.engine import ScalarResult
from sqlalchemy.orm import Session

from core.models import Hypothesis, Task, Team, Thread

_ModelT = TypeVar("_ModelT")
_TEST_LOCK_HELPERS_INFO_KEY = "watch_test_lock_helpers"
_RUNTIME_LOCK_HELPERS_INFO_KEY = "watch_runtime_lock_helpers"
_LOCK_REGISTRY_INFO_KEY = "watch_canonical_row_lock_registry"


class RowLockMode(str, Enum):
    """The four PostgreSQL row-lock strengths."""

    UPDATE = "update"
    NO_KEY_UPDATE = "no_key_update"
    SHARE = "share"
    KEY_SHARE = "key_share"


def _for_update_options(lock_mode: RowLockMode) -> tuple[bool, bool]:
    if not isinstance(lock_mode, RowLockMode):
        raise TypeError("lock_mode_must_be_row_lock_mode")
    return {
        RowLockMode.UPDATE: (False, False),
        RowLockMode.NO_KEY_UPDATE: (False, True),
        RowLockMode.SHARE: (True, False),
        RowLockMode.KEY_SHARE: (True, True),
    }[lock_mode]


def scalar_with_lock(
    session: Session,
    statement: Select[Any],
    *,
    model: type[_ModelT],
    lock_mode: RowLockMode,
    test_lock_sql: str | None = None,
    params: Mapping[str, Any] | None = None,
    runtime_lock_sql: str | None = None,
) -> _ModelT | None:
    """Load one row under an explicit lock and refresh ORM identity-map state.

    The disposable test path calls a fixed database-owned SECURITY DEFINER
    helper supplied by the call site. Both paths use populate_existing so a
    previously loaded object cannot retain stale scalar values after a wait.
    """
    read, key_share = _for_update_options(lock_mode)
    if session.info.get(_TEST_LOCK_HELPERS_INFO_KEY):
        if test_lock_sql is None:
            raise RuntimeError(
                "A fixed disposable lock helper is required for this row"
            )
        locked_statement = (
            select(model)
            .from_statement(text(test_lock_sql))
            .execution_options(populate_existing=True)
        )
        return session.scalar(locked_statement, dict(params or {}))

    if (
        session.info.get(_RUNTIME_LOCK_HELPERS_INFO_KEY)
        and runtime_lock_sql is not None
    ):
        locked_statement = (
            select(model)
            .from_statement(text(runtime_lock_sql))
            .execution_options(populate_existing=True)
        )
        return session.scalar(locked_statement, dict(params or {}))

    return session.scalar(
        statement.with_for_update(read=read, key_share=key_share).execution_options(
            populate_existing=True
        )
    )


def scalars_with_lock(
    session: Session,
    statement: Select[Any],
    *,
    model: type[_ModelT],
    lock_mode: RowLockMode,
    test_lock_sql: str | None = None,
    params: Mapping[str, Any] | None = None,
    runtime_lock_sql: str | None = None,
) -> ScalarResult[_ModelT]:
    """Load a row set under an explicit lock mode and refresh ORM state."""
    read, key_share = _for_update_options(lock_mode)
    if session.info.get(_TEST_LOCK_HELPERS_INFO_KEY):
        if test_lock_sql is None:
            raise RuntimeError(
                "A fixed disposable lock helper is required for these rows"
            )
        locked_statement = (
            select(model)
            .from_statement(text(test_lock_sql))
            .execution_options(populate_existing=True)
        )
        return session.scalars(locked_statement, dict(params or {}))

    if (
        session.info.get(_RUNTIME_LOCK_HELPERS_INFO_KEY)
        and runtime_lock_sql is not None
    ):
        locked_statement = (
            select(model)
            .from_statement(text(runtime_lock_sql))
            .execution_options(populate_existing=True)
        )
        return session.scalars(locked_statement, dict(params or {}))

    return session.scalars(
        statement.with_for_update(read=read, key_share=key_share).execution_options(
            populate_existing=True
        )
    )


def scalar_for_update(
    session: Session,
    statement: Select[Any],
    *,
    model: type[_ModelT],
    read: bool = False,
    test_lock_sql: str | None = None,
    params: Mapping[str, Any] | None = None,
    runtime_lock_sql: str | None = None,
) -> _ModelT | None:
    """Backward-compatible Boolean wrapper for existing callers."""
    return scalar_with_lock(
        session,
        statement,
        model=model,
        lock_mode=RowLockMode.SHARE if read else RowLockMode.UPDATE,
        test_lock_sql=test_lock_sql,
        params=params,
        runtime_lock_sql=runtime_lock_sql,
    )


def scalars_for_update(
    session: Session,
    statement: Select[Any],
    *,
    model: type[_ModelT],
    read: bool = False,
    test_lock_sql: str | None = None,
    params: Mapping[str, Any] | None = None,
    runtime_lock_sql: str | None = None,
) -> ScalarResult[_ModelT]:
    """Backward-compatible Boolean wrapper for existing callers."""
    return scalars_with_lock(
        session,
        statement,
        model=model,
        lock_mode=RowLockMode.SHARE if read else RowLockMode.UPDATE,
        test_lock_sql=test_lock_sql,
        params=params,
        runtime_lock_sql=runtime_lock_sql,
    )



class LockOrderViolation(RuntimeError):
    """Raised when a caller requests locks outside the canonical hierarchy."""


class LockAcquisitionError(RuntimeError):
    """Raised when a requested row is absent or no longer belongs to its parent."""


@dataclass
class _CanonicalLockRegistry:
    """Locks held through one root transaction.

    A savepoint rollback poisons the registry until the root transaction ends.
    The coordinator cannot safely infer which locks remain held after rollback.
    """

    root_transaction: Any
    invalidated: bool = False
    task_id: UUID | None = None
    task: Task | None = None
    team_id: UUID | None = None
    team: Team | None = None
    world_memory_revision_allocated: bool = False
    thread_ids: set[UUID] = field(default_factory=set)
    last_thread_id: UUID | None = None
    hypothesis_ids: set[UUID] = field(default_factory=set)
    last_hypothesis_id: UUID | None = None


def _canonical_lock_registry(session: Session) -> _CanonicalLockRegistry:
    root_transaction = session.get_transaction()
    if root_transaction is None:
        raise LockOrderViolation("canonical_row_locks_require_active_transaction")
    while root_transaction.parent is not None:
        root_transaction = root_transaction.parent
    registry = session.info.get(_LOCK_REGISTRY_INFO_KEY)
    if (
        not isinstance(registry, _CanonicalLockRegistry)
        or registry.root_transaction is not root_transaction
    ):
        registry = _CanonicalLockRegistry(root_transaction=root_transaction)
        session.info[_LOCK_REGISTRY_INFO_KEY] = registry
    if registry.invalidated:
        raise LockOrderViolation(
            "canonical_row_locks_invalidated_by_savepoint_rollback"
        )
    return registry


def _clear_canonical_lock_registry_after_root_end(
    session: Session, transaction: Any
) -> None:
    if transaction.parent is None:
        session.info.pop(_LOCK_REGISTRY_INFO_KEY, None)


def _clear_canonical_lock_registry_after_rollback(
    session: Session, previous_transaction: Any
) -> None:
    if previous_transaction.parent is None:
        session.info.pop(_LOCK_REGISTRY_INFO_KEY, None)
        return

    registry = session.info.get(_LOCK_REGISTRY_INFO_KEY)
    if isinstance(registry, _CanonicalLockRegistry):
        registry.invalidated = True


event.listen(
    Session, "after_transaction_end", _clear_canonical_lock_registry_after_root_end
)
event.listen(
    Session,
    "after_soft_rollback",
    _clear_canonical_lock_registry_after_rollback,
)


def _ordered_unique_ids(ids: Iterable[UUID], *, row_kind: str) -> tuple[UUID, ...]:
    requested = tuple(ids)
    if len(set(requested)) != len(requested):
        raise LockOrderViolation(f"duplicate_{row_kind}_lock_id")
    return tuple(sorted(requested))


def require_locked_task(session: Session, task_id: UUID | None = None) -> Task:
    """Return the refreshed Task registered by this transaction's coordinator."""
    registry = _canonical_lock_registry(session)
    if registry.task is None or registry.task_id is None:
        raise LockOrderViolation("task_row_not_locked_by_coordinator")
    if task_id is not None and registry.task_id != task_id:
        raise LockOrderViolation("requested_task_is_not_the_registered_locked_task")
    return registry.task


def _canonical_scalar_with_lock(
    session: Session,
    statement: Select[Any],
    *,
    model: type[_ModelT],
    lock_mode: RowLockMode,
    test_lock_sql: str,
    params: Mapping[str, Any],
) -> _ModelT | None:
    with session.no_autoflush:
        return scalar_with_lock(
            session,
            statement,
            model=model,
            lock_mode=lock_mode,
            test_lock_sql=test_lock_sql,
            params=params,
        )


class CanonicalLockCoordinator:
    """Acquire Task → Team → sorted Thread → sorted Hypothesis row locks.

    The coordinator deliberately has no Session-wide flush guard. Supported
    writers must call it explicitly before staging protected writes.
    """

    def __init__(self, session: Session) -> None:
        self._session = session

    def lock_task(self, task_id: UUID) -> Task:
        registry = _canonical_lock_registry(self._session)
        if (
            registry.task_id is not None
            or registry.team_id is not None
            or registry.thread_ids
            or registry.hypothesis_ids
        ):
            raise LockOrderViolation("task_lock_must_be_first_and_acquired_once")
        task = _canonical_scalar_with_lock(
            self._session,
            select(Task).where(Task.id == task_id),
            model=Task,
            lock_mode=RowLockMode.UPDATE,
            test_lock_sql="SELECT * FROM watch_test_locks.lock_task(:id)",
            params={"id": task_id},
        )
        if task is None:
            raise LockAcquisitionError("task_not_found")
        registry.task_id = task_id
        registry.task = task
        return task

    def lock_team(self, team_id: UUID) -> Team:
        registry = _canonical_lock_registry(self._session)
        if registry.team_id is not None:
            raise LockOrderViolation("team_lock_already_acquired")
        if registry.thread_ids or registry.hypothesis_ids:
            raise LockOrderViolation("team_lock_must_precede_child_locks")
        if registry.task is not None and registry.task.team_id != team_id:
            raise LockAcquisitionError("task_team_mismatch")
        team = _canonical_scalar_with_lock(
            self._session,
            select(Team).where(Team.id == team_id),
            model=Team,
            lock_mode=RowLockMode.NO_KEY_UPDATE,
            test_lock_sql=(
                "SELECT * FROM watch_test_locks.lock_team_mode(:id, :lock_mode)"
            ),
            params={
                "id": team_id,
                "lock_mode": RowLockMode.NO_KEY_UPDATE.value,
            },
        )
        if team is None:
            raise LockAcquisitionError("team_not_found")
        registry.team_id = team_id
        registry.team = team
        return team

    def allocate_world_memory_revision(self, team_id: UUID) -> int:
        """Allocate the one Team history revision owned by this transaction."""
        registry = _canonical_lock_registry(self._session)
        team = registry.team
        if (
            registry.team_id != team_id
            or team is None
            or registry.world_memory_revision_allocated
        ):
            raise LockOrderViolation("team_world_memory_revision_not_allocatable")
        team.world_memory_revision += 1
        self._session.flush()
        registry.world_memory_revision_allocated = True
        return team.world_memory_revision

    def lock_threads(self, thread_ids: Iterable[UUID]) -> tuple[Thread, ...]:
        registry = _canonical_lock_registry(self._session)
        if registry.team_id is None:
            raise LockOrderViolation("team_must_be_locked_before_threads")
        if registry.hypothesis_ids:
            raise LockOrderViolation("thread_locks_must_precede_hypothesis_locks")
        ordered_ids = _ordered_unique_ids(thread_ids, row_kind="thread")
        if ordered_ids and registry.last_thread_id is not None:
            if ordered_ids[0] <= registry.last_thread_id:
                raise LockOrderViolation("thread_locks_must_be_acquired_in_uuid_order")

        locked: list[Thread] = []
        for thread_id in ordered_ids:
            if thread_id in registry.thread_ids:
                raise LockOrderViolation("thread_lock_already_acquired")
            thread = _canonical_scalar_with_lock(
                self._session,
                select(Thread).where(
                    Thread.id == thread_id,
                    Thread.team_id == registry.team_id,
                ),
                model=Thread,
                lock_mode=RowLockMode.NO_KEY_UPDATE,
                test_lock_sql=(
                    "SELECT * FROM watch_test_locks.lock_thread_mode("
                    ":id, :team_id, :lock_mode)"
                ),
                params={
                    "id": thread_id,
                    "team_id": registry.team_id,
                    "lock_mode": RowLockMode.NO_KEY_UPDATE.value,
                },
            )
            if thread is None:
                raise LockAcquisitionError("thread_not_found_or_team_mismatch")
            registry.thread_ids.add(thread_id)
            registry.last_thread_id = thread_id
            locked.append(thread)
        return tuple(locked)

    def lock_hypotheses(
        self, hypothesis_ids: Iterable[UUID]
    ) -> tuple[Hypothesis, ...]:
        registry = _canonical_lock_registry(self._session)
        if registry.team_id is None:
            raise LockOrderViolation("team_must_be_locked_before_hypotheses")
        ordered_ids = _ordered_unique_ids(hypothesis_ids, row_kind="hypothesis")
        if ordered_ids and not registry.thread_ids:
            raise LockOrderViolation("threads_must_be_locked_before_hypotheses")
        if ordered_ids and registry.last_hypothesis_id is not None:
            if ordered_ids[0] <= registry.last_hypothesis_id:
                raise LockOrderViolation(
                    "hypothesis_locks_must_be_acquired_in_uuid_order"
                )

        if ordered_ids:
            with self._session.no_autoflush:
                candidates = self._session.execute(
                    select(Hypothesis.id, Hypothesis.thread_id).where(
                        Hypothesis.id.in_(ordered_ids),
                        Hypothesis.team_id == registry.team_id,
                    )
                ).all()
            if len(candidates) != len(ordered_ids):
                raise LockAcquisitionError(
                    "hypothesis_not_found_or_team_mismatch"
                )
            if any(
                thread_id not in registry.thread_ids
                for _, thread_id in candidates
            ):
                raise LockAcquisitionError("hypothesis_thread_not_locked")

        locked: list[Hypothesis] = []
        for hypothesis_id in ordered_ids:
            if hypothesis_id in registry.hypothesis_ids:
                raise LockOrderViolation("hypothesis_lock_already_acquired")
            hypothesis = _canonical_scalar_with_lock(
                self._session,
                select(Hypothesis).where(
                    Hypothesis.id == hypothesis_id,
                    Hypothesis.team_id == registry.team_id,
                ),
                model=Hypothesis,
                lock_mode=RowLockMode.NO_KEY_UPDATE,
                test_lock_sql=(
                    "SELECT * FROM watch_test_locks.lock_hypothesis_mode("
                    ":id, :team_id, :lock_mode)"
                ),
                params={
                    "id": hypothesis_id,
                    "team_id": registry.team_id,
                    "lock_mode": RowLockMode.NO_KEY_UPDATE.value,
                },
            )
            if hypothesis is None:
                raise LockAcquisitionError(
                    "hypothesis_not_found_or_team_mismatch"
                )
            if hypothesis.thread_id not in registry.thread_ids:
                raise LockAcquisitionError("hypothesis_thread_not_locked")
            registry.hypothesis_ids.add(hypothesis_id)
            registry.last_hypothesis_id = hypothesis_id
            locked.append(hypothesis)
        return tuple(locked)

    def require_locked_task(self, task_id: UUID | None = None) -> Task:
        return require_locked_task(self._session, task_id)
