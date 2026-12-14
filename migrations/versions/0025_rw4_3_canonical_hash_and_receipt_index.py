"""Persist immutable Team/hash canonical Signal arbitration and receipt uniqueness."""

from __future__ import annotations

from typing import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.engine import Connection

revision: str = "0025_rw4_3_canonical_hash_and_receipt_index"
down_revision: str | None = "0024_rw5_team_revision"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_CANONICAL_FUNCTIONS = (
    "attest_rw4_team_canonical_signal_insert",
    "protect_rw4_team_canonical_signal",
    "reject_rw4_team_canonical_signal_truncate",
)
_RECEIPT_FUNCTION = "protect_rw4_triage_assessment_receipt"
_TRIGGER_FUNCTIONS = {
    "trg_team_canonical_signals_attest_insert":
        "attest_rw4_team_canonical_signal_insert",
    "trg_team_canonical_signals_immutable":
        "protect_rw4_team_canonical_signal",
    "trg_team_canonical_signals_no_truncate":
        "reject_rw4_team_canonical_signal_truncate",
    "trg_events_rw4_triage_assessment_immutable":
        "protect_rw4_triage_assessment_receipt",
}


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
            "RW4-3 PR 1 migration requires the non-login, non-superuser "
            "watch_owner role; run Alembic through watch_migrator"
        )


def _assert_topology(connection: Connection, relations: tuple[str, ...]) -> None:
    partitioned = connection.execute(
        sa.text(
            """
            SELECT relation.relname
            FROM pg_catalog.pg_partitioned_table AS partitioned
            JOIN pg_catalog.pg_class AS relation
              ON relation.oid = partitioned.partrelid
            JOIN pg_catalog.pg_namespace AS namespace
              ON namespace.oid = relation.relnamespace
            WHERE namespace.nspname = 'public'
              AND relation.relname = ANY(:relations)
            ORDER BY relation.relname
            """
        ),
        {"relations": list(relations)},
    ).scalars().all()
    inherited = connection.execute(
        sa.text(
            """
            SELECT DISTINCT parent.relname || ' -> ' || child.relname
            FROM pg_catalog.pg_inherits AS inheritance
            JOIN pg_catalog.pg_class AS parent
              ON parent.oid = inheritance.inhparent
            JOIN pg_catalog.pg_namespace AS parent_namespace
              ON parent_namespace.oid = parent.relnamespace
            JOIN pg_catalog.pg_class AS child
              ON child.oid = inheritance.inhrelid
            JOIN pg_catalog.pg_namespace AS child_namespace
              ON child_namespace.oid = child.relnamespace
            WHERE (parent_namespace.nspname = 'public'
                   AND parent.relname = ANY(:relations))
               OR (child_namespace.nspname = 'public'
                   AND child.relname = ANY(:relations))
            ORDER BY 1
            """
        ),
        {"relations": list(relations)},
    ).scalars().all()
    if partitioned or inherited:
        raise RuntimeError(
            "RW4-3 migration refuses partitioned or inherited protected relations; "
            f"partitioned={list(partitioned)}, inherited={list(inherited)}"
        )


