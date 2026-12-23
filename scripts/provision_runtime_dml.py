"""Explicit, fail-closed provisioning of optional watch_runtime DML.

This script is intentionally separate from the default role provisioner. It
must be opted into for one named database and never broadens watch_runtime at
the cluster-role level.
"""

from __future__ import annotations

import argparse
import os
import sys
from typing import Any

import psycopg
from psycopg import sql
from sqlalchemy.engine import make_url

_FUNCTIONS: tuple[tuple[str, str], ...] = (
    ("lock_signal_mode", "uuid, text"),
    ("lock_event", "uuid, boolean"),
    ("lock_team_policy", "uuid, integer, boolean"),
    ("lock_team_policies", "uuid"),
    ("lock_knowledge_quality_assessment", "uuid, uuid"),
    ("lock_knowledge_revalidation_assessment", "uuid, uuid"),
    ("lock_knowledge_lifecycle_assessment", "uuid, uuid"),
)

# Every grant is column-scoped. An empty UPDATE tuple means the table is
# immutable to watch_runtime even when INSERT is required.
_DML_COLUMNS: dict[str, dict[str, tuple[str, ...]]] = {
    "tasks": {
        "insert": (
            "id", "team_id", "task_type", "signal_id", "identity_version",
            "status", "attempt_count", "policy_version", "objective_id",
            "plan_id", "plan_action_id", "allowed_writes", "budget",
            "completed_at", "max_attempts",
        ),
        "update": ("status", "attempt_count", "completed_at"),
    },
    "events": {
        "insert": ("id", "task_id", "type", "payload", "created_at"),
        "update": (),
    },
    "signals": {
        "insert": (
            "id", "domain", "source_type", "origin_url", "fetched_at",
            "content_hash", "snapshot_ref",
        ),
        "update": (),
    },
    "team_canonical_signals": {
        "insert": (
            "id", "team_id", "content_hash", "canonical_signal_id",
            "first_intake_event_id",
        ),
        "update": (),
    },
    "signal_dispositions": {
        "insert": (
            "id", "team_id", "signal_id", "disposition", "thread_id",
            "duplicate_of_signal_id", "reason_code", "decided_by_task_id",
            "identity_version",
        ),
        "update": (),
    },
    "objectives": {
        "insert": ("id", "team_id", "statement", "status"),
        "update": ("status",),
    },
    "plans": {
        "insert": (
            "id", "team_id", "objective_id", "created_by_task_id",
            "accepted_event_id", "proposal_hash", "assessment_basis",
            "assessment_created_at", "budget", "completion_condition",
        ),
        "update": ("status", "stopped_reason", "successor_plan_id"),
    },
    "plan_actions": {
        "insert": ("plan_id", "action_id", "action"),
        "update": (),
    },
    "outcomes": {
        "insert": (
            "id", "team_id", "subject_kind", "subject_id", "outcome_type",
            "expected", "observation_snapshot_ref", "observation_hash",
            "observed_at", "recorded_by_task_id",
        ),
        "update": (),
    },
    "evaluations": {
        "insert": (
            "id", "team_id", "outcome_id", "conclusion", "findings",
            "evaluator_kind", "evaluator_identity", "evaluator_revision",
            "status", "idempotency_key", "proposal_hash", "created_by_task_id",
        ),
        "update": (
            "status", "resolved_by_task_id", "resolved_at", "rejection_reason",
        ),
    },
    "evidence_links": {
        "insert": (
            "id", "team_id", "subject_kind", "evaluation_id",
            "hypothesis_id", "originating_task_id", "source_kind",
            "outcome_id", "signal_id", "snapshot_ref", "snapshot_hash",
            "stance", "quote_text", "quote_start", "quote_end",
            "reference_key", "created_at", "team_revision", "epoch_id",
            "accepted_at",
        ),
        "update": (),
    },
    "learning_changes": {
        "insert": (
            "id", "team_id", "target_kind", "target_id", "operation",
            "proposed_state", "previous_state", "committed_state",
            "evidence_basis", "evidence_basis_hash", "status",
            "idempotency_key", "proposed_by_task_id", "committed_by_task_id",
            "operator_id", "decision_reason", "created_at", "committed_at",
        ),
        "update": (
            "status", "previous_state", "committed_state",
            "committed_by_task_id", "operator_id", "decision_reason",
            "committed_at",
        ),
    },
    "learning_change_operator_provenance": {
        "insert": ("learning_change_id", "team_id", "issuer", "subject", "recorded_at"),
        "update": (),
    },
    "knowledge_items": {
        "insert": (
            "id", "team_id", "kind", "title", "statement", "body",
            "applicability", "preconditions", "assumptions", "limitations",
            "non_applicability", "failure_modes", "known_counterexamples",
            "missing_information", "uncertainty", "confidence", "status",
            "version", "last_validated_at", "review_after",
            "origin_learning_change_id", "current_learning_change_id",
            "supersedes_item_id", "superseded_by_id",
        ),
        "update": (
            "kind", "title", "statement", "body", "applicability",
            "preconditions", "assumptions", "limitations", "non_applicability",
            "failure_modes", "known_counterexamples", "missing_information",
            "uncertainty", "confidence", "status", "version",
            "last_validated_at", "review_after", "current_learning_change_id",
            "superseded_by_id", "updated_at",
        ),
    },
    "task_generation_charges": {
        "insert": (
            "id", "task_id", "attempt_count", "operation", "provider", "model",
            "pricing_revision", "max_input_tokens", "max_output_tokens",
            "input_usd_per_million_tokens", "output_usd_per_million_tokens",
            "reserved_cost_usd", "accounted_cost_usd", "input_tokens",
            "output_tokens", "request_id", "status", "failure_reason",
            "created_at", "settled_at",
        ),
        "update": (
            "accounted_cost_usd", "input_tokens", "output_tokens", "request_id",
            "status", "failure_reason", "settled_at",
        ),
    },
    "knowledge_chunks": {
        "insert": (
            "id", "signal_id", "chunk_index", "chunk_text", "chunk_hash",
            "source_snapshot_ref", "source_content_hash", "chunking_version",
            "embedding", "embedding_provider", "embedding_model",
            "embedding_revision", "embedding_configuration",
            "embedding_dimensions", "embedding_space_key",
        ),
        "update": (),
    },
    "team_experience_chunks": {
        "insert": (
            "id", "knowledge_item_id", "team_id", "item_version",
            "item_content_hash", "origin_learning_change_id",
            "current_learning_change_id", "content_hash_scheme",
            "chunk_index", "chunk_text", "chunk_hash", "chunking_version",
            "embedding", "embedding_provider", "embedding_model",
            "embedding_revision", "embedding_configuration",
            "embedding_dimensions", "embedding_space_key",
        ),
        "update": (),
    },
    "team_experience_index_state": {
        "insert": (
            "id", "knowledge_item_id", "team_id", "item_version",
            "item_content_hash", "origin_learning_change_id",
            "current_learning_change_id", "content_hash_scheme", "status",
            "embedding_space_key", "chunk_count", "last_error_kind",
            "attempt_count", "last_attempt_at", "indexed_at", "updated_at",
        ),
        "update": (
            "item_version", "item_content_hash", "origin_learning_change_id",
            "current_learning_change_id", "content_hash_scheme", "status",
            "embedding_space_key", "chunk_count", "last_error_kind",
            "attempt_count", "last_attempt_at", "indexed_at", "updated_at",
        ),
    },
    "teams": {
        "insert": (),
        "update": ("status", "world_memory_revision"),
    },
    "team_policies": {
        "insert": (),
        "update": (),
    },
    "threads": {
        "insert": (
            "id", "team_id", "domain", "title", "status", "created_at",
            "last_updated_at",
        ),
        "update": ("status",),
    },
    "hypotheses": {
        "insert": (
            "id", "team_id", "thread_id", "statement", "status",
            "confidence", "created_at", "last_touched_at",
        ),
        "update": ("status", "confidence", "last_touched_at"),
    },
    "confidence_changes": {
        "insert": (
            "id", "team_id", "hypothesis_id", "from_confidence",
            "to_confidence", "cause_kind", "evidence_link_id",
            "created_by_task_id", "idempotency_key", "team_revision",
            "epoch_id", "accepted_at", "transition_ordinal", "policy_version",
            "algorithm_version", "anchor_kind", "anchor_id", "window_ordinal",
            "created_at",
        ),
        "update": (),
    },
    "decay_epochs": {
        "insert": (
            "id", "team_id", "epoch_ordinal", "predecessor_epoch_id",
            "transition_kind", "transition_key", "policy_version",
            "algorithm_version", "baseline_team_revision", "origin_at",
            "last_clock_at", "clock_rebase_generation", "status",
            "created_by_actor", "created_at",
        ),
        "update": ("status", "last_clock_at", "clock_rebase_generation"),
    },
    "decay_epoch_baselines": {
        "insert": (
            "id", "team_id", "epoch_id", "hypothesis_id",
            "baseline_confidence", "baseline_team_revision", "baseline_at",
            "anchor_kind", "anchor_id", "last_included_evidence_link_id",
            "last_included_confidence_change_id", "created_at",
        ),
        "update": (),
    },
    "decay_events": {
        "insert": ("id", "team_id", "epoch_id", "type", "payload", "created_at"),
        "update": (),
    },
    "knowledge_quality_assessments": {
        "insert": (
            "id", "team_id", "status", "learning_change_id", "creating_task_id",
            "proposal_hash", "evidence_basis_hash", "rubric_identity",
            "rubric_revision", "evaluator_kind", "evaluator_identity",
            "evaluator_revision", "dimensions", "narrative", "lineage_report",
            "lineage_report_hash", "evidence_reference_hash",
            "assessment_payload_hash", "idempotency_key", "recorded_at",
        ),
        "update": (),
    },
    "knowledge_revalidation_assessments": {
        "insert": (
            "id", "team_id", "task_id", "task_attempt", "learning_change_id",
            "operation", "knowledge_item_id", "current_learning_change_id",
            "target_content_version", "target_content_hash",
            "target_content_hash_scheme", "target_state_hash", "proposal_hash",
            "proposed_state_hash", "evidence_basis_hash", "evidence_refs",
            "assessment_version", "evaluator_identity", "evaluator_revision",
            "freshness_disposition", "findings", "assessment_result",
            "idempotency_key", "request_hash", "request_event_id",
            "request_event_payload_hash", "recorded_event_id", "recorded_at",
            "payload_hash",
        ),
        "update": (),
    },
    "knowledge_lifecycle_assessments": {
        "insert": (
            "id", "team_id", "task_id", "task_attempt", "learning_change_id",
            "operation", "knowledge_item_id", "current_learning_change_id",
            "target_content_version", "target_content_hash",
            "target_content_hash_scheme", "target_state_hash", "proposal_hash",
            "proposed_state_hash", "evidence_basis_hash", "evidence_refs",
            "assessment_version", "operator_rationale", "findings",
            "assessment_result", "variant_payload", "successor_knowledge_item_id",
            "successor_current_learning_change_id", "successor_content_version",
            "successor_content_hash", "successor_content_hash_scheme",
            "successor_status", "successor_review_after", "successor_state_hash",
            "idempotency_key", "request_hash", "request_event_id",
            "request_event_payload_hash", "recorded_event_id", "recorded_at",
            "payload_hash",
        ),
        "update": (),
    },
    "task_knowledge_references": {
        "insert": (
            "id", "team_id", "task_id", "context_event_id",
            "context_snapshot_ref", "context_content_hash", "claim_id",
            "claim_text_hash", "knowledge_item_id", "knowledge_item_version",
            "knowledge_item_content_hash", "content_hash_scheme",
            "origin_learning_change_id", "current_learning_change_id",
            "chunk_id", "chunk_hash", "created_at",
        ),
        "update": (),
    },
    "knowledge_use_assessments": {
        "insert": (
            "id", "team_id", "task_id", "outcome_id",
            "task_knowledge_reference_id", "context_event_id",
            "context_snapshot_ref", "context_content_hash", "knowledge_item_id",
            "knowledge_item_version", "knowledge_item_content_hash",
            "content_hash_scheme", "origin_learning_change_id",
            "current_learning_change_id", "assessor_id", "idempotency_key",
            "use_classification", "rationale", "evidence_notes", "created_at",
        ),
        "update": (),
    },
}

