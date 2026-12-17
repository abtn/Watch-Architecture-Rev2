"""Grant the bounded CG-01/C-01 disposable-test application identity.

This script is intentionally separate from Alembic and production migrations.
It only targets a fresh disposable database provisioned by
scripts/provision_database_roles.py.
"""

from __future__ import annotations

import os
import sys

import psycopg
from psycopg import sql
from sqlalchemy.engine import make_url


def validate_disposable_target(admin_url: str, app_url: str, opt_in: str) -> None:
    """Fail closed unless both URLs identify an explicitly designated disposable DB."""
    if opt_in != "1":
        raise ValueError(
            "WATCH_DISPOSABLE_TEST_DB=1 must be set by the disposable runner or CI"
        )
    try:
        admin = make_url(admin_url)
        app = make_url(app_url)
    except Exception as exc:
        raise ValueError(f"Invalid disposable database URL: {exc}") from exc

    allowed_databases = {"watch_local_disposable", "watch_ci"}
    if (
        admin.get_backend_name() != "postgresql"
        or admin.database not in allowed_databases
    ):
        raise ValueError(
            "Refusing grants: DATABASE_ADMIN_URL is not an approved disposable database"
        )
    if admin.database.casefold() == "watch":
        raise ValueError("Refusing grants against persistent database 'watch'")
    if (
        app.get_backend_name() != "postgresql"
        or app.username != "watch_test_app"
        or app.database != admin.database
        or app.host != admin.host
        or app.port != admin.port
    ):
        raise ValueError(
            "WATCH_TEST_APP_DATABASE_URL must target the same approved disposable "
            "PostgreSQL instance/database as DATABASE_ADMIN_URL using watch_test_app"
        )


