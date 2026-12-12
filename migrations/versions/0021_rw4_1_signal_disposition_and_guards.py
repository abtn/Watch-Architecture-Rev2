"""Install the forward-only RW4-1 SignalDisposition physical cutover."""

from __future__ import annotations

from typing import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.engine import Connection

revision: str = "0021_rw4_1_signal_disposition_and_guards"
down_revision: str | None = "0020_rw4_task_identity"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_PROTECTED_RELATIONS = (
    "events",
    "signals",
    "signal_dispositions",
    "tasks",
    "teams",
    "threads",
    "knowledge_chunks",
)
_EXISTING_RELATIONS = (
    "events",
    "signals",
    "tasks",
    "teams",
    "threads",
    "knowledge_chunks",
)
_FUNCTIONS = (
    "attest_rw4_intake_event_insert",
    "protect_rw4_intake_event",
    "protect_rw4_signal_identity",
    "protect_rw4_task_intake_identity",
    "protect_rw4_team_domain",
    "protect_rw4_matched_thread_domain",
    "stamp_rw4_signal_disposition_created_at",
    "protect_rw4_signal_disposition",
    "reject_rw4_protected_truncate",
)
_TRIGGER_SPECS = (
    (
        "events",
        "trg_events_rw4_intake_attestation",
        "attest_rw4_intake_event_insert",
        7,
    ),
    (
        "events",
        "trg_events_rw4_intake_immutable",
        "protect_rw4_intake_event",
        27,
    ),
    (
        "signals",
        "trg_signals_rw4_identity_immutable",
        "protect_rw4_signal_identity",
        27,
    ),
    (
        "tasks",
        "trg_tasks_rw4_intake_identity_immutable",
        "protect_rw4_task_intake_identity",
        19,
    ),
    (
        "teams",
        "trg_teams_rw4_intake_domain_immutable",
        "protect_rw4_team_domain",
        19,
    ),
    (
        "threads",
        "trg_threads_rw4_matched_domain_immutable",
        "protect_rw4_matched_thread_domain",
        19,
    ),
    (
        "signal_dispositions",
        "trg_signal_dispositions_stamp_created_at",
        "stamp_rw4_signal_disposition_created_at",
        7,
    ),
    (
        "signal_dispositions",
        "trg_signal_dispositions_immutable",
        "protect_rw4_signal_disposition",
        27,
    ),
    (
        "events",
        "trg_events_rw4_no_truncate",
        "reject_rw4_protected_truncate",
        34,
    ),
    (
        "signals",
        "trg_signals_rw4_no_truncate",
        "reject_rw4_protected_truncate",
        34,
    ),
    (
        "signal_dispositions",
        "trg_signal_dispositions_rw4_no_truncate",
        "reject_rw4_protected_truncate",
        34,
    ),
    (
        "tasks",
        "trg_tasks_rw4_no_truncate",
        "reject_rw4_protected_truncate",
        34,
    ),
    (
        "teams",
        "trg_teams_rw4_no_truncate",
        "reject_rw4_protected_truncate",
        34,
    ),
)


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
            "RW4-1 migration requires the non-login, non-superuser watch_owner "
            "role; run Alembic through watch_migrator as configured in env.py"
        )


def _assert_topology(connection: Connection) -> None:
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
        {"relations": list(_PROTECTED_RELATIONS)},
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
        {"relations": list(_PROTECTED_RELATIONS)},
    ).scalars().all()
    if partitioned or inherited:
        raise RuntimeError(
            "RW4-1 migration refuses partitioned or inherited protected relations; "
            f"partitioned={list(partitioned)}, inherited={list(inherited)}"
        )


def _assert_existing_relations(connection: Connection) -> None:
    actual = set(
        connection.execute(
            sa.text(
                """
                SELECT relation.relname
                FROM pg_catalog.pg_class AS relation
                JOIN pg_catalog.pg_namespace AS namespace
                  ON namespace.oid = relation.relnamespace
                WHERE namespace.nspname = 'public'
                  AND relation.relkind IN ('r', 'p')
                  AND relation.relname = ANY(:relations)
                """
            ),
            {"relations": list(_EXISTING_RELATIONS)},
        ).scalars()
    )
    missing = sorted(set(_EXISTING_RELATIONS) - actual)
    existing_dispositions = connection.scalar(
        sa.text(
            """
            SELECT EXISTS (
                SELECT 1
                FROM pg_catalog.pg_class AS relation
                JOIN pg_catalog.pg_namespace AS namespace
                  ON namespace.oid = relation.relnamespace
                WHERE namespace.nspname = 'public'
                  AND relation.relname = 'signal_dispositions'
            )
            """
        )
    )
    if missing or existing_dispositions:
        raise RuntimeError(
            "RW4-1 migration requires the expected pre-cutover schema; "
            f"missing_relations={missing}, signal_dispositions_exists="
            f"{bool(existing_dispositions)}"
        )

    payload_type = connection.scalar(
        sa.text(
            """
            SELECT udt_name
            FROM information_schema.columns
            WHERE table_schema = 'public'
              AND table_name = 'events'
              AND column_name = 'payload'
            """
        )
    )
    if payload_type != "jsonb":
        raise RuntimeError(
            "RW4-1 intake attestation requires public.events.payload to be JSONB"
        )