def _create_functions(connection: Connection) -> None:
    definitions = (
        r"""
        CREATE FUNCTION public.attest_rw4_team_canonical_signal_insert()
        RETURNS trigger
        LANGUAGE plpgsql VOLATILE SECURITY DEFINER
        SET search_path = pg_catalog
        AS $function$
        DECLARE
            v_task_id uuid;
            v_event_type text;
            v_witness_version smallint;
            v_payload jsonb;
            v_task_team_id uuid;
            v_task_type text;
            v_signal_content_hash text;
        BEGIN
            SELECT intake_event.task_id, intake_event.type,
                   intake_event.intake_witness_version, intake_event.payload
              INTO v_task_id, v_event_type, v_witness_version, v_payload
              FROM public.events AS intake_event
             WHERE intake_event.id = NEW.first_intake_event_id
             FOR SHARE;
            IF NOT FOUND THEN
                RAISE EXCEPTION 'canonical Signal references a missing intake Event'
                    USING ERRCODE = '23503';
            END IF;

            IF v_witness_version IS DISTINCT FROM 1
               OR v_event_type NOT IN ('signal_ingested', 'fetch_no_change')
            THEN
                RAISE EXCEPTION 'canonical Signal requires an attested intake Event'
                    USING ERRCODE = '23514';
            END IF;

            SELECT task.team_id, task.task_type
              INTO v_task_team_id, v_task_type
              FROM public.tasks AS task
             WHERE task.id = v_task_id
             FOR SHARE;
            IF NOT FOUND THEN
                RAISE EXCEPTION 'canonical intake Event references a missing Task'
                    USING ERRCODE = '23503';
            END IF;
            IF v_task_team_id IS DISTINCT FROM NEW.team_id
               OR v_task_type IS DISTINCT FROM 'ingest_source'
            THEN
                RAISE EXCEPTION 'canonical intake Event Task/Team mismatch'
                    USING ERRCODE = '23514';
            END IF;

            SELECT signal.content_hash
              INTO v_signal_content_hash
              FROM public.signals AS signal
             WHERE signal.id = NEW.canonical_signal_id
             FOR SHARE;
            IF NOT FOUND THEN
                RAISE EXCEPTION 'canonical association references a missing Signal'
                    USING ERRCODE = '23503';
            END IF;
            IF v_signal_content_hash IS DISTINCT FROM NEW.content_hash
               OR v_payload ->> 'signal_id'
                    IS DISTINCT FROM NEW.canonical_signal_id::text
               OR v_payload ->> 'content_hash'
                    IS DISTINCT FROM NEW.content_hash
            THEN
                RAISE EXCEPTION 'canonical Signal, hash, and intake Event disagree'
                    USING ERRCODE = '23514';
            END IF;

            NEW.created_at := pg_catalog.clock_timestamp();
            RETURN NEW;
        END;
        $function$
        """,
        r"""
        CREATE FUNCTION public.protect_rw4_team_canonical_signal()
        RETURNS trigger
        LANGUAGE plpgsql VOLATILE SECURITY INVOKER
        SET search_path = pg_catalog
        AS $function$
        BEGIN
            RAISE EXCEPTION 'Team canonical Signal history is immutable'
                USING ERRCODE = '55000';
        END;
        $function$
        """,
        r"""
        CREATE FUNCTION public.reject_rw4_team_canonical_signal_truncate()
        RETURNS trigger
        LANGUAGE plpgsql VOLATILE SECURITY INVOKER
        SET search_path = pg_catalog
        AS $function$
        BEGIN
            RAISE EXCEPTION 'Team canonical Signal history cannot be truncated'
                USING ERRCODE = '55000';
        END;
        $function$
        """,
        r"""
        CREATE FUNCTION public.protect_rw4_triage_assessment_receipt()
        RETURNS trigger
        LANGUAGE plpgsql VOLATILE SECURITY INVOKER
        SET search_path = pg_catalog
        AS $function$
        BEGIN
            IF TG_OP = 'DELETE' THEN
                IF OLD.type = 'triage_signal_assessed' THEN
                    RAISE EXCEPTION 'triage assessment receipts are immutable'
                        USING ERRCODE = '55000';
                END IF;
                RETURN OLD;
            END IF;

            IF OLD.type = 'triage_signal_assessed'
               OR NEW.type = 'triage_signal_assessed'
            THEN
                RAISE EXCEPTION 'triage assessment receipts are immutable'
                    USING ERRCODE = '55000';
            END IF;
            RETURN NEW;
        END;
        $function$
        """,
    )
    for definition in definitions:
        connection.exec_driver_sql(definition)

    for function_name in (*_CANONICAL_FUNCTIONS, _RECEIPT_FUNCTION):
        connection.exec_driver_sql(
            f"ALTER FUNCTION public.{function_name}() OWNER TO watch_owner"
        )
        connection.exec_driver_sql(
            f"REVOKE ALL ON FUNCTION public.{function_name}() FROM PUBLIC"
        )
        for role_name in ("watch_runtime", "watch_test_app"):
            role_exists = connection.scalar(
                sa.text(
                    "SELECT EXISTS (SELECT 1 FROM pg_catalog.pg_roles "
                    "WHERE rolname = :role_name)"
                ),
                {"role_name": role_name},
            )
            if role_exists:
                connection.exec_driver_sql(
                    f"REVOKE ALL ON FUNCTION public.{function_name}() "
                    f"FROM {role_name}"
                )