def main() -> int:
    admin_url = os.environ.get("DATABASE_ADMIN_URL", "").strip()
    app_url = os.environ.get("WATCH_TEST_APP_DATABASE_URL", "").strip()
    if not admin_url:
        print("DATABASE_ADMIN_URL is required", file=sys.stderr)
        return 2

    try:
        validate_disposable_target(
            admin_url, app_url, os.environ.get("WATCH_DISPOSABLE_TEST_DB", "")
        )
    except ValueError as exc:
        print(str(exc), file=sys.stderr)
        return 2

    parsed = make_url(admin_url)

    try:
        psycopg_url = parsed.set(drivername="postgresql").render_as_string(
            hide_password=False
        )
        with psycopg.connect(psycopg_url) as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    "SELECT rolsuper FROM pg_roles WHERE rolname = current_user"
                )
                row = cursor.fetchone()
                if row is None or not row[0]:
                    raise RuntimeError("DATABASE_ADMIN_URL must connect as a superuser")

                cursor.execute(
                    """
                    SELECT count(*)
                    FROM pg_roles
                    WHERE rolname IN ('watch_owner', 'watch_migrator',
                                      'watch_runtime', 'watch_test_app')
                    """
                )
                if cursor.fetchone()[0] != 4:
                    raise RuntimeError(
                        "Expected all four isolated Watch roles; run "
                        "scripts/provision_database_roles.py first"
                    )

                cursor.execute(
                    """
                    SELECT count(*)
                    FROM pg_class AS relation
                    JOIN pg_namespace AS namespace
                      ON namespace.oid = relation.relnamespace
                    WHERE namespace.nspname = 'public'
                      AND relation.relname IN (
                          'teams', 'team_policies', 'threads', 'objectives',
                          'events', 'tasks', 'plans', 'plan_actions', 'signals',
                          'outcomes', 'hypotheses', 'evidence_links',
                          'confidence_changes',
                          'decay_epochs', 'decay_epoch_baselines', 'decay_events'
                      )
                      AND relation.relkind IN ('r', 'p')
                    """
                )
                if cursor.fetchone()[0] != 16:
                    raise RuntimeError(
                        "Expected all frozen CG-01/C-01 tables after Alembic migrations"
                    )

                cursor.execute(
                    sql.SQL("GRANT CONNECT ON DATABASE {} TO watch_test_app").format(
                        sql.Identifier(parsed.database)
                    )
                )
                cursor.execute("GRANT USAGE ON SCHEMA public TO watch_test_app")
                cursor.execute(
                    "GRANT SELECT ON ALL TABLES IN SCHEMA public TO watch_test_app"
                )

                grants = (
                    (
                        "tasks",
                        "INSERT",
                        "id, team_id, task_type, signal_id, identity_version, status, "
                        "attempt_count, policy_version, objective_id, plan_id, "
                        "plan_action_id, allowed_writes, budget, completed_at, "
                        "max_attempts",
                    ),
                    ("tasks", "UPDATE", "status, attempt_count, completed_at"),
                    ("teams", "UPDATE", "world_memory_revision"),
                    ("threads", "UPDATE", "status"),
                    (
                        "events",
                        "INSERT",
                        "id, task_id, type, payload, created_at",
                    ),
                    (
                        "signals",
                        "INSERT",
                        "id, domain, source_type, origin_url, fetched_at, "
                        "content_hash, snapshot_ref",
                    ),
                    (
                        "team_canonical_signals",
                        "INSERT",
                        "id, team_id, content_hash, canonical_signal_id, "
                        "first_intake_event_id",
                    ),
                    (
                        "signal_dispositions",
                        "INSERT",
                        "id, team_id, signal_id, disposition, thread_id, "
                        "duplicate_of_signal_id, reason_code, decided_by_task_id, "
                        "identity_version",
                    ),
                    (
                        "plans",
                        "INSERT",
                        "id, team_id, objective_id, created_by_task_id, "
                        "accepted_event_id, proposal_hash, assessment_basis, "
                        "assessment_created_at, budget, completion_condition, "
                        "status, stopped_reason, successor_plan_id",
                    ),
                    (
                        "plans",
                        "UPDATE",
                        "status, stopped_reason, successor_plan_id",
                    ),
                    ("plan_actions", "INSERT", "plan_id, action_id, action"),
                    (
                        "outcomes",
                        "INSERT",
                        "id, team_id, subject_kind, subject_id, outcome_type, "
                        "expected, observation_snapshot_ref, observation_hash, "
                        "observed_at, "
                        "recorded_by_task_id",
                    ),
                    (
                        "evidence_links",
                        "INSERT",
                        "id, team_id, subject_kind, evaluation_id, hypothesis_id, "
                        "originating_task_id, source_kind, outcome_id, signal_id, "
                        "snapshot_ref, snapshot_hash, stance, quote_text, quote_start, "
                        "quote_end, reference_key, created_at, team_revision, "
                        "epoch_id, accepted_at",
                    ),
                    (
                        "hypotheses",
                        "INSERT",
                        "id, team_id, thread_id, statement, status, confidence, "
                        "created_at, last_touched_at",
                    ),
                    (
                        "hypotheses",
                        "UPDATE",
                        "confidence, status, last_touched_at",
                    ),
                    (
                        "confidence_changes",
                        "INSERT",
                        "id, team_id, hypothesis_id, from_confidence, to_confidence, "
                        "cause_kind, evidence_link_id, created_by_task_id, "
                        "idempotency_key, created_at, team_revision, epoch_id, "
                        "accepted_at, transition_ordinal, policy_version, "
                        "algorithm_version, anchor_kind, anchor_id, window_ordinal",
                    ),
                    (
                        "decay_epochs",
                        "INSERT",
                        "id, team_id, epoch_ordinal, predecessor_epoch_id, "
                        "transition_kind, transition_key, policy_version, "
                        "algorithm_version, baseline_team_revision, origin_at, "
                        "last_clock_at, clock_rebase_generation, status, "
                        "created_by_actor, created_at",
                    ),
                    (
                        "decay_epochs",
                        "UPDATE",
                        "status, last_clock_at, clock_rebase_generation",
                    ),
                    (
                        "decay_epoch_baselines",
                        "INSERT",
                        "id, team_id, epoch_id, hypothesis_id, baseline_confidence, "
                        "baseline_team_revision, baseline_at, anchor_kind, anchor_id, "
                        "last_included_evidence_link_id, "
                        "last_included_confidence_change_id, created_at",
                    ),
                    (
                        "decay_events",
                        "INSERT",
                        "id, team_id, epoch_id, type, payload, created_at",
                    ),
                )
                for table, privilege, columns in grants:
                    cursor.execute(
                        f"GRANT {privilege} ({columns}) ON TABLE public.{table} "
                        "TO watch_test_app"
                    )

                expected_plan_insert_columns = {
                    "id",
                    "team_id",
                    "objective_id",
                    "created_by_task_id",
                    "accepted_event_id",
                    "proposal_hash",
                    "assessment_basis",
                    "assessment_created_at",
                    "budget",
                    "completion_condition",
                    "status",
                    "stopped_reason",
                    "successor_plan_id",
                }
                cursor.execute(
                    """
                    SELECT column_name
                    FROM information_schema.columns
                    WHERE table_schema = 'public'
                      AND table_name = 'plans'
                      AND has_column_privilege(
                          'watch_test_app',
                          'public.plans',
                          column_name,
                          'INSERT'
                      )
                    """
                )
                actual_plan_insert_columns = {
                    row[0] for row in cursor.fetchall()
                }
                if actual_plan_insert_columns != expected_plan_insert_columns:
                    missing = sorted(
                        expected_plan_insert_columns - actual_plan_insert_columns
                    )
                    unexpected = sorted(
                        actual_plan_insert_columns - expected_plan_insert_columns
                    )
                    raise RuntimeError(
                        "watch_test_app plans INSERT privilege mismatch: "
                        f"missing={missing}; unexpected={unexpected}"
                    )
                cursor.execute(
                    "SELECT has_table_privilege("
                    "'watch_test_app', 'public.plans', 'INSERT')"
                )
                if cursor.fetchone()[0]:
                    raise RuntimeError(
                        "watch_test_app has an unexpected table-level "
                        "plans INSERT grant"
                    )
                print("PLANS_INSERT_PRIVILEGE_PREFLIGHT=PASS")

                expected_canonical_insert_columns = {
                    "id",
                    "team_id",
                    "content_hash",
                    "canonical_signal_id",
                    "first_intake_event_id",
                }
                cursor.execute(
                    """
                    SELECT column_name
                    FROM information_schema.columns
                    WHERE table_schema = 'public'
                      AND table_name = 'team_canonical_signals'
                      AND has_column_privilege(
                          'watch_test_app',
                          'public.team_canonical_signals',
                          column_name,
                          'INSERT'
                      )
                    """
                )
                actual_canonical_insert_columns = {
                    row[0] for row in cursor.fetchall()
                }
                if actual_canonical_insert_columns != expected_canonical_insert_columns:
                    missing = sorted(
                        expected_canonical_insert_columns
                        - actual_canonical_insert_columns
                    )
                    unexpected = sorted(
                        actual_canonical_insert_columns
                        - expected_canonical_insert_columns
                    )
                    raise RuntimeError(
                        "watch_test_app team_canonical_signals INSERT privilege "
                        f"mismatch: missing={missing}; unexpected={unexpected}"
                    )
                for privilege in ("UPDATE", "DELETE", "TRUNCATE"):
                    cursor.execute(
                        "SELECT has_table_privilege("
                        "'watch_test_app', 'public.team_canonical_signals', %s)",
                        (privilege,),
                    )
                    if cursor.fetchone()[0]:
                        raise RuntimeError(
                            "watch_test_app has unexpected "
                            f"{privilege} on team_canonical_signals"
                        )
                cursor.execute(
                    "SELECT has_table_privilege("
                    "'watch_test_app', 'public.team_canonical_signals', 'INSERT')"
                )
                if cursor.fetchone()[0]:
                    raise RuntimeError(
                        "watch_test_app has an unexpected table-level "
                        "team_canonical_signals INSERT grant"
                    )
                cursor.execute(
                    "SELECT has_any_column_privilege("
                    "'watch_test_app', 'public.team_canonical_signals', 'UPDATE')"
                )
                if cursor.fetchone()[0]:
                    raise RuntimeError(
                        "watch_test_app has an unexpected column-level "
                        "team_canonical_signals UPDATE grant"
                    )
                print("TEAM_CANONICAL_SIGNALS_INSERT_PRIVILEGE_PREFLIGHT=PASS")

                expected_disposition_insert_columns = {
                    "id",
                    "team_id",
                    "signal_id",
                    "disposition",
                    "thread_id",
                    "duplicate_of_signal_id",
                    "reason_code",
                    "decided_by_task_id",
                    "identity_version",
                }
                cursor.execute(
                    """
                    SELECT column_name
                    FROM information_schema.columns
                    WHERE table_schema = 'public'
                      AND table_name = 'signal_dispositions'
                      AND has_column_privilege(
                          'watch_test_app',
                          'public.signal_dispositions',
                          column_name,
                          'INSERT'
                      )
                    """
                )
                actual_disposition_insert_columns = {
                    row[0] for row in cursor.fetchall()
                }
                if (
                    actual_disposition_insert_columns
                    != expected_disposition_insert_columns
                ):
                    missing = sorted(
                        expected_disposition_insert_columns
                        - actual_disposition_insert_columns
                    )
                    unexpected = sorted(
                        actual_disposition_insert_columns
                        - expected_disposition_insert_columns
                    )
                    raise RuntimeError(
                        "watch_test_app signal_dispositions INSERT privilege "
                        f"mismatch: missing={missing}; unexpected={unexpected}"
                    )
                cursor.execute(
                    "SELECT has_table_privilege("
                    "'watch_test_app', 'public.signal_dispositions', 'INSERT')"
                )
                if cursor.fetchone()[0]:
                    raise RuntimeError(
                        "watch_test_app has table-level signal_dispositions INSERT"
                    )
                for privilege in ("UPDATE", "DELETE", "TRUNCATE"):
                    cursor.execute(
                        "SELECT has_table_privilege("
                        "'watch_test_app', 'public.signal_dispositions', %s)",
                        (privilege,),
                    )
                    if cursor.fetchone()[0]:
                        raise RuntimeError(
                            "watch_test_app has unexpected "
                            f"{privilege} on signal_dispositions"
                        )
                cursor.execute(
                    "SELECT has_any_column_privilege("
                    "'watch_test_app', 'public.signal_dispositions', 'UPDATE')"
                )
                if cursor.fetchone()[0]:
                    raise RuntimeError(
                        "watch_test_app has column-level signal_dispositions UPDATE"
                    )
                cursor.execute(
                    "SELECT has_table_privilege("
                    "'watch_runtime', 'public.signal_dispositions', 'SELECT')"
                )
                if not cursor.fetchone()[0]:
                    raise RuntimeError(
                        "watch_runtime must retain SELECT on signal_dispositions"
                    )
                for privilege in (
                    "INSERT",
                    "UPDATE",
                    "DELETE",
                    "TRUNCATE",
                    "REFERENCES",
                    "TRIGGER",
                ):
                    cursor.execute(
                        "SELECT has_table_privilege("
                        "'watch_runtime', 'public.signal_dispositions', %s)",
                        (privilege,),
                    )
                    if cursor.fetchone()[0]:
                        raise RuntimeError(
                            "watch_runtime has unexpected "
                            f"{privilege} on signal_dispositions"
                        )
                cursor.execute(
                    "SELECT has_any_column_privilege("
                    "'watch_runtime', 'public.signal_dispositions', 'INSERT')"
                )
                if cursor.fetchone()[0]:
                    raise RuntimeError(
                        "watch_runtime has column-level signal_dispositions INSERT"
                    )
                cursor.execute(
                    "SELECT has_any_column_privilege("
                    "'watch_runtime', 'public.signal_dispositions', 'UPDATE')"
                )
                if cursor.fetchone()[0]:
                    raise RuntimeError(
                        "watch_runtime has column-level signal_dispositions UPDATE"
                    )
                cursor.execute(
                    "SELECT has_any_column_privilege("
                    "'watch_runtime', 'public.signal_dispositions', 'REFERENCES')"
                )
                if cursor.fetchone()[0]:
                    raise RuntimeError(
                        "watch_runtime has column-level signal_dispositions REFERENCES"
                    )
                print("SIGNAL_DISPOSITIONS_INSERT_PRIVILEGE_PREFLIGHT=PASS")


                rw5_insert_columns = {
                    "evidence_links": {
                        "id", "team_id", "subject_kind", "evaluation_id",
                        "hypothesis_id", "originating_task_id", "source_kind",
                        "outcome_id", "signal_id", "snapshot_ref", "snapshot_hash",
                        "stance", "quote_text", "quote_start", "quote_end",
                        "reference_key", "created_at", "team_revision", "epoch_id",
                        "accepted_at",
                    },
                    "confidence_changes": {
                        "id", "team_id", "hypothesis_id", "from_confidence",
                        "to_confidence", "cause_kind", "evidence_link_id",
                        "created_by_task_id", "idempotency_key", "created_at",
                        "team_revision", "epoch_id", "accepted_at",
                        "transition_ordinal", "policy_version", "algorithm_version",
                        "anchor_kind", "anchor_id", "window_ordinal",
                    },
                    "decay_epochs": {
                        "id", "team_id", "epoch_ordinal", "predecessor_epoch_id",
                        "transition_kind", "transition_key", "policy_version",
                        "algorithm_version", "baseline_team_revision", "origin_at",
                        "last_clock_at", "clock_rebase_generation", "status",
                        "created_by_actor", "created_at",
                    },
                    "decay_epoch_baselines": {
                        "id", "team_id", "epoch_id", "hypothesis_id",
                        "baseline_confidence", "baseline_team_revision", "baseline_at",
                        "anchor_kind", "anchor_id", "last_included_evidence_link_id",
                        "last_included_confidence_change_id", "created_at",
                    },
                    "decay_events": {
                        "id", "team_id", "epoch_id", "type", "payload", "created_at",
                    },
                }
                for table, expected_columns in rw5_insert_columns.items():
                    cursor.execute(
                        """
                        SELECT column_name
                        FROM information_schema.columns
                        WHERE table_schema = 'public'
                          AND table_name = %s
                          AND has_column_privilege(
                              'watch_test_app',
                              'public.' || table_name,
                              column_name,
                              'INSERT'
                          )
                        ORDER BY column_name
                        """,
                        (table,),
                    )
                    actual_columns = {row[0] for row in cursor.fetchall()}
                    if actual_columns != expected_columns:
                        missing = sorted(expected_columns - actual_columns)
                        unexpected = sorted(actual_columns - expected_columns)
                        raise RuntimeError(
                            f"watch_test_app {table} INSERT privilege mismatch: "
                            f"missing={missing}; unexpected={unexpected}"
                        )

                cursor.execute(
                    """
                    SELECT column_name
                    FROM information_schema.columns
                    WHERE table_schema = 'public'
                      AND table_name = 'decay_epochs'
                      AND has_column_privilege(
                          'watch_test_app', 'public.decay_epochs',
                          column_name, 'UPDATE'
                      )
                    ORDER BY column_name
                    """
                )
                actual_epoch_updates = {row[0] for row in cursor.fetchall()}
                expected_epoch_updates = {
                    "status", "last_clock_at", "clock_rebase_generation"
                }
                if actual_epoch_updates != expected_epoch_updates:
                    raise RuntimeError(
                        "watch_test_app decay_epochs UPDATE privilege mismatch: "
                        f"expected={sorted(expected_epoch_updates)}; "
                        f"actual={sorted(actual_epoch_updates)}"
                    )

                for table in (
                    "decay_epochs", "decay_epoch_baselines",
                    "decay_events", "confidence_changes",
                ):
                    for privilege in ("INSERT", "UPDATE", "DELETE", "TRUNCATE"):
                        cursor.execute(
                            "SELECT has_table_privilege('watch_test_app', %s, %s)",
                            (f"public.{table}", privilege),
                        )
                        if cursor.fetchone()[0]:
                            raise RuntimeError(
                                f"watch_test_app has table-level {privilege} "
                                f"on {table}"
                            )

                for table in (
                    "decay_epochs", "decay_epoch_baselines", "decay_events"
                ):
                    cursor.execute(
                        "SELECT has_table_privilege("
                        "'watch_runtime', %s, 'SELECT')",
                        (f"public.{table}",),
                    )
                    if not cursor.fetchone()[0]:
                        raise RuntimeError(
                            f"watch_runtime must retain SELECT on {table}"
                        )
                    for privilege in (
                        "INSERT", "UPDATE", "DELETE", "TRUNCATE", "REFERENCES",
                        "TRIGGER",
                    ):
                        cursor.execute(
                            "SELECT has_table_privilege('watch_runtime', %s, %s)",
                            (f"public.{table}", privilege),
                        )
                        if cursor.fetchone()[0]:
                            raise RuntimeError(
                                f"watch_runtime has unexpected {privilege} on {table}"
                            )
                    for privilege in ("INSERT", "UPDATE", "REFERENCES"):
                        cursor.execute(
                            "SELECT has_any_column_privilege("
                            "'watch_runtime', %s, %s)",
                            (f"public.{table}", privilege),
                        )
                        if cursor.fetchone()[0]:
                            raise RuntimeError(
                                f"watch_runtime has column-level {privilege} "
                                f"on {table}"
                            )
                print("RW5_DECAY_PRIVILEGE_PREFLIGHT=PASS")

                cursor.execute(
                    "CREATE SCHEMA watch_test_locks AUTHORIZATION watch_owner"
                )
                cursor.execute(
                    "REVOKE ALL ON SCHEMA watch_test_locks FROM PUBLIC"
                )
                cursor.execute(
                    "GRANT USAGE ON SCHEMA watch_test_locks TO watch_test_app"
                )

                function_ddl = (
                    """
                    CREATE FUNCTION watch_test_locks.lock_team(
                        p_id uuid, p_exclusive boolean
                    ) RETURNS SETOF public.teams
                    LANGUAGE plpgsql SECURITY DEFINER
                    SET search_path = pg_catalog, public
                    AS $function$
                    BEGIN
                        IF p_exclusive THEN
                            RETURN QUERY
                                SELECT * FROM public.teams
                                WHERE id = p_id FOR UPDATE;
                        ELSE
                            RETURN QUERY
                                SELECT * FROM public.teams
                                WHERE id = p_id FOR SHARE;
                        END IF;
                    END
                    $function$
                    """,
                    """
                    CREATE FUNCTION watch_test_locks.lock_team_mode(
                        p_id uuid, p_lock_mode text
                    ) RETURNS SETOF public.teams
                    LANGUAGE plpgsql SECURITY DEFINER
                    SET search_path = pg_catalog, public
                    AS $function$
                    BEGIN
                        IF p_lock_mode = 'update' THEN
                            RETURN QUERY
                                SELECT * FROM public.teams
                                WHERE id = p_id FOR UPDATE;
                        ELSIF p_lock_mode = 'no_key_update' THEN
                            RETURN QUERY
                                SELECT * FROM public.teams
                                WHERE id = p_id FOR NO KEY UPDATE;
                        ELSIF p_lock_mode = 'share' THEN
                            RETURN QUERY
                                SELECT * FROM public.teams
                                WHERE id = p_id FOR SHARE;
                        ELSIF p_lock_mode = 'key_share' THEN
                            RETURN QUERY
                                SELECT * FROM public.teams
                                WHERE id = p_id FOR KEY SHARE;
                        ELSE
                            RAISE EXCEPTION 'invalid row lock mode: %', p_lock_mode
                                USING ERRCODE = '22023';
                        END IF;
                    END
                    $function$
                    """,
                    """
                    CREATE FUNCTION watch_test_locks.lock_signal_mode(
                        p_id uuid, p_lock_mode text
                    ) RETURNS SETOF public.signals
                    LANGUAGE plpgsql SECURITY DEFINER
                    SET search_path = pg_catalog, public
                    AS $function$
                    BEGIN
                        IF p_lock_mode = 'update' THEN
                            RETURN QUERY
                                SELECT * FROM public.signals
                                WHERE id = p_id FOR UPDATE;
                        ELSIF p_lock_mode = 'no_key_update' THEN
                            RETURN QUERY
                                SELECT * FROM public.signals
                                WHERE id = p_id FOR NO KEY UPDATE;
                        ELSIF p_lock_mode = 'share' THEN
                            RETURN QUERY
                                SELECT * FROM public.signals
                                WHERE id = p_id FOR SHARE;
                        ELSIF p_lock_mode = 'key_share' THEN
                            RETURN QUERY
                                SELECT * FROM public.signals
                                WHERE id = p_id FOR KEY SHARE;
                        ELSE
                            RAISE EXCEPTION 'invalid row lock mode: %', p_lock_mode
                                USING ERRCODE = '22023';
                        END IF;
                    END
                    $function$
                    """,
                    """
                    CREATE FUNCTION watch_test_locks.lock_task(
                        p_id uuid
                    ) RETURNS SETOF public.tasks
                    LANGUAGE plpgsql SECURITY DEFINER
                    SET search_path = pg_catalog, public
                    AS $function$
                    BEGIN
                        RETURN QUERY
                            SELECT * FROM public.tasks
                            WHERE id = p_id FOR UPDATE;
                    END
                    $function$
                    """,
                    """
                    CREATE FUNCTION watch_test_locks.lock_team_policy(
                        p_team_id uuid, p_version integer, p_latest boolean
                    ) RETURNS SETOF public.team_policies
                    LANGUAGE plpgsql SECURITY DEFINER
                    SET search_path = pg_catalog, public
                    AS $function$
                    BEGIN
                        IF p_latest THEN
                            RETURN QUERY
                                SELECT * FROM public.team_policies
                                WHERE team_id = p_team_id
                                ORDER BY version DESC
                                LIMIT 1 FOR SHARE;
                        ELSE
                            RETURN QUERY
                                SELECT * FROM public.team_policies
                                WHERE team_id = p_team_id AND version = p_version
                                FOR SHARE;
                        END IF;
                    END
                    $function$
                    """,
                    """
                    CREATE FUNCTION watch_test_locks.lock_team_policies(
                        p_team_id uuid
                    ) RETURNS SETOF public.team_policies
                    LANGUAGE plpgsql SECURITY DEFINER
                    SET search_path = pg_catalog, public
                    AS $function$
                    BEGIN
                        RETURN QUERY
                            SELECT * FROM public.team_policies
                            WHERE team_id = p_team_id
                            ORDER BY id FOR SHARE;
                    END
                    $function$
                    """,
                    """
                    CREATE FUNCTION watch_test_locks.lock_thread(
                        p_id uuid, p_team_id uuid
                    ) RETURNS SETOF public.threads
                    LANGUAGE plpgsql SECURITY DEFINER
                    SET search_path = pg_catalog, public
                    AS $function$
                    BEGIN
                        RETURN QUERY
                            SELECT * FROM public.threads
                            WHERE id = p_id AND team_id = p_team_id
                            FOR UPDATE;
                    END
                    $function$
                    """,
                    """
                    CREATE FUNCTION watch_test_locks.lock_thread_mode(
                        p_id uuid, p_team_id uuid, p_lock_mode text
                    ) RETURNS SETOF public.threads
                    LANGUAGE plpgsql SECURITY DEFINER
                    SET search_path = pg_catalog, public
                    AS $function$
                    BEGIN
                        IF p_lock_mode = 'update' THEN
                            RETURN QUERY
                                SELECT * FROM public.threads
                                WHERE id = p_id AND team_id = p_team_id FOR UPDATE;
                        ELSIF p_lock_mode = 'no_key_update' THEN
                            RETURN QUERY
                                SELECT * FROM public.threads
                                WHERE id = p_id AND team_id = p_team_id
                                FOR NO KEY UPDATE;
                        ELSIF p_lock_mode = 'share' THEN
                            RETURN QUERY
                                SELECT * FROM public.threads
                                WHERE id = p_id AND team_id = p_team_id FOR SHARE;
                        ELSIF p_lock_mode = 'key_share' THEN
                            RETURN QUERY
                                SELECT * FROM public.threads
                                WHERE id = p_id AND team_id = p_team_id
                                FOR KEY SHARE;
                        ELSE
                            RAISE EXCEPTION 'invalid row lock mode: %', p_lock_mode
                                USING ERRCODE = '22023';
                        END IF;
                    END
                    $function$
                    """,
                    """
                    CREATE FUNCTION watch_test_locks.lock_hypothesis_mode(
                        p_id uuid, p_team_id uuid, p_lock_mode text
                    ) RETURNS SETOF public.hypotheses
                    LANGUAGE plpgsql SECURITY DEFINER
                    SET search_path = pg_catalog, public
                    AS $function$
                    BEGIN
                        IF p_lock_mode = 'update' THEN
                            RETURN QUERY
                                SELECT * FROM public.hypotheses
                                WHERE id = p_id AND team_id = p_team_id FOR UPDATE;
                        ELSIF p_lock_mode = 'no_key_update' THEN
                            RETURN QUERY
                                SELECT * FROM public.hypotheses
                                WHERE id = p_id AND team_id = p_team_id
                                FOR NO KEY UPDATE;
                        ELSIF p_lock_mode = 'share' THEN
                            RETURN QUERY
                                SELECT * FROM public.hypotheses
                                WHERE id = p_id AND team_id = p_team_id FOR SHARE;
                        ELSIF p_lock_mode = 'key_share' THEN
                            RETURN QUERY
                                SELECT * FROM public.hypotheses
                                WHERE id = p_id AND team_id = p_team_id
                                FOR KEY SHARE;
                        ELSE
                            RAISE EXCEPTION 'invalid row lock mode: %', p_lock_mode
                                USING ERRCODE = '22023';
                        END IF;
                    END
                    $function$
                    """,
                    """
                    CREATE FUNCTION watch_test_locks.lock_objective(
                        p_id uuid, p_exclusive boolean
                    ) RETURNS SETOF public.objectives
                    LANGUAGE plpgsql SECURITY DEFINER
                    SET search_path = pg_catalog, public
                    AS $function$
                    BEGIN
                        IF p_exclusive THEN
                            RETURN QUERY
                                SELECT * FROM public.objectives
                                WHERE id = p_id FOR UPDATE;
                        ELSE
                            RETURN QUERY
                                SELECT * FROM public.objectives
                                WHERE id = p_id FOR SHARE;
                        END IF;
                    END
                    $function$
                    """,
                    """
                    CREATE FUNCTION watch_test_locks.lock_event(
                        p_id uuid, p_exclusive boolean
                    ) RETURNS SETOF public.events
                    LANGUAGE plpgsql SECURITY DEFINER
                    SET search_path = pg_catalog, public
                    AS $function$
                    BEGIN
                        IF p_exclusive THEN
                            RETURN QUERY
                                SELECT * FROM public.events
                                WHERE id = p_id FOR UPDATE;
                        ELSE
                            RETURN QUERY
                                SELECT * FROM public.events
                                WHERE id = p_id FOR SHARE;
                        END IF;
                    END
                    $function$
                    """,
                )
                for statement in function_ddl:
                    cursor.execute(statement)

                function_signatures = {
                    "lock_team": "uuid, boolean",
                    "lock_team_mode": "uuid, text",
                    "lock_task": "uuid",
                    "lock_signal_mode": "uuid, text",
                    "lock_team_policy": "uuid, integer, boolean",
                    "lock_team_policies": "uuid",
                    "lock_thread": "uuid, uuid",
                    "lock_thread_mode": "uuid, uuid, text",
                    "lock_hypothesis_mode": "uuid, uuid, text",
                    "lock_objective": "uuid, boolean",
                    "lock_event": "uuid, boolean",
                }
                for name, signature in function_signatures.items():
                    function = f"watch_test_locks.{name}({signature})"
                    cursor.execute(f"ALTER FUNCTION {function} OWNER TO watch_owner")
                    cursor.execute(f"REVOKE ALL ON FUNCTION {function} FROM PUBLIC")
                    cursor.execute(
                        f"GRANT EXECUTE ON FUNCTION {function} TO watch_test_app"
                    )

                cursor.execute(
                    """
                    SELECT
                        has_table_privilege('watch_test_app', 'public.teams', 'UPDATE'),
                        has_table_privilege(
                            'watch_test_app', 'public.threads', 'UPDATE'
                        ),
                        has_any_column_privilege(
                            'watch_test_app', 'public.tasks', 'UPDATE'
                        ),
                        has_any_column_privilege(
                            'watch_test_app', 'public.plans', 'UPDATE'
                        ),
                        has_any_column_privilege(
                            'watch_test_app', 'public.hypotheses', 'UPDATE'
                        ),
                        has_schema_privilege('watch_test_app', 'public', 'CREATE')
                    """
                )
                (
                    team_table_update,
                    thread_table_update,
                    task_column_update,
                    plan_column_update,
                    hypothesis_column_update,
                    public_create,
                ) = cursor.fetchone()
                if any((team_table_update, thread_table_update, public_create)):
                    raise RuntimeError(
                        "watch_test_app has broad Team/Thread UPDATE or schema CREATE"
                    )
                cursor.execute(
                    """
                    SELECT table_name, column_name
                    FROM information_schema.columns
                    WHERE table_schema = 'public'
                      AND table_name IN ('teams', 'threads')
                      AND has_column_privilege(
                          'watch_test_app',
                          'public.' || table_name,
                          column_name,
                          'UPDATE'
                      )
                    """
                )
                actual_team_thread_updates = set(cursor.fetchall())
                expected_team_thread_updates = {
                    ("teams", "world_memory_revision"),
                    ("threads", "status"),
                }
                if actual_team_thread_updates != expected_team_thread_updates:
                    raise RuntimeError(
                        "watch_test_app Team/Thread UPDATE column mismatch: "
                        f"expected={sorted(expected_team_thread_updates)}; "
                        f"actual={sorted(actual_team_thread_updates)}"
                    )
                if not all(
                    (task_column_update, plan_column_update, hypothesis_column_update)
                ):
                    raise RuntimeError(
                        "watch_test_app lacks a required writer-column UPDATE grant"
                    )

                cursor.execute(
                    "SELECT rolsuper, rolcreatedb, rolcreaterole, rolreplication, "
                    "rolbypassrls FROM pg_roles WHERE rolname = 'watch_test_app'"
                )
                role_flags = cursor.fetchone()
                if role_flags != (False, False, False, False, False):
                    raise RuntimeError(
                        "watch_test_app has unexpected elevated role attributes"
                    )

        print(
            "Provisioned disposable-only watch_test_app column grants and "
            "fixed SECURITY DEFINER row-lock helpers."
        )
    except Exception as exc:
        print(
            f"Disposable application-role provisioning failed: {exc}",
            file=sys.stderr,
        )
        return 1

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