_IMMUTABLE_TABLES = frozenset(
    {
        "signals", "events", "team_policies", "evidence_links",
        "confidence_changes", "signal_dispositions", "team_canonical_signals",
        "outcomes", "plan_actions", "learning_change_operator_provenance",
        "decay_epoch_baselines", "decay_events", "task_knowledge_references",
        "knowledge_use_assessments", "knowledge_quality_assessments",
        "knowledge_revalidation_assessments", "knowledge_lifecycle_assessments",
        "knowledge_chunks", "team_experience_chunks",
    }
)
_DELETE_TABLES = frozenset({"knowledge_chunks", "team_experience_chunks"})


class RuntimeDmlProvisionError(RuntimeError):
    """Runtime privilege provisioning refused or failed a safety assertion."""


def _qualified_table(table_name: str) -> sql.Composed:
    return sql.Identifier("public", table_name)


def _verify_runtime_lock_helpers(cursor: psycopg.Cursor[Any]) -> None:
    cursor.execute(
        """
        SELECT p.proname,
               oidvectortypes(p.proargtypes) AS argument_types,
               p.prosecdef,
               p.proowner = owner.oid AS owned_by_watch_owner,
               p.proconfig,
               NOT EXISTS (
                   SELECT 1
                   FROM aclexplode(
                       COALESCE(p.proacl, acldefault('f', p.proowner))
                   ) AS acl
                   WHERE acl.grantee = 0
                     AND acl.privilege_type = 'EXECUTE'
               ) AS public_execute_revoked
        FROM pg_proc AS p
        JOIN pg_namespace AS n ON n.oid = p.pronamespace
        CROSS JOIN pg_roles AS owner
        WHERE n.nspname = 'watch_runtime_locks'
          AND owner.rolname = 'watch_owner'
        ORDER BY p.proname, argument_types
        """
    )
    rows = cursor.fetchall()
    actual = {
        (row[0], row[1])
        for row in rows
    }
    expected = set(_FUNCTIONS)
    if actual != expected:
        raise RuntimeDmlProvisionError("runtime_lock_function_set_invalid")
    for name, arguments, security_definer, owner_ok, config, public_revoked in rows:
        del arguments
        if (
            not security_definer
            or not owner_ok
            or not isinstance(config, list)
            or "search_path=pg_catalog, public" not in config
            or not public_revoked
        ):
            raise RuntimeDmlProvisionError(
                f"runtime_lock_function_security_invalid:{name}"
            )