def _create_triggers(connection: Connection) -> None:
    for statement in (
        """
        CREATE TRIGGER trg_team_canonical_signals_attest_insert
        BEFORE INSERT ON public.team_canonical_signals
        FOR EACH ROW
        EXECUTE FUNCTION public.attest_rw4_team_canonical_signal_insert()
        """,
        """
        CREATE TRIGGER trg_team_canonical_signals_immutable
        BEFORE UPDATE OR DELETE ON public.team_canonical_signals
        FOR EACH ROW
        EXECUTE FUNCTION public.protect_rw4_team_canonical_signal()
        """,
        """
        CREATE TRIGGER trg_team_canonical_signals_no_truncate
        BEFORE TRUNCATE ON public.team_canonical_signals
        FOR EACH STATEMENT
        EXECUTE FUNCTION public.reject_rw4_team_canonical_signal_truncate()
        """,
        """
        CREATE TRIGGER trg_events_rw4_triage_assessment_immutable
        BEFORE UPDATE OR DELETE ON public.events
        FOR EACH ROW
        EXECUTE FUNCTION public.protect_rw4_triage_assessment_receipt()
        """,
    ):
        connection.exec_driver_sql(statement)


def _apply_privileges(connection: Connection) -> None:
    connection.exec_driver_sql(
        "REVOKE ALL ON TABLE public.team_canonical_signals FROM PUBLIC"
    )
    connection.exec_driver_sql(
        "REVOKE INSERT, UPDATE, DELETE, TRUNCATE "
        "ON TABLE public.team_canonical_signals FROM PUBLIC"
    )
    connection.exec_driver_sql(
        "REVOKE INSERT, UPDATE, DELETE, TRUNCATE "
        "ON TABLE public.signal_dispositions FROM PUBLIC"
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
            f"REVOKE INSERT, UPDATE, DELETE, TRUNCATE "
            f"ON TABLE public.team_canonical_signals FROM {role_name}"
        )
        connection.exec_driver_sql(
            f"REVOKE TRUNCATE ON TABLE public.team_canonical_signals FROM {role_name}"
        )
        connection.exec_driver_sql(
            f"GRANT SELECT ON TABLE public.team_canonical_signals TO {role_name}"
        )
        connection.exec_driver_sql(
            f"REVOKE INSERT, UPDATE, DELETE, TRUNCATE "
            f"ON TABLE public.signal_dispositions FROM {role_name}"
        )
        connection.exec_driver_sql(
            f"GRANT SELECT ON TABLE public.signal_dispositions TO {role_name}"
        )

    connection.exec_driver_sql(
        "REVOKE TRUNCATE ON TABLE public.team_canonical_signals "
        "FROM PUBLIC"
    )


