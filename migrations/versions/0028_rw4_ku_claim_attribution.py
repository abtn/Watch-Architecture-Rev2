"""Add immutable RW-4-KU claim-level attribution records."""

from __future__ import annotations

from typing import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.engine import Connection

revision: str = "0028_rw4_ku_claim_attribution"
down_revision: str | None = "0027_rw4_5_thread_reactivated_event"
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
            "RW-4-KU migration requires the non-login, "
            "non-superuser watch_owner role"
        )


def _create_immutable_function(connection: Connection) -> None:
    connection.exec_driver_sql(
        """
        CREATE FUNCTION public.protect_rw4_ku_immutable_records()
        RETURNS trigger
        LANGUAGE plpgsql VOLATILE SECURITY INVOKER
        SET search_path = pg_catalog
        AS $function$
        BEGIN
            RAISE EXCEPTION 'RW-4-KU attribution records are immutable'
                USING ERRCODE = '55000';
        END;
        $function$
        """
    )
    connection.exec_driver_sql(
        "REVOKE ALL ON FUNCTION "
        "public.protect_rw4_ku_immutable_records() FROM PUBLIC"
    )
    connection.exec_driver_sql(
        "ALTER FUNCTION public.protect_rw4_ku_immutable_records() "
        "OWNER TO watch_owner"
    )


def _create_immutable_triggers(connection: Connection) -> None:
    for table_name in (
        "task_knowledge_references",
        "knowledge_use_assessments",
    ):
        connection.exec_driver_sql(
            f"""
            CREATE TRIGGER trg_{table_name}_immutable
            BEFORE UPDATE OR DELETE ON public.{table_name}
            FOR EACH ROW
            EXECUTE FUNCTION public.protect_rw4_ku_immutable_records()
            """
        )
        connection.exec_driver_sql(
            f"""
            CREATE TRIGGER trg_{table_name}_no_truncate
            BEFORE TRUNCATE ON public.{table_name}
            FOR EACH STATEMENT
            EXECUTE FUNCTION public.protect_rw4_ku_immutable_records()
            """
        )


def _apply_privileges(connection: Connection) -> None:
    connection.exec_driver_sql(
        "REVOKE ALL ON TABLE public.task_knowledge_references, "
        "public.knowledge_use_assessments FROM PUBLIC"
    )
    connection.exec_driver_sql(
        "ALTER TABLE public.task_knowledge_references OWNER TO watch_owner"
    )
    connection.exec_driver_sql(
        "ALTER TABLE public.knowledge_use_assessments OWNER TO watch_owner"
    )
    for role_name in ("watch_runtime", "watch_test_app"):
        role_exists = connection.scalar(
            sa.text(
                "SELECT EXISTS (SELECT 1 FROM pg_catalog.pg_roles "
                "WHERE rolname = :role_name)"
            ),
            {"role_name": role_name},
        )
        if not role_exists:
            continue
        connection.exec_driver_sql(
            "REVOKE ALL ON TABLE public.task_knowledge_references, "
            "public.knowledge_use_assessments "
            f"FROM {role_name}"
        )
        connection.exec_driver_sql(
            "GRANT SELECT ON TABLE public.task_knowledge_references, "
            "public.knowledge_use_assessments "
            f"TO {role_name}"
        )