def _create_functions(connection: Connection) -> None:
    definitions = (
        r"""
        CREATE FUNCTION public.attest_rw4_intake_event_insert()
        RETURNS trigger
        LANGUAGE plpgsql VOLATILE SECURITY DEFINER
        SET search_path = pg_catalog
        AS $function$
        DECLARE
            v_team_id uuid;
            v_task_type text;
            v_task_status text;
            v_team_domain text;
            v_team_status text;
            v_signal_domain text;
            v_source_type text;
            v_origin_url text;
            v_content_hash text;
            v_snapshot_ref text;
            v_signal_id_text text;
            v_signal_id uuid;
            v_payload_key_count integer;
        BEGIN
            IF NEW.type IN ('signal_ingested', 'fetch_no_change') THEN
                IF NEW.payload IS NULL
                   OR pg_catalog.jsonb_typeof(NEW.payload) IS DISTINCT FROM 'object'
                THEN
                    RAISE EXCEPTION 'intake Event payload must be a JSON object'
                        USING ERRCODE = '23514';
                END IF;
                SELECT pg_catalog.count(*)::integer
                  INTO v_payload_key_count
                  FROM pg_catalog.jsonb_object_keys(NEW.payload);
                IF v_payload_key_count <> 5
                   OR NOT (
                       NEW.payload OPERATOR(pg_catalog.?&) ARRAY[
                           'origin_url', 'source_type', 'content_hash',
                           'signal_id', 'snapshot_ref'
                       ]::text[]
                   )
                   OR EXISTS (
                       SELECT 1
                       FROM pg_catalog.jsonb_each(NEW.payload) AS item(key, value)
                       WHERE pg_catalog.jsonb_typeof(item.value)
                             IS DISTINCT FROM 'string'
                   )
                THEN
                    RAISE EXCEPTION 'intake Event payload must have five string fields'
                        USING ERRCODE = '23514';
                END IF;

                v_signal_id_text := NEW.payload ->> 'signal_id';
                IF v_signal_id_text !~ (
                    '^[0-9a-f]{8}-' || '[0-9a-f]{4}-' || '[0-9a-f]{4}-'
                    || '[0-9a-f]{4}-' || '[0-9a-f]{12}$'
                ) THEN
                    RAISE EXCEPTION 'intake Event signal_id must be canonical'
                        USING ERRCODE = '23514';
                END IF;
                v_signal_id := v_signal_id_text::uuid;
                IF v_signal_id::text IS DISTINCT FROM v_signal_id_text THEN
                    RAISE EXCEPTION 'intake Event signal_id is not a canonical UUID'
                        USING ERRCODE = '23514';
                END IF;

                SELECT task.team_id, task.task_type, task.status
                  INTO v_team_id, v_task_type, v_task_status
                  FROM public.tasks AS task
                 WHERE task.id = NEW.task_id
                 FOR SHARE;
                IF NOT FOUND THEN
                    RAISE EXCEPTION 'intake Event references a missing Task'
                        USING ERRCODE = '23503';
                END IF;
                IF v_task_type IS DISTINCT FROM 'ingest_source'
                   OR v_task_status IS DISTINCT FROM 'running'
                THEN
                    RAISE EXCEPTION 'intake Event requires a running ingest_source Task'
                        USING ERRCODE = '23514';
                END IF;

                SELECT team.domain, team.status
                  INTO v_team_domain, v_team_status
                  FROM public.teams AS team
                 WHERE team.id = v_team_id
                 FOR SHARE;
                IF NOT FOUND THEN
                    RAISE EXCEPTION 'intake Task references a missing Team'
                        USING ERRCODE = '23503';
                END IF;
                IF v_team_status IS DISTINCT FROM 'active'
                   OR v_team_domain IS NULL
                   OR pg_catalog.length(pg_catalog.btrim(v_team_domain)) = 0
                THEN
                    RAISE EXCEPTION 'intake Event requires an active Team domain'
                        USING ERRCODE = '23514';
                END IF;

                SELECT signal.domain, signal.source_type, signal.origin_url,
                       signal.content_hash, signal.snapshot_ref
                  INTO v_signal_domain, v_source_type, v_origin_url,
                       v_content_hash, v_snapshot_ref
                  FROM public.signals AS signal
                 WHERE signal.id = v_signal_id
                 FOR SHARE;
                IF NOT FOUND THEN
                    RAISE EXCEPTION 'intake Event references a missing Signal'
                        USING ERRCODE = '23503';
                END IF;

                IF v_signal_domain IS DISTINCT FROM v_team_domain
                   OR NEW.payload ->> 'origin_url' IS DISTINCT FROM v_origin_url
                   OR NEW.payload ->> 'source_type' IS DISTINCT FROM v_source_type
                   OR NEW.payload ->> 'content_hash' IS DISTINCT FROM v_content_hash
                   OR NEW.payload ->> 'snapshot_ref' IS DISTINCT FROM v_snapshot_ref
                THEN
                    RAISE EXCEPTION 'intake Event witness mismatch'
                        USING ERRCODE = '23514';
                END IF;

                NEW.intake_witness_version := 1;
            ELSE
                IF NEW.intake_witness_version IS NOT NULL THEN
                    RAISE EXCEPTION 'only attested intake Events may carry a witness'
                        USING ERRCODE = '23514';
                END IF;
                NEW.intake_witness_version := NULL;
            END IF;
            RETURN NEW;
        END;
        $function$
        """,
        r"""
        CREATE FUNCTION public.protect_rw4_intake_event()
        RETURNS trigger
        LANGUAGE plpgsql VOLATILE SECURITY INVOKER
        SET search_path = pg_catalog
        AS $function$
        BEGIN
            IF TG_OP = 'DELETE' THEN
                IF OLD.type IN ('signal_ingested', 'fetch_no_change')
                   OR OLD.intake_witness_version IS NOT NULL
                THEN
                    RAISE EXCEPTION 'attested intake Event history is immutable'
                        USING ERRCODE = '55000';
                END IF;
                RETURN OLD;
            END IF;

            IF OLD.type IN ('signal_ingested', 'fetch_no_change')
               OR NEW.type IN ('signal_ingested', 'fetch_no_change')
               OR OLD.intake_witness_version IS DISTINCT FROM NEW.intake_witness_version
            THEN
                RAISE EXCEPTION 'attested intake Event history is immutable'
                    USING ERRCODE = '55000';
            END IF;
            RETURN NEW;
        END;
        $function$
        """,
        r"""
        CREATE FUNCTION public.protect_rw4_signal_identity()
        RETURNS trigger
        LANGUAGE plpgsql VOLATILE SECURITY INVOKER
        SET search_path = pg_catalog
        AS $function$
        DECLARE
            v_referenced boolean;
        BEGIN
            IF TG_OP = 'DELETE' THEN
                SELECT
                    EXISTS (
                        SELECT 1
                        FROM public.events AS event
                        WHERE event.intake_witness_version IS NOT NULL
                          AND event.payload ->> 'signal_id' = OLD.id::text
                    )
                    OR EXISTS (
                        SELECT 1
                        FROM public.signal_dispositions AS disposition
                        WHERE disposition.signal_id = OLD.id
                           OR disposition.duplicate_of_signal_id = OLD.id
                    )
                  INTO v_referenced;
                IF v_referenced THEN
                    RAISE EXCEPTION 'referenced Signal identity is immutable'
                        USING ERRCODE = '55000';
                END IF;
                RETURN OLD;
            END IF;

            IF OLD.id IS DISTINCT FROM NEW.id
               OR OLD.domain IS DISTINCT FROM NEW.domain
               OR OLD.source_type IS DISTINCT FROM NEW.source_type
               OR OLD.origin_url IS DISTINCT FROM NEW.origin_url
               OR OLD.fetched_at IS DISTINCT FROM NEW.fetched_at
               OR OLD.content_hash IS DISTINCT FROM NEW.content_hash
               OR OLD.snapshot_ref IS DISTINCT FROM NEW.snapshot_ref
            THEN
                SELECT
                    EXISTS (
                        SELECT 1
                        FROM public.events AS event
                        WHERE event.intake_witness_version IS NOT NULL
                          AND event.payload ->> 'signal_id' = OLD.id::text
                    )
                    OR EXISTS (
                        SELECT 1
                        FROM public.signal_dispositions AS disposition
                        WHERE disposition.signal_id = OLD.id
                           OR disposition.duplicate_of_signal_id = OLD.id
                    )
                  INTO v_referenced;
                IF v_referenced THEN
                    RAISE EXCEPTION 'referenced Signal identity is immutable'
                        USING ERRCODE = '55000';
                END IF;
            END IF;
            RETURN NEW;
        END;
        $function$
        """,
        r"""
        CREATE FUNCTION public.protect_rw4_task_intake_identity()
        RETURNS trigger
        LANGUAGE plpgsql VOLATILE SECURITY INVOKER
        SET search_path = pg_catalog
        AS $function$
        BEGIN
            IF (OLD.team_id IS DISTINCT FROM NEW.team_id
                OR OLD.task_type IS DISTINCT FROM NEW.task_type)
               AND EXISTS (
                   SELECT 1
                   FROM public.events AS event
                   WHERE event.task_id = OLD.id
                     AND event.intake_witness_version IS NOT NULL
               )
            THEN
                RAISE EXCEPTION 'referenced Task identity is immutable'
                    USING ERRCODE = '55000';
            END IF;
            RETURN NEW;
        END;
        $function$
        """,
        r"""
        CREATE FUNCTION public.protect_rw4_team_domain()
        RETURNS trigger
        LANGUAGE plpgsql VOLATILE SECURITY INVOKER
        SET search_path = pg_catalog
        AS $function$
        BEGIN
            IF OLD.domain IS DISTINCT FROM NEW.domain
               AND (
                   EXISTS (
                       SELECT 1
                       FROM public.events AS event
                       JOIN public.tasks AS task ON task.id = event.task_id
                       WHERE task.team_id = OLD.id
                         AND event.intake_witness_version IS NOT NULL
                   )
                   OR EXISTS (
                       SELECT 1
                       FROM public.signal_dispositions AS disposition
                       WHERE disposition.team_id = OLD.id
                   )
               )
            THEN
                RAISE EXCEPTION 'referenced Team domain is immutable'
                    USING ERRCODE = '55000';
            END IF;
            RETURN NEW;
        END;
        $function$
        """,
        r"""
        CREATE FUNCTION public.protect_rw4_matched_thread_domain()
        RETURNS trigger
        LANGUAGE plpgsql VOLATILE SECURITY INVOKER
        SET search_path = pg_catalog
        AS $function$
        BEGIN
            IF NEW.domain IS DISTINCT FROM OLD.domain
               AND EXISTS (
                   SELECT 1
                   FROM public.signal_dispositions AS disposition
                   WHERE disposition.thread_id = OLD.id
                     AND disposition.disposition = 'matched'
               )
            THEN
                RAISE EXCEPTION 'Thread domain is immutable after a match'
                    USING ERRCODE = '23514',
                          CONSTRAINT = 'ck_threads_domain_immutable_after_match';
            END IF;
            RETURN NEW;
        END;
        $function$
        """,
        r"""
        CREATE FUNCTION public.stamp_rw4_signal_disposition_created_at()
        RETURNS trigger
        LANGUAGE plpgsql VOLATILE SECURITY INVOKER
        SET search_path = pg_catalog
        AS $function$
        BEGIN
            NEW.created_at := pg_catalog.clock_timestamp();
            RETURN NEW;
        END;
        $function$
        """,
        r"""
        CREATE FUNCTION public.protect_rw4_signal_disposition()
        RETURNS trigger
        LANGUAGE plpgsql VOLATILE SECURITY INVOKER
        SET search_path = pg_catalog
        AS $function$
        BEGIN
            RAISE EXCEPTION 'SignalDisposition history is immutable'
                USING ERRCODE = '55000';
        END;
        $function$
        """,
        r"""
        CREATE FUNCTION public.reject_rw4_protected_truncate()
        RETURNS trigger
        LANGUAGE plpgsql VOLATILE SECURITY INVOKER
        SET search_path = pg_catalog
        AS $function$
        BEGIN
            RAISE EXCEPTION 'TRUNCATE is prohibited on protected Watch history'
                USING ERRCODE = '55000';
        END;
        $function$
        """,
    )
    for definition, function_name in zip(definitions, _FUNCTIONS, strict=True):
        connection.exec_driver_sql(definition)
        connection.exec_driver_sql(
            f"REVOKE ALL ON FUNCTION public.{function_name}() FROM PUBLIC"
        )
        connection.exec_driver_sql(
            f"ALTER FUNCTION public.{function_name}() OWNER TO watch_owner"
        )


