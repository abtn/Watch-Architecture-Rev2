"""Add immutable Task-attributed Thread reactivation Event history."""

from __future__ import annotations

from typing import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.engine import Connection

revision: str = "0027_rw4_5_thread_reactivated_event"
down_revision: str | None = "0026_rw5_decay_schema"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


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
            "RW4-5 migration requires the non-login, non-superuser watch_owner role"
        )


def upgrade() -> None:
    connection = op.get_bind()
    _assert_watch_owner(connection)
    connection.exec_driver_sql(
        "LOCK TABLE public.events IN ACCESS EXCLUSIVE MODE NOWAIT"
    )
    duplicate = connection.execute(
        sa.text(
            """
            SELECT task_id, count(*) AS event_count
            FROM public.events
            WHERE type = 'thread_reactivated'
            GROUP BY task_id
            HAVING count(*) > 1
            ORDER BY task_id
            LIMIT 1
            """
        )
    ).one_or_none()
    if duplicate is not None:
        raise RuntimeError(
            "RW4-5 migration found multiple thread_reactivated Events "
            f"for Task {duplicate[0]} ({duplicate[1]} rows)"
        )

    connection.exec_driver_sql(
        """
        CREATE UNIQUE INDEX uq_events_thread_reactivated_task
        ON public.events USING btree (task_id)
        WHERE type = 'thread_reactivated'
        """
    )
    connection.exec_driver_sql(
        """
        CREATE FUNCTION public.protect_rw4_thread_reactivated_event()
        RETURNS trigger
        LANGUAGE plpgsql VOLATILE SECURITY INVOKER
        SET search_path = pg_catalog
        AS $function$
        BEGIN
            IF TG_OP = 'DELETE' AND OLD.type = 'thread_reactivated' THEN
                RAISE EXCEPTION 'thread reactivation Events are immutable'
                    USING ERRCODE = '55000';
            END IF;

            IF TG_OP = 'UPDATE'
               AND (
                   OLD.type = 'thread_reactivated'
                   OR NEW.type = 'thread_reactivated'
               )
            THEN
                RAISE EXCEPTION 'thread reactivation Events are immutable'
                    USING ERRCODE = '55000';
            END IF;

            IF TG_OP = 'DELETE' THEN
                RETURN OLD;
            END IF;
            RETURN NEW;
        END;
        $function$
        """
    )
    connection.exec_driver_sql(
        "REVOKE ALL ON FUNCTION "
        "public.protect_rw4_thread_reactivated_event() FROM PUBLIC"
    )
    connection.exec_driver_sql(
        "ALTER FUNCTION public.protect_rw4_thread_reactivated_event() "
        "OWNER TO watch_owner"
    )
    connection.exec_driver_sql(
        """
        CREATE TRIGGER trg_events_rw4_thread_reactivated_immutable
        BEFORE UPDATE OR DELETE ON public.events
        FOR EACH ROW
        EXECUTE FUNCTION public.protect_rw4_thread_reactivated_event()
        """
    )


def downgrade() -> None:
    connection = op.get_bind()
    _assert_watch_owner(connection)
    connection.exec_driver_sql(
        "LOCK TABLE public.events IN ACCESS EXCLUSIVE MODE NOWAIT"
    )
    connection.exec_driver_sql(
        "DROP TRIGGER trg_events_rw4_thread_reactivated_immutable "
        "ON public.events"
    )
    connection.exec_driver_sql(
        "DROP FUNCTION public.protect_rw4_thread_reactivated_event()"
    )
    connection.exec_driver_sql(
        "DROP INDEX public.uq_events_thread_reactivated_task"
    )