def upgrade() -> None:
    connection = op.get_bind()
    _assert_watch_owner(connection)
    connection.exec_driver_sql(
        "LOCK TABLE public.teams, public.tasks, public.events, "
        "public.outcomes, public.knowledge_items, public.learning_changes "
        "IN ACCESS EXCLUSIVE MODE NOWAIT"
    )

    connection.exec_driver_sql(
        """
        CREATE TABLE public.task_knowledge_references (
            id UUID NOT NULL,
            team_id UUID NOT NULL,
            task_id UUID NOT NULL,
            context_event_id UUID NOT NULL,
            context_snapshot_ref VARCHAR NOT NULL,
            context_content_hash VARCHAR NOT NULL,
            claim_id VARCHAR(128) NOT NULL,
            claim_text_hash VARCHAR NOT NULL,
            knowledge_item_id UUID NOT NULL,
            knowledge_item_version INTEGER NOT NULL,
            knowledge_item_content_hash VARCHAR NOT NULL,
            content_hash_scheme VARCHAR NOT NULL,
            origin_learning_change_id UUID NOT NULL,
            current_learning_change_id UUID NOT NULL,
            chunk_id UUID NOT NULL,
            chunk_hash VARCHAR NOT NULL,
            created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            CONSTRAINT pk_task_knowledge_references PRIMARY KEY (id),
            CONSTRAINT fk_tkr_team FOREIGN KEY (team_id)
                REFERENCES public.teams (id)
                ON UPDATE RESTRICT ON DELETE RESTRICT,
            CONSTRAINT fk_tkr_task_team FOREIGN KEY (task_id, team_id)
                REFERENCES public.tasks (id, team_id)
                ON UPDATE RESTRICT ON DELETE RESTRICT,
            CONSTRAINT fk_tkr_context_event_task
                FOREIGN KEY (context_event_id, task_id)
                REFERENCES public.events (id, task_id)
                ON UPDATE RESTRICT ON DELETE RESTRICT,
            CONSTRAINT fk_tkr_knowledge_item_team
                FOREIGN KEY (knowledge_item_id, team_id)
                REFERENCES public.knowledge_items (id, team_id)
                ON UPDATE RESTRICT ON DELETE RESTRICT,
            CONSTRAINT fk_tkr_origin_change_team
                FOREIGN KEY (origin_learning_change_id, team_id)
                REFERENCES public.learning_changes (id, team_id)
                ON UPDATE RESTRICT ON DELETE RESTRICT,
            CONSTRAINT fk_tkr_current_change_team
                FOREIGN KEY (current_learning_change_id, team_id)
                REFERENCES public.learning_changes (id, team_id)
                ON UPDATE RESTRICT ON DELETE RESTRICT,
            CONSTRAINT uq_task_knowledge_references_id_team
                UNIQUE (id, team_id),
            CONSTRAINT uq_tkr_task_claim_item
                UNIQUE (task_id, claim_id, knowledge_item_id),
            CONSTRAINT ck_tkr_context_snapshot_ref
                CHECK (
                    context_snapshot_ref ~ '^snap://sha256/[0-9a-f]{64}$'
                ),
            CONSTRAINT ck_tkr_context_content_hash
                CHECK (context_content_hash ~ '^sha256:[0-9a-f]{64}$'),
            CONSTRAINT ck_tkr_context_hash_pair
                CHECK (
                    split_part(context_snapshot_ref, '/', 4) =
                    split_part(context_content_hash, ':', 2)
                ),
            CONSTRAINT ck_tkr_claim_id
                CHECK (length(btrim(claim_id)) > 0),
            CONSTRAINT ck_tkr_claim_text_hash
                CHECK (claim_text_hash ~ '^sha256:[0-9a-f]{64}$'),
            CONSTRAINT ck_tkr_item_version
                CHECK (knowledge_item_version >= 1),
            CONSTRAINT ck_tkr_item_content_hash
                CHECK (
                    knowledge_item_content_hash ~ '^sha256:[0-9a-f]{64}$'
                ),
            CONSTRAINT ck_tkr_content_hash_scheme
                CHECK (length(btrim(content_hash_scheme)) > 0),
            CONSTRAINT ck_tkr_chunk_hash
                CHECK (chunk_hash ~ '^sha256:[0-9a-f]{64}$')
        )
        """
    )

    connection.exec_driver_sql(
        """
        CREATE TABLE public.knowledge_use_assessments (
            id UUID NOT NULL,
            team_id UUID NOT NULL,
            task_id UUID NOT NULL,
            outcome_id UUID NOT NULL,
            task_knowledge_reference_id UUID NOT NULL,
            context_event_id UUID NOT NULL,
            context_snapshot_ref VARCHAR NOT NULL,
            context_content_hash VARCHAR NOT NULL,
            knowledge_item_id UUID NOT NULL,
            knowledge_item_version INTEGER NOT NULL,
            knowledge_item_content_hash VARCHAR NOT NULL,
            content_hash_scheme VARCHAR NOT NULL,
            origin_learning_change_id UUID NOT NULL,
            current_learning_change_id UUID NOT NULL,
            assessor_id VARCHAR(128) NOT NULL,
            idempotency_key VARCHAR(128) NOT NULL,
            use_classification VARCHAR(32) NOT NULL,
            rationale TEXT NOT NULL,
            evidence_notes JSONB NOT NULL,
            created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            CONSTRAINT pk_knowledge_use_assessments PRIMARY KEY (id),
            CONSTRAINT fk_kua_team FOREIGN KEY (team_id)
                REFERENCES public.teams (id)
                ON UPDATE RESTRICT ON DELETE RESTRICT,
            CONSTRAINT fk_kua_task_team FOREIGN KEY (task_id, team_id)
                REFERENCES public.tasks (id, team_id)
                ON UPDATE RESTRICT ON DELETE RESTRICT,
            CONSTRAINT fk_kua_outcome_team FOREIGN KEY (outcome_id, team_id)
                REFERENCES public.outcomes (id, team_id)
                ON UPDATE RESTRICT ON DELETE RESTRICT,
            CONSTRAINT fk_kua_reference_team
                FOREIGN KEY (task_knowledge_reference_id, team_id)
                REFERENCES public.task_knowledge_references (id, team_id)
                ON UPDATE RESTRICT ON DELETE RESTRICT,
            CONSTRAINT fk_kua_context_event_task
                FOREIGN KEY (context_event_id, task_id)
                REFERENCES public.events (id, task_id)
                ON UPDATE RESTRICT ON DELETE RESTRICT,
            CONSTRAINT fk_kua_knowledge_item_team
                FOREIGN KEY (knowledge_item_id, team_id)
                REFERENCES public.knowledge_items (id, team_id)
                ON UPDATE RESTRICT ON DELETE RESTRICT,
            CONSTRAINT fk_kua_origin_change_team
                FOREIGN KEY (origin_learning_change_id, team_id)
                REFERENCES public.learning_changes (id, team_id)
                ON UPDATE RESTRICT ON DELETE RESTRICT,
            CONSTRAINT fk_kua_current_change_team
                FOREIGN KEY (current_learning_change_id, team_id)
                REFERENCES public.learning_changes (id, team_id)
                ON UPDATE RESTRICT ON DELETE RESTRICT,
            CONSTRAINT uq_knowledge_use_assessments_id_team
                UNIQUE (id, team_id),
            CONSTRAINT uq_kua_ref_outcome_idempotency
                UNIQUE (
                    task_knowledge_reference_id, outcome_id, idempotency_key
                ),
            CONSTRAINT ck_kua_context_snapshot_ref
                CHECK (
                    context_snapshot_ref ~ '^snap://sha256/[0-9a-f]{64}$'
                ),
            CONSTRAINT ck_kua_context_content_hash
                CHECK (context_content_hash ~ '^sha256:[0-9a-f]{64}$'),
            CONSTRAINT ck_kua_context_hash_pair
                CHECK (
                    split_part(context_snapshot_ref, '/', 4) =
                    split_part(context_content_hash, ':', 2)
                ),
            CONSTRAINT ck_kua_item_version
                CHECK (knowledge_item_version >= 1),
            CONSTRAINT ck_kua_item_content_hash
                CHECK (
                    knowledge_item_content_hash ~ '^sha256:[0-9a-f]{64}$'
                ),
            CONSTRAINT ck_kua_content_hash_scheme
                CHECK (length(btrim(content_hash_scheme)) > 0),
            CONSTRAINT ck_kua_assessor_id
                CHECK (length(btrim(assessor_id)) > 0),
            CONSTRAINT ck_kua_idempotency_key
                CHECK (length(btrim(idempotency_key)) > 0),
            CONSTRAINT ck_kua_use_classification
                CHECK (
                    use_classification IN (
                        'qualifying_applied',
                        'qualifying_not_applied',
                        'non_qualifying',
                        'indeterminate'
                    )
                ),
            CONSTRAINT ck_kua_rationale
                CHECK (length(btrim(rationale)) > 0),
            CONSTRAINT ck_kua_evidence_notes
                CHECK (jsonb_typeof(evidence_notes) = 'object')
        )
        """
    )

    _create_immutable_function(connection)
    _create_immutable_triggers(connection)
    _apply_privileges(connection)