def _assert_contract(connection: Connection) -> None:
    _assert_topology(
        connection, ("teams", "signals", "events", "team_canonical_signals")
    )

    relation_owner = connection.scalar(
        sa.text(
            """
            SELECT pg_catalog.pg_get_userbyid(relation.relowner)
            FROM pg_catalog.pg_class AS relation
            JOIN pg_catalog.pg_namespace AS namespace
              ON namespace.oid = relation.relnamespace
            WHERE namespace.nspname = 'public'
              AND relation.relname = 'team_canonical_signals'
            """
        )
    )
    if relation_owner != "watch_owner":
        raise RuntimeError("team_canonical_signals ownership must be watch_owner")

    constraints = set(
        connection.execute(
            sa.text(
                """
                SELECT constraint_row.conname
                FROM pg_catalog.pg_constraint AS constraint_row
                JOIN pg_catalog.pg_class AS relation
                  ON relation.oid = constraint_row.conrelid
                JOIN pg_catalog.pg_namespace AS namespace
                  ON namespace.oid = relation.relnamespace
                WHERE namespace.nspname = 'public'
                  AND relation.relname = 'team_canonical_signals'
                """
            )
        ).scalars()
    )
    expected_constraints = {
        "pk_team_canonical_signals",
        "fk_team_canonical_signals_team",
        "fk_team_canonical_signals_signal",
        "fk_team_canonical_signals_event",
        "ck_team_canonical_signals_content_hash",
        "uq_team_canonical_signals_team_hash",
    }
    if constraints != expected_constraints:
        raise RuntimeError(
            "team_canonical_signals constraint mismatch: "
            f"expected={sorted(expected_constraints)}, actual={sorted(constraints)}"
        )

    foreign_keys = connection.execute(
        sa.text(
            """
            SELECT constraint_row.conname, constraint_row.condeferrable,
                   constraint_row.confupdtype, constraint_row.confdeltype
            FROM pg_catalog.pg_constraint AS constraint_row
            JOIN pg_catalog.pg_class AS relation
              ON relation.oid = constraint_row.conrelid
            JOIN pg_catalog.pg_namespace AS namespace
              ON namespace.oid = relation.relnamespace
            WHERE namespace.nspname = 'public'
              AND relation.relname = 'team_canonical_signals'
              AND constraint_row.contype = 'f'
            ORDER BY constraint_row.conname
            """
        )
    ).all()
    if (
        len(foreign_keys) != 3
        or {row[0] for row in foreign_keys}
        != {
            "fk_team_canonical_signals_team",
            "fk_team_canonical_signals_signal",
            "fk_team_canonical_signals_event",
        }
        or any(row[1] or row[2] != "r" or row[3] != "r" for row in foreign_keys)
    ):
        raise RuntimeError(
            "team_canonical_signals foreign keys must be restrictive and "
            "non-deferrable"
        )

    index_rows = connection.execute(
        sa.text(
            """
            SELECT index_relation.relname, index_row.indisunique,
                   pg_catalog.pg_get_indexdef(index_relation.oid) AS definition
            FROM pg_catalog.pg_index AS index_row
            JOIN pg_catalog.pg_class AS index_relation
              ON index_relation.oid = index_row.indexrelid
            JOIN pg_catalog.pg_class AS table_relation
              ON table_relation.oid = index_row.indrelid
            JOIN pg_catalog.pg_namespace AS namespace
              ON namespace.oid = table_relation.relnamespace
            WHERE namespace.nspname = 'public'
              AND table_relation.relname IN ('team_canonical_signals', 'events')
              AND index_relation.relname IN (
                  'ix_team_canonical_signals_signal_id',
                  'ix_team_canonical_signals_event_id',
                  'uq_events_triage_signal_assessed_task'
              )
            """
        )
    ).mappings().all()
    indexes = {row["relname"]: row for row in index_rows}
    if set(indexes) != {
        "ix_team_canonical_signals_signal_id",
        "ix_team_canonical_signals_event_id",
        "uq_events_triage_signal_assessed_task",
    }:
        raise RuntimeError("RW4-3 PR 1 supporting index set is incomplete")
    if any(indexes[name]["indisunique"] for name in (
        "ix_team_canonical_signals_signal_id",
        "ix_team_canonical_signals_event_id",
    )):
        raise RuntimeError("Team canonical lookup indexes must be non-unique")
    receipt_index = indexes["uq_events_triage_signal_assessed_task"]
    if (
        not receipt_index["indisunique"]
        or "task_id" not in receipt_index["definition"]
        or "triage_signal_assessed" not in receipt_index["definition"]
    ):
        raise RuntimeError("triage assessment receipt index definition is incorrect")

    trigger_rows = connection.execute(
        sa.text(
            """
            SELECT trigger_row.tgname, function_row.proname,
                   function_row.prosecdef, function_row.provolatile,
                   function_row.proconfig,
                   pg_catalog.pg_get_userbyid(function_row.proowner) AS owner,
                   EXISTS (
                       SELECT 1
                       FROM pg_catalog.aclexplode(
                           COALESCE(
                               function_row.proacl,
                               pg_catalog.acldefault('f', function_row.proowner)
                           )
                       ) AS acl
                       WHERE acl.grantee = 0
                         AND acl.privilege_type = 'EXECUTE'
                   ) AS public_execute
            FROM pg_catalog.pg_trigger AS trigger_row
            JOIN pg_catalog.pg_class AS table_relation
              ON table_relation.oid = trigger_row.tgrelid
            JOIN pg_catalog.pg_namespace AS namespace
              ON namespace.oid = table_relation.relnamespace
            JOIN pg_catalog.pg_proc AS function_row
              ON function_row.oid = trigger_row.tgfoid
            WHERE namespace.nspname = 'public'
              AND NOT trigger_row.tgisinternal
              AND trigger_row.tgname = ANY(:trigger_names)
            """
        ),
        {"trigger_names": list(_TRIGGER_FUNCTIONS)},
    ).mappings().all()
    if {row["tgname"] for row in trigger_rows} != set(_TRIGGER_FUNCTIONS):
        raise RuntimeError("RW4-3 PR 1 trigger set is incomplete")
    for row in trigger_rows:
        function_name = _TRIGGER_FUNCTIONS[row["tgname"]]
        expected_definer = function_name == "attest_rw4_team_canonical_signal_insert"
        if (
            row["proname"] != function_name
            or row["prosecdef"] is not expected_definer
            or row["provolatile"] != "v"
            or row["owner"] != "watch_owner"
            or row["public_execute"]
            or row["proconfig"] is None
            or "search_path=pg_catalog" not in row["proconfig"]
        ):
            raise RuntimeError(
                f"RW4-3 trigger function security contract mismatch: {function_name}"
            )

    for role_name in ("watch_runtime", "watch_test_app"):
        role_exists = connection.scalar(
            sa.text(
                "SELECT EXISTS (SELECT 1 FROM pg_catalog.pg_roles "
                "WHERE rolname = :role_name)"
            ),
            {"role_name": role_name},
        )
        if role_exists:
            for function_name in (*_CANONICAL_FUNCTIONS, _RECEIPT_FUNCTION):
                if connection.scalar(
                    sa.text(
                        "SELECT pg_catalog.has_function_privilege("
                        ":role_name, :function_name, 'EXECUTE')"
                    ),
                    {
                        "role_name": role_name,
                        "function_name": f"public.{function_name}()",
                    },
                ):
                    raise RuntimeError(
                        f"{role_name} must not execute trigger function "
                        f"{function_name}"
                    )

    acl_rows = connection.execute(
        sa.text(
            """
            SELECT acl.grantee, acl.privilege_type
            FROM pg_catalog.pg_class AS relation
            JOIN pg_catalog.pg_namespace AS namespace
              ON namespace.oid = relation.relnamespace
            CROSS JOIN LATERAL pg_catalog.aclexplode(
                COALESCE(relation.relacl, pg_catalog.acldefault('r', relation.relowner))
            ) AS acl
            WHERE namespace.nspname = 'public'
              AND relation.relname = 'team_canonical_signals'
            """
        )
    ).all()
    if any(
        grantee == 0 and privilege in ("INSERT", "UPDATE", "DELETE", "TRUNCATE")
        for grantee, privilege in acl_rows
    ):
        raise RuntimeError("PUBLIC must not write or truncate team_canonical_signals")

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
        if not connection.scalar(
            sa.text(
                "SELECT pg_catalog.has_table_privilege("
                ":role_name, 'public.team_canonical_signals', 'SELECT')"
            ),
            {"role_name": role_name},
        ):
            raise RuntimeError(f"{role_name} must retain canonical table SELECT")
        for privilege in ("INSERT", "UPDATE", "DELETE", "TRUNCATE"):
            if connection.scalar(
                sa.text(
                    "SELECT pg_catalog.has_table_privilege("
                    ":role_name, 'public.team_canonical_signals', :privilege)"
                ),
                {"role_name": role_name, "privilege": privilege},
            ):
                raise RuntimeError(
                    f"{role_name} must not have {privilege} on team_canonical_signals"
                )
        if not connection.scalar(
            sa.text(
                "SELECT pg_catalog.has_table_privilege("
                ":role_name, 'public.signal_dispositions', 'SELECT')"
            ),
            {"role_name": role_name},
        ):
            raise RuntimeError(f"{role_name} must retain SignalDisposition SELECT")
        for privilege in ("INSERT", "UPDATE", "DELETE", "TRUNCATE"):
            if connection.scalar(
                sa.text(
                    "SELECT pg_catalog.has_table_privilege("
                    ":role_name, 'public.signal_dispositions', :privilege)"
                ),
                {"role_name": role_name, "privilege": privilege},
            ):
                raise RuntimeError(
                    f"{role_name} must not write or truncate signal_dispositions"
                )


