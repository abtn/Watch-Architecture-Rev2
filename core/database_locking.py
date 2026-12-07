"""Database row-lock compatibility for production and disposable test sessions."""

from __future__ import annotations

from collections.abc import Mapping
from enum import Enum
from typing import Any, TypeVar

from sqlalchemy import Select, select, text
from sqlalchemy.engine import ScalarResult
from sqlalchemy.orm import Session

_ModelT = TypeVar("_ModelT")
_TEST_LOCK_HELPERS_INFO_KEY = "watch_test_lock_helpers"


class RowLockMode(str, Enum):
    """The four PostgreSQL row-lock strengths."""

    UPDATE = "update"
    NO_KEY_UPDATE = "no_key_update"
    SHARE = "share"
    KEY_SHARE = "key_share"


def _for_update_options(lock_mode: RowLockMode) -> dict[str, bool]:
    if not isinstance(lock_mode, RowLockMode):
        raise TypeError("lock_mode_must_be_row_lock_mode")
    return {
        RowLockMode.UPDATE: {"read": False, "key_share": False},
        RowLockMode.NO_KEY_UPDATE: {"read": False, "key_share": True},
        RowLockMode.SHARE: {"read": True, "key_share": False},
        RowLockMode.KEY_SHARE: {"read": True, "key_share": True},
    }[lock_mode]


def scalar_with_lock(
    session: Session,
    statement: Select[Any],
    *,
    model: type[_ModelT],
    lock_mode: RowLockMode,
    test_lock_sql: str | None = None,
    params: Mapping[str, Any] | None = None,
) -> _ModelT | None:
    """Load one row under an explicit lock and refresh ORM identity-map state.

    The disposable test path calls a fixed database-owned SECURITY DEFINER
    helper supplied by the call site. Both paths use populate_existing so a
    previously loaded object cannot retain stale scalar values after a wait.
    """
    options = _for_update_options(lock_mode)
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

    return session.scalar(
        statement.with_for_update(**options).execution_options(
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
) -> ScalarResult[_ModelT]:
    """Load a row set under an explicit lock mode and refresh ORM state."""
    options = _for_update_options(lock_mode)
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

    return session.scalars(
        statement.with_for_update(**options).execution_options(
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
) -> _ModelT | None:
    """Backward-compatible Boolean wrapper for existing callers."""
    return scalar_with_lock(
        session,
        statement,
        model=model,
        lock_mode=RowLockMode.SHARE if read else RowLockMode.UPDATE,
        test_lock_sql=test_lock_sql,
        params=params,
    )


def scalars_for_update(
    session: Session,
    statement: Select[Any],
    *,
    model: type[_ModelT],
    read: bool = False,
    test_lock_sql: str | None = None,
    params: Mapping[str, Any] | None = None,
) -> ScalarResult[_ModelT]:
    """Backward-compatible Boolean wrapper for existing callers."""
    return scalars_with_lock(
        session,
        statement,
        model=model,
        lock_mode=RowLockMode.SHARE if read else RowLockMode.UPDATE,
        test_lock_sql=test_lock_sql,
        params=params,
    )