def _grant_runtime_dml(cursor: psycopg.Cursor[Any]) -> None:
    cursor.execute(
        "GRANT USAGE ON SCHEMA watch_runtime_locks TO watch_runtime"
    )
    for name, signature in _FUNCTIONS:
        cursor.execute(
            sql.SQL(
                "GRANT EXECUTE ON FUNCTION watch_runtime_locks.{}({}) "
                "TO watch_runtime"
            ).format(
                sql.Identifier(name),
                sql.SQL(signature),
            )
        )

    for table_name, privileges in _DML_COLUMNS.items():
        for privilege in ("insert", "update"):
            columns = privileges[privilege]
            if not columns:
                continue
            column_list = sql.SQL(", ").join(
                sql.Identifier(column) for column in columns
            )
            cursor.execute(
                sql.SQL("GRANT {} ({}) ON TABLE {} TO watch_runtime").format(
                    sql.SQL(privilege.upper()),
                    column_list,
                    _qualified_table(table_name),
                )
            )

    cursor.execute(
        """
        GRANT DELETE ON TABLE
            public.knowledge_chunks,
            public.team_experience_chunks
        TO watch_runtime
        """
    )


def _revoke_trigger_function_execute(
    cursor: psycopg.Cursor[Any],
) -> None:
    """Remove default PUBLIC execution from trigger-only functions."""
    cursor.execute(
        """
        DO $block$
        DECLARE
            trigger_function record;
        BEGIN
            FOR trigger_function IN
                SELECT
                    n.nspname AS schema_name,
                    p.proname AS function_name,
                    pg_get_function_identity_arguments(p.oid) AS identity_arguments
                FROM pg_proc AS p
                JOIN pg_namespace AS n ON n.oid = p.pronamespace
                WHERE n.nspname = 'public'
                  AND p.prorettype IN (
                      'pg_catalog.trigger'::regtype,
                      'pg_catalog.event_trigger'::regtype
                  )
            LOOP
                EXECUTE format(
                    'REVOKE EXECUTE ON FUNCTION %I.%I(%s) '
                    'FROM PUBLIC, watch_runtime',
                    trigger_function.schema_name,
                    trigger_function.function_name,
                    trigger_function.identity_arguments
                );
            END LOOP;
        END;
        $block$
        """
    )


