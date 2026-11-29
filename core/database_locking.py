"""Database row-lock compatibility for the disposable least-privilege test role.

Production sessions keep issuing native SELECT ... FOR UPDATE/SHARE. Only
sessions explicitly marked by the bounded test fixture use fixed,
SECURITY DEFINER lock functions installed in a disposable database.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, TypeVar

from sqlalchemy import Select, select, text
from sqlalchemy.orm import Session
from sqlalchemy.sql.elements import TextClause

_ModelT = TypeVar("_ModelT")
_TEST_LOCK_HELPERS_INFO_KEY = "watch_test_lock_helpers"


def scalar_for_update(
    session: Session,
    statement: Select[Any],
    *,
    model: type[_ModelT],
    read: bool = False,
    test_lock_sql: str | None = None,
    params: Mapping[str, object] | None = None,
) -> _ModelT | None:
    """Load one row while preserving its requested lock mode.

    The test-only path delegates the row lock to a fixed database-owned
    SECURITY DEFINER function, then maps its returned composite row to the
    requested ORM model. No caller-supplied relation or SQL identifier exists.
    """
    if session.info.get(_TEST_LOCK_HELPERS_INFO_KEY):
        if test_lock_sql is None:
            raise RuntimeError(
                "A fixed disposable lock helper is required for this row"
            )
        helper_statement: TextClause = text(test_lock_sql)
        return session.scalar(
            select(model).from_statement(helper_statement),
            dict(params or {}),
        )

    return session.scalar(statement.with_for_update(read=read))


def scalars_for_update(
    session: Session,
    statement: Select[Any],
    *,
    model: type[_ModelT],
    read: bool = False,
    test_lock_sql: str | None = None,
    params: Mapping[str, object] | None = None,
) -> Any:
    """Load an ordered row set while preserving its requested lock mode."""
    if session.info.get(_TEST_LOCK_HELPERS_INFO_KEY):
        if test_lock_sql is None:
            raise RuntimeError(
                "A fixed disposable lock helper is required for these rows"
            )
        return session.scalars(
            select(model).from_statement(text(test_lock_sql)),
            dict(params or {}),
        )

    return session.scalars(statement.with_for_update(read=read))