def _create_triggers(connection: Connection) -> None:
    trigger_sql = (
        """
        CREATE TRIGGER trg_events_rw4_intake_attestation
        BEFORE INSERT ON public.events
        FOR EACH ROW EXECUTE FUNCTION public.attest_rw4_intake_event_insert()
        """,
        """
        CREATE TRIGGER trg_events_rw4_intake_immutable
        BEFORE UPDATE OR DELETE ON public.events
        FOR EACH ROW EXECUTE FUNCTION public.protect_rw4_intake_event()
        """,
        """
        CREATE TRIGGER trg_signals_rw4_identity_immutable
        BEFORE UPDATE OR DELETE ON public.signals
        FOR EACH ROW EXECUTE FUNCTION public.protect_rw4_signal_identity()
        """,
        """
        CREATE TRIGGER trg_tasks_rw4_intake_identity_immutable
        BEFORE UPDATE ON public.tasks
        FOR EACH ROW EXECUTE FUNCTION public.protect_rw4_task_intake_identity()
        """,
        """
        CREATE TRIGGER trg_teams_rw4_intake_domain_immutable
        BEFORE UPDATE OF domain ON public.teams
        FOR EACH ROW EXECUTE FUNCTION public.protect_rw4_team_domain()
        """,
        """
        CREATE TRIGGER trg_threads_rw4_matched_domain_immutable
        BEFORE UPDATE OF domain ON public.threads
        FOR EACH ROW EXECUTE FUNCTION public.protect_rw4_matched_thread_domain()
        """,
        """
        CREATE TRIGGER trg_signal_dispositions_stamp_created_at
        BEFORE INSERT ON public.signal_dispositions
        FOR EACH ROW EXECUTE FUNCTION public.stamp_rw4_signal_disposition_created_at()
        """,
        """
        CREATE TRIGGER trg_signal_dispositions_immutable
        BEFORE UPDATE OR DELETE ON public.signal_dispositions
        FOR EACH ROW EXECUTE FUNCTION public.protect_rw4_signal_disposition()
        """,
        """
        CREATE TRIGGER trg_events_rw4_no_truncate
        BEFORE TRUNCATE ON public.events
        FOR EACH STATEMENT EXECUTE FUNCTION public.reject_rw4_protected_truncate()
        """,
        """
        CREATE TRIGGER trg_signals_rw4_no_truncate
        BEFORE TRUNCATE ON public.signals
        FOR EACH STATEMENT EXECUTE FUNCTION public.reject_rw4_protected_truncate()
        """,
        """
        CREATE TRIGGER trg_signal_dispositions_rw4_no_truncate
        BEFORE TRUNCATE ON public.signal_dispositions
        FOR EACH STATEMENT EXECUTE FUNCTION public.reject_rw4_protected_truncate()
        """,
        """
        CREATE TRIGGER trg_tasks_rw4_no_truncate
        BEFORE TRUNCATE ON public.tasks
        FOR EACH STATEMENT EXECUTE FUNCTION public.reject_rw4_protected_truncate()
        """,
        """
        CREATE TRIGGER trg_teams_rw4_no_truncate
        BEFORE TRUNCATE ON public.teams
        FOR EACH STATEMENT EXECUTE FUNCTION public.reject_rw4_protected_truncate()
        """,
    )
    for statement in trigger_sql:
        connection.exec_driver_sql(statement)