def upgrade() -> None:
    connection = op.get_bind()
    _assert_watch_owner(connection)
    connection.exec_driver_sql(
        "LOCK TABLE public.teams, public.signals, public.events "
        "IN ACCESS EXCLUSIVE MODE NOWAIT;"
    )
    _assert_topology(connection, ("teams", "signals", "events"))

    connection.exec_driver_sql(
        """
        CREATE TABLE public.team_canonical_signals (
            id UUID NOT NULL,
            team_id UUID NOT NULL,
            content_hash VARCHAR NOT NULL,
            canonical_signal_id UUID NOT NULL,
            first_intake_event_id UUID NOT NULL,
            created_at TIMESTAMPTZ NOT NULL,
            CONSTRAINT pk_team_canonical_signals PRIMARY KEY (id),
            CONSTRAINT fk_team_canonical_signals_team
                FOREIGN KEY (team_id) REFERENCES public.teams (id)
                ON UPDATE RESTRICT ON DELETE RESTRICT NOT DEFERRABLE,
            CONSTRAINT fk_team_canonical_signals_signal
                FOREIGN KEY (canonical_signal_id) REFERENCES public.signals (id)
                ON UPDATE RESTRICT ON DELETE RESTRICT NOT DEFERRABLE,
            CONSTRAINT fk_team_canonical_signals_event
                FOREIGN KEY (first_intake_event_id) REFERENCES public.events (id)
                ON UPDATE RESTRICT ON DELETE RESTRICT NOT DEFERRABLE,
            CONSTRAINT ck_team_canonical_signals_content_hash
                CHECK (content_hash ~ '^sha256:[0-9a-f]{64}$'),
            CONSTRAINT uq_team_canonical_signals_team_hash
                UNIQUE (team_id, content_hash)
        )
        """
    )
    connection.exec_driver_sql(
        "ALTER TABLE public.team_canonical_signals OWNER TO watch_owner"
    )
    connection.exec_driver_sql(
        """
        CREATE INDEX ix_team_canonical_signals_signal_id
        ON public.team_canonical_signals USING btree (canonical_signal_id)
        """
    )
    connection.exec_driver_sql(
        """
        CREATE INDEX ix_team_canonical_signals_event_id
        ON public.team_canonical_signals USING btree (first_intake_event_id)
        """
    )
    connection.exec_driver_sql(
        """
        CREATE UNIQUE INDEX uq_events_triage_signal_assessed_task
        ON public.events USING btree (task_id)
        WHERE type = 'triage_signal_assessed'
        """
    )

    _create_functions(connection)
    _create_triggers(connection)
    _apply_privileges(connection)
    _assert_contract(connection)