def downgrade() -> None:
    connection = op.get_bind()
    _assert_watch_owner(connection)
    connection.exec_driver_sql(
        "LOCK TABLE public.teams, public.tasks, public.events, "
        "public.outcomes, public.knowledge_items, public.learning_changes, "
        "public.knowledge_use_assessments, public.task_knowledge_references "
        "IN ACCESS EXCLUSIVE MODE NOWAIT"
    )

    connection.exec_driver_sql(
        "DROP TRIGGER trg_knowledge_use_assessments_no_truncate "
        "ON public.knowledge_use_assessments"
    )
    connection.exec_driver_sql(
        "DROP TRIGGER trg_knowledge_use_assessments_immutable "
        "ON public.knowledge_use_assessments"
    )
    connection.exec_driver_sql(
        "DROP TRIGGER trg_task_knowledge_references_no_truncate "
        "ON public.task_knowledge_references"
    )
    connection.exec_driver_sql(
        "DROP TRIGGER trg_task_knowledge_references_immutable "
        "ON public.task_knowledge_references"
    )
    connection.exec_driver_sql(
        "DROP TABLE public.knowledge_use_assessments"
    )
    connection.exec_driver_sql(
        "DROP TABLE public.task_knowledge_references"
    )
    connection.exec_driver_sql(
        "DROP FUNCTION public.protect_rw4_ku_immutable_records()"
    )