def _apply_privilege_cutover(
    connection: Connection,
) -> tuple[bool, bool]:
    connection.exec_driver_sql(
        "REVOKE TRUNCATE ON ALL TABLES IN SCHEMA public FROM PUBLIC"
    )
    runtime_exists = bool(
        connection.scalar(
            sa.text(
                "SELECT EXISTS (SELECT 1 FROM pg_catalog.pg_roles "
                "WHERE rolname = 'watch_runtime')"
            )
        )
    )
    test_app_exists = bool(
        connection.scalar(
            sa.text(
                "SELECT EXISTS (SELECT 1 FROM pg_catalog.pg_roles "
                "WHERE rolname = 'watch_test_app')"
            )
        )
    )
    connection.exec_driver_sql(
        "REVOKE ALL ON TABLE public.signal_dispositions FROM PUBLIC"
    )
    if runtime_exists:
        connection.exec_driver_sql(
            "REVOKE TRUNCATE ON ALL TABLES IN SCHEMA public FROM watch_runtime"
        )
        connection.exec_driver_sql(
            "REVOKE ALL ON TABLE public.signal_dispositions FROM watch_runtime"
        )
        connection.exec_driver_sql(
            "GRANT SELECT ON TABLE public.signal_dispositions TO watch_runtime"
        )
    if test_app_exists:
        connection.exec_driver_sql(
            "REVOKE TRUNCATE ON ALL TABLES IN SCHEMA public FROM watch_test_app"
        )
        connection.exec_driver_sql(
            "REVOKE ALL ON TABLE public.signal_dispositions FROM watch_test_app"
        )
        connection.exec_driver_sql(
            "GRANT SELECT ON TABLE public.signal_dispositions TO watch_test_app"
        )
    return runtime_exists, test_app_exists