def _verify_runtime_privileges(cursor: psycopg.Cursor[Any]) -> None:
    cursor.execute(
        """
        SELECT rol.rolsuper, rol.rolcreatedb, rol.rolcreaterole,
               rol.rolreplication, rol.rolbypassrls,
               pg_has_role(rol.oid, owner.oid, 'MEMBER') AS member_of_owner,
               pg_has_role(rol.oid, migrator.oid, 'MEMBER') AS member_of_migrator
        FROM pg_roles AS rol
        CROSS JOIN pg_roles AS owner
        CROSS JOIN pg_roles AS migrator
        WHERE rol.rolname = 'watch_runtime'
          AND owner.rolname = 'watch_owner'
          AND migrator.rolname = 'watch_migrator'
        """
    )
    role = cursor.fetchone()
    if role is None or any(role):
        raise RuntimeDmlProvisionError("watch_runtime_role_is_elevated")

    cursor.execute(
        """
        SELECT has_schema_privilege('watch_runtime', 'public', 'CREATE'),
               has_schema_privilege(
                   'watch_runtime', 'watch_runtime_locks', 'USAGE'
               ),
               has_schema_privilege(
                   'watch_test_app', 'watch_runtime_locks', 'USAGE'
               )
        """
    )
    public_create, lock_usage, test_usage = cursor.fetchone()
    if public_create or not lock_usage or test_usage:
        raise RuntimeDmlProvisionError("runtime_schema_privileges_invalid")

    for name, signature in _FUNCTIONS:
        cursor.execute(
            sql.SQL(
                "SELECT has_function_privilege("
                "'watch_runtime', 'watch_runtime_locks.{}({})', 'EXECUTE'), "
                "has_function_privilege("
                "'watch_test_app', 'watch_runtime_locks.{}({})', 'EXECUTE')"
            ).format(
                sql.Identifier(name),
                sql.SQL(signature),
                sql.Identifier(name),
                sql.SQL(signature),
            )
        )
        runtime_execute, test_execute = cursor.fetchone()
        if not runtime_execute or test_execute:
            raise RuntimeDmlProvisionError(
                f"runtime_lock_function_grants_invalid:{name}"
            )

    cursor.execute(
        """
        SELECT table_name,
               has_table_privilege(
                   'watch_runtime',
                   format('%I.%I', 'public', table_name),
                   'INSERT'
               ),
               has_table_privilege(
                   'watch_runtime',
                   format('%I.%I', 'public', table_name),
                   'UPDATE'
               ),
               has_table_privilege(
                   'watch_runtime',
                   format('%I.%I', 'public', table_name),
                   'DELETE'
               ),
               has_table_privilege(
                   'watch_runtime',
                   format('%I.%I', 'public', table_name),
                   'TRUNCATE'
               ),
               has_table_privilege(
                   'watch_runtime',
                   format('%I.%I', 'public', table_name),
                   'TRIGGER'
               )
        FROM information_schema.tables
        WHERE table_schema = 'public'
          AND table_type = 'BASE TABLE'
        ORDER BY table_name
        """
    )
    table_rows = cursor.fetchall()
    for (
        table_name,
        table_insert,
        table_update,
        table_delete,
        truncate,
        trigger,
    ) in table_rows:
        if table_insert or table_update or truncate or trigger:
            raise RuntimeDmlProvisionError(
                f"table_level_privilege_invalid:{table_name}"
            )
        if bool(table_delete) != (table_name in _DELETE_TABLES):
            raise RuntimeDmlProvisionError(
                f"table_delete_privilege_invalid:{table_name}"
            )

    # Compare every granted column with the exact source-derived matrix. This
    # catches both accidental broadening and a missing required write column.
    cursor.execute(
        """
        SELECT table_name, column_name
        FROM information_schema.columns
        WHERE table_schema = 'public'
        ORDER BY table_name, ordinal_position
        """
    )
    for table_name, column_name in cursor.fetchall():
        expected = _DML_COLUMNS.get(table_name, {})
        expected_insert = column_name in expected.get("insert", ())
        expected_update = column_name in expected.get("update", ())
        cursor.execute(
            """
            SELECT has_column_privilege(
                       'watch_runtime',
                       format('%%I.%%I', 'public', %s::text),
                       %s,
                       'INSERT'
                   ),
                   has_column_privilege(
                       'watch_runtime',
                       format('%%I.%%I', 'public', %s::text),
                       %s,
                       'UPDATE'
                   )
            """,
            (table_name, column_name, table_name, column_name),
        )
        actual_insert, actual_update = cursor.fetchone()
        if actual_insert != expected_insert or actual_update != expected_update:
            raise RuntimeDmlProvisionError(
                f"column_privilege_matrix_mismatch:{table_name}.{column_name}"
            )

    cursor.execute(
        """
        SELECT table_name
        FROM information_schema.tables
        WHERE table_schema = 'public'
          AND table_type = 'BASE TABLE'
        """
    )
    for (table_name,) in cursor.fetchall():
        if table_name in _IMMUTABLE_TABLES:
            cursor.execute(
                """
                SELECT has_table_privilege(
                           'watch_runtime',
                           format('%%I.%%I', 'public', %s::text),
                           'UPDATE'
                       ),
                       has_any_column_privilege(
                           'watch_runtime',
                           format('%%I.%%I', 'public', %s::text),
                           'UPDATE'
                       )
                """,
                (table_name, table_name),
            )
            table_update, any_column_update = cursor.fetchone()
            if table_update or any_column_update:
                raise RuntimeDmlProvisionError(
                    f"immutable_table_update_privilege_invalid:{table_name}"
                )

    cursor.execute(
        """
        SELECT EXISTS (
            SELECT 1
            FROM pg_proc AS p
            JOIN pg_namespace AS n ON n.oid = p.pronamespace
            WHERE n.nspname = 'public'
              AND p.prorettype IN (
                  'pg_catalog.trigger'::regtype,
                  'pg_catalog.event_trigger'::regtype
              )
              AND has_function_privilege('watch_runtime', p.oid, 'EXECUTE')
        )
        """
    )
    if cursor.fetchone()[0]:
        raise RuntimeDmlProvisionError("trigger_function_execute_granted")

    cursor.execute(
        """
        SELECT has_table_privilege(
            'watch_runtime', 'public.knowledge_chunks', 'DELETE'
        ),
        has_table_privilege(
            'watch_runtime', 'public.team_experience_chunks', 'DELETE'
        )
        """
    )
    if cursor.fetchone() != (True, True):
        raise RuntimeDmlProvisionError("projection_delete_privileges_missing")


