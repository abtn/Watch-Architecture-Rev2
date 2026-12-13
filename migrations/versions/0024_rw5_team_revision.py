"""Add the canonical per-Team world-memory revision watermark."""

from __future__ import annotations

from typing import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.engine import Connection

revision: str = "0024_rw5_team_revision"
down_revision: str | None = "0023_rw4_knowledge_chunk_signal_guard"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_CONSTRAINT = "ck_teams_world_memory_revision_nonnegative"


def _assert_watch_owner(connection: Connection) -> None:
    current_user = connection.scalar(sa.text("SELECT current_user"))
    owner = connection.execute(
        sa.text(
            "SELECT rolcanlogin, rolsuper FROM pg_catalog.pg_roles "
            "WHERE rolname = 'watch_owner'"
        )
    ).one_or_none()
    if current_user != "watch_owner" or owner is None or owner[0] or owner[1]:
        raise RuntimeError(
            "RW-5 Team revision migration requires the non-login, "
            "non-superuser watch_owner role; run Alembic through watch_migrator"
        )


def upgrade() -> None:
    connection = op.get_bind()
    connection.exec_driver_sql(
        "LOCK TABLE public.teams IN ACCESS EXCLUSIVE MODE NOWAIT;"
    )
    _assert_watch_owner(connection)
    connection.exec_driver_sql(
        "ALTER TABLE public.teams "
        "ADD COLUMN world_memory_revision BIGINT NOT NULL DEFAULT 0, "
        "ADD CONSTRAINT ck_teams_world_memory_revision_nonnegative "
        "CHECK (world_memory_revision >= 0)"
    )


def downgrade() -> None:
    connection = op.get_bind()
    connection.exec_driver_sql(
        "LOCK TABLE public.teams IN ACCESS EXCLUSIVE MODE NOWAIT;"
    )
    _assert_watch_owner(connection)
    connection.exec_driver_sql(
        "ALTER TABLE public.teams "
        "DROP CONSTRAINT ck_teams_world_memory_revision_nonnegative, "
        "DROP COLUMN world_memory_revision"
    )