def _assert_cutover(
    connection: Connection,
    runtime_exists: bool,
    test_app_exists: bool,
) -> None:
    _assert_topology(connection)

    disposition_owner = connection.scalar(
        sa.text(
            """
            SELECT pg_catalog.pg_get_userbyid(relation.relowner)
            FROM pg_catalog.pg_class AS relation
            JOIN pg_catalog.pg_namespace AS namespace
              ON namespace.oid = relation.relnamespace
            WHERE namespace.nspname = 'public'
              AND relation.relname = 'signal_dispositions'
            """
        )
    )
    if disposition_owner != "watch_owner":
        raise RuntimeError(
            "RW4-1 SignalDisposition table ownership must be watch_owner"
        )

    foreign_keys = connection.execute(
        sa.text(
            """
            SELECT fk_constraint.conname, fk_constraint.condeferrable,
                   fk_constraint.confupdtype, fk_constraint.confdeltype,
                   fk_constraint.confmatchtype
            FROM pg_catalog.pg_constraint AS fk_constraint
            JOIN pg_catalog.pg_class AS relation
              ON relation.oid = fk_constraint.conrelid
            JOIN pg_catalog.pg_namespace AS namespace
              ON namespace.oid = relation.relnamespace
            WHERE namespace.nspname = 'public'
              AND relation.relname = 'signal_dispositions'
              AND fk_constraint.contype = 'f'
            ORDER BY fk_constraint.conname
            """
        )
    ).all()
    expected_foreign_keys = {
        "fk_signal_dispositions_team",
        "fk_signal_dispositions_signal",
        "fk_signal_dispositions_duplicate_signal",
        "fk_signal_dispositions_thread_team",
    }
    if (
        {row[0] for row in foreign_keys} != expected_foreign_keys
        or len(foreign_keys) != 4
        or any(
            row[1]
            or row[2] != "r"
            or row[3] != "r"
            or row[4] != "s"
            for row in foreign_keys
        )
    ):
        raise RuntimeError(
            "RW4-1 SignalDisposition FKs must be the four named, "
            "restrictive, MATCH SIMPLE, non-deferrable references"
        )

    wrong_function_security = connection.execute(
        sa.text(
            """
            SELECT pg_proc_row.proname
            FROM pg_catalog.pg_proc AS pg_proc_row
            JOIN pg_catalog.pg_namespace AS namespace
              ON namespace.oid = pg_proc_row.pronamespace
            WHERE namespace.nspname = 'public'
              AND pg_proc_row.proname = ANY(:functions)
              AND (
                  pg_catalog.pg_get_userbyid(pg_proc_row.proowner) <> 'watch_owner'
                  OR pg_proc_row.proconfig IS NULL
                  OR NOT ('search_path=pg_catalog' = ANY(pg_proc_row.proconfig))
                  OR pg_proc_row.provolatile <> 'v'
                  OR pg_proc_row.prosecdef <>
                     (pg_proc_row.proname = 'attest_rw4_intake_event_insert')
                  OR EXISTS (
                      SELECT 1
                      FROM pg_catalog.aclexplode(
                          COALESCE(
                              pg_proc_row.proacl,
                              pg_catalog.acldefault('f', pg_proc_row.proowner)
                          )
                      ) AS privilege
                      WHERE privilege.grantee = 0
                        AND privilege.privilege_type = 'EXECUTE'
                  )
              )
            ORDER BY pg_proc_row.proname
            """
        ),
        {"functions": list(_FUNCTIONS)},
    ).scalars().all()
    if wrong_function_security:
        raise RuntimeError(
            "RW4-1 trigger function ownership/security verification failed: "
            f"{list(wrong_function_security)}"
        )

    actual_triggers = connection.execute(
        sa.text(
            """
            SELECT relation.relname, trigger_row.tgname,
                   pg_proc_row.proname, trigger_row.tgenabled,
                   trigger_row.tgtype
            FROM pg_catalog.pg_trigger AS trigger_row
            JOIN pg_catalog.pg_class AS relation
              ON relation.oid = trigger_row.tgrelid
            JOIN pg_catalog.pg_namespace AS namespace
              ON namespace.oid = relation.relnamespace
            JOIN pg_catalog.pg_proc AS pg_proc_row
              ON pg_proc_row.oid = trigger_row.tgfoid
            WHERE namespace.nspname = 'public'
              AND trigger_row.tgname = ANY(:trigger_names)
              AND NOT trigger_row.tgisinternal
            ORDER BY relation.relname, trigger_row.tgname
            """
        ),
        {"trigger_names": [item[1] for item in _TRIGGER_SPECS]},
    ).all()
    expected_triggers = sorted(
        (table, trigger, function, "O", trigger_type)
        for table, trigger, function, trigger_type in _TRIGGER_SPECS
    )
    if sorted(actual_triggers) != expected_triggers:
        raise RuntimeError(
            "RW4-1 trigger inventory verification failed; "
            f"expected={expected_triggers}, actual={sorted(actual_triggers)}"
        )

    actual_indexes = connection.execute(
        sa.text(
            """
            SELECT index_relation.relname
            FROM pg_catalog.pg_index AS index_definition
            JOIN pg_catalog.pg_class AS table_relation
              ON table_relation.oid = index_definition.indrelid
            JOIN pg_catalog.pg_namespace AS namespace
              ON namespace.oid = table_relation.relnamespace
            JOIN pg_catalog.pg_class AS index_relation
              ON index_relation.oid = index_definition.indexrelid
            WHERE namespace.nspname = 'public'
              AND table_relation.relname = 'signal_dispositions'
            ORDER BY index_relation.relname
            """
        )
    ).scalars().all()
    expected_indexes = sorted(
        (
            "pk_signal_dispositions",
            "uq_signal_dispositions_team_signal",
            "ix_signal_dispositions_signal_id",
            "ix_signal_dispositions_duplicate_of_signal_id",
            "ix_signal_dispositions_thread_id_team_id",
            "ix_signal_dispositions_decided_by_task_identity",
        )
    )
    if sorted(actual_indexes) != expected_indexes:
        raise RuntimeError(
            "RW4-1 SignalDisposition index inventory verification failed; "
            f"expected={expected_indexes}, actual={sorted(actual_indexes)}"
        )

    public_truncate = connection.execute(
        sa.text(
            """
            SELECT relation.relname
            FROM pg_catalog.pg_class AS relation
            JOIN pg_catalog.pg_namespace AS namespace
              ON namespace.oid = relation.relnamespace
            CROSS JOIN LATERAL pg_catalog.aclexplode(
                COALESCE(
                    relation.relacl,
                    pg_catalog.acldefault('r', relation.relowner)
                )
            ) AS privilege
            WHERE namespace.nspname = 'public'
              AND relation.relkind IN ('r', 'p', 'f')
              AND privilege.grantee = 0
              AND privilege.privilege_type = 'TRUNCATE'
            ORDER BY relation.relname
            """
        )
    ).scalars().all()
    if public_truncate:
        raise RuntimeError(
            "RW4-1 PUBLIC retains effective TRUNCATE grants: "
            f"{list(public_truncate)}"
        )

    if runtime_exists:
        runtime_truncate = connection.execute(
            sa.text(
                """
                SELECT relation.relname
                FROM pg_catalog.pg_class AS relation
                JOIN pg_catalog.pg_namespace AS namespace
                  ON namespace.oid = relation.relnamespace
                WHERE namespace.nspname = 'public'
                  AND relation.relkind IN ('r', 'p', 'f')
                  AND pg_catalog.has_table_privilege(
                      'watch_runtime',
                      relation.oid,
                      'TRUNCATE'
                  )
                ORDER BY relation.relname
                """
            )
        ).scalars().all()
        if runtime_truncate:
            raise RuntimeError(
                "RW4-1 watch_runtime retains effective TRUNCATE grants: "
                f"{list(runtime_truncate)}"
            )

        runtime_write = connection.execute(
            sa.text(
                """
                SELECT
                    pg_catalog.has_table_privilege(
                        'watch_runtime', 'public.signal_dispositions', 'INSERT'
                    )
                    OR pg_catalog.has_any_column_privilege(
                        'watch_runtime', 'public.signal_dispositions', 'INSERT'
                    )
                    OR pg_catalog.has_table_privilege(
                        'watch_runtime', 'public.signal_dispositions', 'UPDATE'
                    )
                    OR pg_catalog.has_any_column_privilege(
                        'watch_runtime', 'public.signal_dispositions', 'UPDATE'
                    )
                    OR pg_catalog.has_table_privilege(
                        'watch_runtime', 'public.signal_dispositions', 'DELETE'
                    )
                    OR pg_catalog.has_table_privilege(
                        'watch_runtime', 'public.signal_dispositions', 'TRUNCATE'
                    )
                    OR pg_catalog.has_table_privilege(
                        'watch_runtime', 'public.signal_dispositions', 'REFERENCES'
                    )
                    OR pg_catalog.has_table_privilege(
                        'watch_runtime', 'public.signal_dispositions', 'TRIGGER'
                    )
                    OR pg_catalog.has_any_column_privilege(
                        'watch_runtime', 'public.signal_dispositions', 'REFERENCES'
                    )
                """
            )
        ).scalar_one()
        runtime_select = connection.scalar(
            sa.text(
                "SELECT pg_catalog.has_table_privilege("
                "'watch_runtime', 'public.signal_dispositions', 'SELECT')"
            )
        )
        if runtime_write or not runtime_select:
            raise RuntimeError(
                "RW4-1 watch_runtime must have SELECT-only access to "
                "signal_dispositions; runtime INSERT remains disabled"
            )

    if test_app_exists:
        test_app_truncate = connection.execute(
            sa.text(
                """
                SELECT relation.relname
                FROM pg_catalog.pg_class AS relation
                JOIN pg_catalog.pg_namespace AS namespace
                  ON namespace.oid = relation.relnamespace
                WHERE namespace.nspname = 'public'
                  AND relation.relkind IN ('r', 'p', 'f')
                  AND pg_catalog.has_table_privilege(
                      'watch_test_app',
                      relation.oid,
                      'TRUNCATE'
                  )
                ORDER BY relation.relname
                """
            )
        ).scalars().all()
        test_app_write = connection.execute(
            sa.text(
                """
                SELECT
                    pg_catalog.has_table_privilege(
                        'watch_test_app',
                        'public.signal_dispositions',
                        'INSERT'
                    )
                    OR pg_catalog.has_any_column_privilege(
                        'watch_test_app',
                        'public.signal_dispositions',
                        'INSERT'
                    )
                    OR pg_catalog.has_table_privilege(
                        'watch_test_app',
                        'public.signal_dispositions',
                        'UPDATE'
                    )
                    OR pg_catalog.has_any_column_privilege(
                        'watch_test_app',
                        'public.signal_dispositions',
                        'UPDATE'
                    )
                    OR pg_catalog.has_table_privilege(
                        'watch_test_app',
                        'public.signal_dispositions',
                        'DELETE'
                    )
                    OR pg_catalog.has_table_privilege(
                        'watch_test_app',
                        'public.signal_dispositions',
                        'TRUNCATE'
                    )
                    OR pg_catalog.has_table_privilege(
                        'watch_test_app',
                        'public.signal_dispositions',
                        'REFERENCES'
                    )
                    OR pg_catalog.has_table_privilege(
                        'watch_test_app',
                        'public.signal_dispositions',
                        'TRIGGER'
                    )
                    OR pg_catalog.has_any_column_privilege(
                        'watch_test_app',
                        'public.signal_dispositions',
                        'REFERENCES'
                    )
                """
            )
        ).scalar_one()
        test_app_select = connection.scalar(
            sa.text(
                "SELECT pg_catalog.has_table_privilege("
                "'watch_test_app', 'public.signal_dispositions', 'SELECT')"
            )
        )
        if test_app_truncate or test_app_write or not test_app_select:
            raise RuntimeError(
                "RW4-1 watch_test_app must have SELECT-only access to "
                "signal_dispositions and no public-table TRUNCATE privilege"
            )

    missing_functions = connection.execute(
        sa.text(
            """
            SELECT expected.name
            FROM unnest(CAST(:functions AS text[])) AS expected(name)
            WHERE NOT EXISTS (
                SELECT 1
                FROM pg_catalog.pg_proc AS pg_proc_row
                JOIN pg_catalog.pg_namespace AS namespace
                  ON namespace.oid = pg_proc_row.pronamespace
                WHERE namespace.nspname = 'public'
                  AND pg_proc_row.proname = expected.name
                  AND pg_proc_row.pronargs = 0
            )
            ORDER BY expected.name
            """
        ),
        {"functions": list(_FUNCTIONS)},
    ).scalars().all()
    if missing_functions:
        raise RuntimeError(
            f"RW4-1 trigger functions missing after creation: {list(missing_functions)}"
        )


