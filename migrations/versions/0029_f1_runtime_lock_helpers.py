"""Install owner-controlled SECURITY DEFINER row-lock helpers for F1."""

from __future__ import annotations

from typing import Sequence

from alembic import op

revision: str = "0029_f1_runtime_lock_helpers"
down_revision: str | None = "0028_rw4_ku_claim_attribution"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_FUNCTIONS = (
    ("lock_signal_mode", "uuid, text"),
    ("lock_event", "uuid, boolean"),
    ("lock_team_policy", "uuid, integer, boolean"),
    ("lock_team_policies", "uuid"),
    ("lock_knowledge_quality_assessment", "uuid, uuid"),
    ("lock_knowledge_revalidation_assessment", "uuid, uuid"),
    ("lock_knowledge_lifecycle_assessment", "uuid, uuid"),
)


def upgrade() -> None:
    op.execute("CREATE SCHEMA watch_runtime_locks AUTHORIZATION watch_owner")
    op.execute("REVOKE ALL ON SCHEMA watch_runtime_locks FROM PUBLIC")

    op.execute(
        """
        CREATE FUNCTION watch_runtime_locks.lock_signal_mode(
            p_id uuid, p_lock_mode text
        )
        RETURNS SETOF public.signals
        LANGUAGE plpgsql SECURITY DEFINER
        SET search_path = pg_catalog, public
        AS $function$
        BEGIN
            IF p_lock_mode = 'update' THEN
                RETURN QUERY
                SELECT * FROM public.signals WHERE id = p_id FOR UPDATE;
            ELSIF p_lock_mode = 'no_key_update' THEN
                RETURN QUERY
                SELECT * FROM public.signals WHERE id = p_id FOR NO KEY UPDATE;
            ELSIF p_lock_mode = 'share' THEN
                RETURN QUERY
                SELECT * FROM public.signals WHERE id = p_id FOR SHARE;
            ELSIF p_lock_mode = 'key_share' THEN
                RETURN QUERY
                SELECT * FROM public.signals WHERE id = p_id FOR KEY SHARE;
            ELSE
                RAISE EXCEPTION 'invalid_signal_lock_mode'
                    USING ERRCODE = '22023';
            END IF;
        END;
        $function$
        """
    )
    op.execute(
        """
        CREATE FUNCTION watch_runtime_locks.lock_event(
            p_id uuid, p_exclusive boolean
        )
        RETURNS SETOF public.events
        LANGUAGE plpgsql SECURITY DEFINER
        SET search_path = pg_catalog, public
        AS $function$
        BEGIN
            IF p_exclusive THEN
                RETURN QUERY
                SELECT * FROM public.events WHERE id = p_id FOR UPDATE;
            ELSE
                RETURN QUERY
                SELECT * FROM public.events WHERE id = p_id FOR SHARE;
            END IF;
        END;
        $function$
        """
    )
    op.execute(
        """
        CREATE FUNCTION watch_runtime_locks.lock_team_policy(
            p_team_id uuid, p_version integer, p_latest boolean
        )
        RETURNS SETOF public.team_policies
        LANGUAGE plpgsql SECURITY DEFINER
        SET search_path = pg_catalog, public
        AS $function$
        BEGIN
            IF p_latest THEN
                RETURN QUERY
                SELECT * FROM public.team_policies
                WHERE team_id = p_team_id
                ORDER BY version DESC
                LIMIT 1
                FOR SHARE;
            ELSE
                RETURN QUERY
                SELECT * FROM public.team_policies
                WHERE team_id = p_team_id AND version = p_version
                FOR SHARE;
            END IF;
        END;
        $function$
        """
    )
    op.execute(
        """
        CREATE FUNCTION watch_runtime_locks.lock_team_policies(p_team_id uuid)
        RETURNS SETOF public.team_policies
        LANGUAGE plpgsql SECURITY DEFINER
        SET search_path = pg_catalog, public
        AS $function$
        BEGIN
            RETURN QUERY
            SELECT * FROM public.team_policies
            WHERE team_id = p_team_id
            ORDER BY id
            FOR SHARE;
        END;
        $function$
        """
    )
    op.execute(
        """
        CREATE FUNCTION watch_runtime_locks.lock_knowledge_quality_assessment(
            p_team_id uuid, p_learning_change_id uuid
        )
        RETURNS SETOF public.knowledge_quality_assessments
        LANGUAGE plpgsql SECURITY DEFINER
        SET search_path = pg_catalog, public
        AS $function$
        BEGIN
            RETURN QUERY
            SELECT * FROM public.knowledge_quality_assessments
            WHERE team_id = p_team_id
              AND learning_change_id = p_learning_change_id
            FOR UPDATE;
        END;
        $function$
        """
    )
    op.execute(
        """
        CREATE FUNCTION watch_runtime_locks.lock_knowledge_revalidation_assessment(
            p_team_id uuid, p_learning_change_id uuid
        )
        RETURNS SETOF public.knowledge_revalidation_assessments
        LANGUAGE plpgsql SECURITY DEFINER
        SET search_path = pg_catalog, public
        AS $function$
        BEGIN
            RETURN QUERY
            SELECT * FROM public.knowledge_revalidation_assessments
            WHERE team_id = p_team_id
              AND learning_change_id = p_learning_change_id
            FOR UPDATE;
        END;
        $function$
        """
    )
    op.execute(
        """
        CREATE FUNCTION watch_runtime_locks.lock_knowledge_lifecycle_assessment(
            p_team_id uuid, p_learning_change_id uuid
        )
        RETURNS SETOF public.knowledge_lifecycle_assessments
        LANGUAGE plpgsql SECURITY DEFINER
        SET search_path = pg_catalog, public
        AS $function$
        BEGIN
            RETURN QUERY
            SELECT * FROM public.knowledge_lifecycle_assessments
            WHERE team_id = p_team_id
              AND learning_change_id = p_learning_change_id
            FOR UPDATE;
        END;
        $function$
        """
    )

    for name, signature in _FUNCTIONS:
        op.execute(
            f"ALTER FUNCTION watch_runtime_locks.{name}({signature}) "
            "OWNER TO watch_owner"
        )
        op.execute(
            f"REVOKE ALL ON FUNCTION watch_runtime_locks.{name}({signature}) "
            "FROM PUBLIC"
        )


def downgrade() -> None:
    for name, signature in reversed(_FUNCTIONS):
        op.execute(f"DROP FUNCTION watch_runtime_locks.{name}({signature})")
    op.execute("DROP SCHEMA watch_runtime_locks")