def downgrade() -> None:
    connection = op.get_bind()
    _assert_watch_owner(connection)
    connection.exec_driver_sql(
        "LOCK TABLE public.teams, public.signals, public.events, "
        "public.team_canonical_signals IN ACCESS EXCLUSIVE MODE NOWAIT;"
    )

    canonical_rows = connection.scalar(
        sa.text("SELECT EXISTS (SELECT 1 FROM public.team_canonical_signals)")
    )
    receipt_rows = connection.scalar(
        sa.text(
            "SELECT EXISTS (SELECT 1 FROM public.events "
            "WHERE type = 'triage_signal_assessed')"
        )
    )
    if canonical_rows:
        raise RuntimeError(
            "RW4-3 PR 1 downgrade refused: team_canonical_signals is not empty"
        )
    if receipt_rows:
        raise RuntimeError(
            "RW4-3 PR 1 downgrade refused: triage_signal_assessed receipts exist"
        )

    connection.exec_driver_sql(
        "DROP TRIGGER trg_team_canonical_signals_attest_insert "
        "ON public.team_canonical_signals"
    )
    connection.exec_driver_sql(
        "DROP TRIGGER trg_team_canonical_signals_immutable "
        "ON public.team_canonical_signals"
    )
    connection.exec_driver_sql(
        "DROP TRIGGER trg_team_canonical_signals_no_truncate "
        "ON public.team_canonical_signals"
    )
    connection.exec_driver_sql(
        "DROP TRIGGER trg_events_rw4_triage_assessment_immutable ON public.events"
    )
    connection.exec_driver_sql(
        "DROP INDEX public.uq_events_triage_signal_assessed_task"
    )
    connection.exec_driver_sql("DROP TABLE public.team_canonical_signals")
    for function_name in (*_CANONICAL_FUNCTIONS, _RECEIPT_FUNCTION):
        connection.exec_driver_sql(
            f"DROP FUNCTION public.{function_name}()"
        )