def upgrade() -> None:
    connection = op.get_bind()

    # This is deliberately the first database statement and the only lock
    # acquisition in this migration. PostgreSQL DDL is transactional.
    connection.exec_driver_sql(
        "LOCK TABLE public.tasks, public.teams, public.signals, "
        "public.events, public.threads IN ACCESS EXCLUSIVE MODE NOWAIT;"
    )

    _assert_watch_owner(connection)

    # The explicitly required revision identifier exceeds Alembic's default
    # VARCHAR(32) version_num column. Widen it before Alembic records this head.
    connection.exec_driver_sql(
        "ALTER TABLE public.alembic_version "
        "ALTER COLUMN version_num TYPE VARCHAR(64)"
    )

    _assert_existing_relations(connection)
    _assert_topology(connection)

    connection.exec_driver_sql(
        """
        ALTER TABLE public.events
        ADD COLUMN intake_witness_version SMALLINT NULL
        """
    )
    connection.exec_driver_sql(
        """
        ALTER TABLE public.events
        ADD CONSTRAINT ck_events_intake_witness_version
        CHECK (
            intake_witness_version IS NULL
            OR intake_witness_version = 1
        ) NOT VALID
        """
    )
    connection.exec_driver_sql(
        """
        CREATE TABLE public.signal_dispositions (
            id UUID NOT NULL,
            team_id UUID NOT NULL,
            signal_id UUID NOT NULL,
            disposition TEXT NOT NULL,
            thread_id UUID NULL,
            duplicate_of_signal_id UUID NULL,
            reason_code TEXT NULL,
            decided_by_task_id UUID NOT NULL,
            identity_version VARCHAR NOT NULL,
            created_at TIMESTAMPTZ NOT NULL,
            CONSTRAINT pk_signal_dispositions PRIMARY KEY (id),
            CONSTRAINT uq_signal_dispositions_team_signal
                UNIQUE (team_id, signal_id),
            CONSTRAINT ck_signal_dispositions_disposition
                CHECK (disposition IN ('matched', 'duplicate', 'deferred')),
            CONSTRAINT ck_signal_dispositions_reference_matrix CHECK (
                (disposition = 'matched' AND thread_id IS NOT NULL
                    AND duplicate_of_signal_id IS NULL AND reason_code IS NULL)
                OR
                (disposition = 'duplicate' AND thread_id IS NULL
                    AND duplicate_of_signal_id IS NOT NULL AND reason_code IS NULL)
                OR
                (disposition = 'deferred' AND thread_id IS NULL
                    AND duplicate_of_signal_id IS NULL AND reason_code IS NOT NULL)
            ),
            CONSTRAINT ck_signal_dispositions_identity_version
                CHECK (identity_version = 'triage_identity_v1'),
            CONSTRAINT ck_signal_dispositions_not_self_duplicate
                CHECK (
                    duplicate_of_signal_id IS NULL
                    OR duplicate_of_signal_id <> signal_id
                ),
            CONSTRAINT ck_signal_dispositions_deferred_reason CHECK (
                (
                    disposition = 'deferred'
                    AND reason_code IS NOT NULL
                    AND reason_code IN (
                        'no_eligible_thread',
                        'ambiguous_thread_match',
                        'insufficient_evidence',
                        'no_compatible_evidence',
                        'evidence_limit_exceeded',
                        'dormant_thread_requires_reactivation'
                    )
                )
                OR (
                    disposition IN ('matched', 'duplicate')
                    AND reason_code IS NULL
                )
            ),
            CONSTRAINT fk_signal_dispositions_team
                FOREIGN KEY (team_id) REFERENCES public.teams (id)
                ON UPDATE RESTRICT ON DELETE RESTRICT NOT DEFERRABLE,
            CONSTRAINT fk_signal_dispositions_signal
                FOREIGN KEY (signal_id) REFERENCES public.signals (id)
                ON UPDATE RESTRICT ON DELETE RESTRICT NOT DEFERRABLE,
            CONSTRAINT fk_signal_dispositions_duplicate_signal
                FOREIGN KEY (duplicate_of_signal_id) REFERENCES public.signals (id)
                ON UPDATE RESTRICT ON DELETE RESTRICT NOT DEFERRABLE,
            CONSTRAINT fk_signal_dispositions_thread_team
                FOREIGN KEY (thread_id, team_id)
                REFERENCES public.threads (id, team_id)
                MATCH SIMPLE ON UPDATE RESTRICT ON DELETE RESTRICT NOT DEFERRABLE
        )
        """
    )
    connection.exec_driver_sql(
        "ALTER TABLE public.signal_dispositions OWNER TO watch_owner"
    )

    connection.exec_driver_sql(
        """
        CREATE INDEX ix_signal_dispositions_signal_id
        ON public.signal_dispositions USING btree (signal_id)
        """
    )
    connection.exec_driver_sql(
        """
        CREATE INDEX ix_signal_dispositions_duplicate_of_signal_id
        ON public.signal_dispositions USING btree (duplicate_of_signal_id)
        WHERE duplicate_of_signal_id IS NOT NULL
        """
    )
    connection.exec_driver_sql(
        """
        CREATE INDEX ix_signal_dispositions_thread_id_team_id
        ON public.signal_dispositions USING btree (thread_id, team_id)
        WHERE thread_id IS NOT NULL
        """
    )
    connection.exec_driver_sql(
        """
        CREATE INDEX ix_signal_dispositions_decided_by_task_identity
        ON public.signal_dispositions USING btree (
            decided_by_task_id, team_id, signal_id, identity_version
        )
        """
    )

    _create_functions(connection)
    _create_triggers(connection)
    runtime_exists, test_app_exists = _apply_privilege_cutover(connection)
    _assert_cutover(connection, runtime_exists, test_app_exists)


def downgrade() -> None:
    raise RuntimeError(
        "RW4-1 physical cutover is forward-only; a downgrade is never permitted"
    )