def _provision(
    admin_url: str,
    *,
    opt_in: str,
    allow_persistent_watch: bool,
) -> dict[str, object]:
    if opt_in != "1":
        raise RuntimeDmlProvisionError("runtime_dml_opt_in_required")
    try:
        url = make_url(admin_url)
    except Exception as error:
        raise RuntimeDmlProvisionError("admin_database_url_invalid") from error
    if (
        url.drivername not in {"postgresql", "postgresql+psycopg"}
        or not url.database
    ):
        raise RuntimeDmlProvisionError("named_postgresql_database_required")
    if url.database.casefold() == "watch" and not allow_persistent_watch:
        raise RuntimeDmlProvisionError("persistent_watch_database_refused")

    connection_url = url.set(drivername="postgresql").render_as_string(
        hide_password=False
    )
    try:
        with psycopg.connect(connection_url) as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    """
                    SELECT current_user, current_database(), rol.rolsuper
                    FROM pg_roles AS rol
                    WHERE rol.rolname = current_user
                    """
                )
                current_user, database_name, is_superuser = cursor.fetchone()
                if not is_superuser:
                    raise RuntimeDmlProvisionError("superuser_required")
                if database_name != url.database:
                    raise RuntimeDmlProvisionError("database_identity_mismatch")

                cursor.execute(
                    """
                    SELECT
                      EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'watch_owner'),
                      EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'watch_runtime'),
                      EXISTS (
                          SELECT 1
                          FROM pg_namespace
                          WHERE nspname = 'watch_runtime_locks'
                      ),
                      (
                        SELECT n.nspowner = owner.oid
                        FROM pg_namespace AS n
                        CROSS JOIN pg_roles AS owner
                        WHERE n.nspname = 'watch_runtime_locks'
                          AND owner.rolname = 'watch_owner'
                      )
                    """
                )
                (
                    owner_exists,
                    runtime_exists,
                    schema_exists,
                    schema_owned,
                ) = cursor.fetchone()
                if not owner_exists or not runtime_exists:
                    raise RuntimeDmlProvisionError("required_runtime_roles_missing")
                if not schema_exists or not schema_owned:
                    raise RuntimeDmlProvisionError("runtime_lock_schema_invalid")

                _verify_runtime_lock_helpers(cursor)
                _grant_runtime_dml(cursor)
                _revoke_trigger_function_execute(cursor)
                _verify_runtime_privileges(cursor)
            connection.commit()
    except RuntimeDmlProvisionError:
        raise
    except Exception as error:
        raise RuntimeDmlProvisionError("runtime_dml_provisioning_failed") from error

    return {
        "database": url.database,
        "admin_role": current_user,
        "runtime_role": "watch_runtime",
        "lock_functions": len(_FUNCTIONS),
        "insert_tables": sum(
            bool(item["insert"]) for item in _DML_COLUMNS.values()
        ),
        "update_tables": sum(
            bool(item["update"]) for item in _DML_COLUMNS.values()
        ),
        "delete_tables": sorted(_DELETE_TABLES),
    }


def provision_runtime_dml(admin_url: str, *, opt_in: str) -> dict[str, object]:
    """Provision one non-persistent named database after explicit opt-in."""
    return _provision(
        admin_url,
        opt_in=opt_in,
        allow_persistent_watch=False,
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--allow-persistent-watch", action="store_true")
    parser.add_argument(
        "--admin-url",
        default=os.environ.get("DATABASE_ADMIN_URL"),
    )
    arguments = parser.parse_args(argv)
    opt_in = "1" if arguments.apply else os.environ.get(
        "WATCH_RUNTIME_DML_OPT_IN", ""
    )
    if not arguments.admin_url:
        parser.error("--admin-url or DATABASE_ADMIN_URL is required")
    if opt_in != "1":
        parser.error("explicit opt-in required: --apply or WATCH_RUNTIME_DML_OPT_IN=1")
    try:
        result = _provision(
            arguments.admin_url,
            opt_in=opt_in,
            allow_persistent_watch=arguments.allow_persistent_watch,
        )
    except RuntimeDmlProvisionError as error:
        print(f"runtime DML provisioning refused: {error}", file=sys.stderr)
        return 2
    print(result)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
