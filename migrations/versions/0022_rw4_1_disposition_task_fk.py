"""Add the D2 Task-identity FK to SignalDisposition."""

from __future__ import annotations

from typing import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.engine import Connection

revision: str = "0022_rw4_1_disposition_task_fk"
down_revision: str | None = "0021_rw4_1_signal_disposition_and_guards"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_TRIAGE_TASK_TYPE = "triage_signal"
_REQUEST_EVENT_TYPE = "triage_signal_requested"
_DISPOSITION_TASK_FK = "fk_signal_dispositions_task_identity"
_TASK_SUPPORT_INDEX = "uq_tasks_id_team_signal_identity"
_DISPOSITION_SUPPORT_INDEX = "ix_signal_dispositions_decided_by_task_identity"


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


def _assert_columns(
    connection: Connection,
    table_name: str,
    expected: dict[str, tuple[str, str | None]],
) -> None:
    rows = connection.execute(
        sa.text(
            """
            SELECT column_name, data_type, is_nullable
            FROM information_schema.columns
            WHERE table_schema = 'public'
              AND table_name = :table_name
            """
        ),
        {"table_name": table_name},
    ).all()
    actual = {row[0]: (row[1], row[2]) for row in rows}
    for column_name, specification in expected.items():
        if actual.get(column_name) is None:
            raise RuntimeError(
                f"RW4-1 PR 2 preflight requires public.{table_name}.{column_name}"
            )
        if specification[0] and actual[column_name][0] != specification[0]:
            raise RuntimeError(
                f"RW4-1 PR 2 preflight found an unexpected type for "
                f"public.{table_name}.{column_name}: {actual[column_name][0]}"
            )
        if specification[1] and actual[column_name][1] != specification[1]:
            raise RuntimeError(
                f"RW4-1 PR 2 preflight found unexpected nullability for "
                f"public.{table_name}.{column_name}: {actual[column_name][1]}"
            )


def _constraint_details(
    connection: Connection,
    table_name: str,
    constraint_name: str,
):
    return connection.execute(
        sa.text(
            """
            SELECT constraint_row.contype,
                   constraint_row.convalidated,
                   constraint_row.condeferrable,
                   pg_catalog.pg_get_constraintdef(
                       constraint_row.oid, true
                   ) AS definition,
                   ARRAY(
                       SELECT attribute.attname
                       FROM unnest(constraint_row.conkey)
                            WITH ORDINALITY AS key(attnum, ordinality)
                       JOIN pg_catalog.pg_attribute AS attribute
                         ON attribute.attrelid = constraint_row.conrelid
                        AND attribute.attnum = key.attnum
                       ORDER BY key.ordinality
                   ) AS local_columns,
                   referenced_namespace.nspname AS referenced_schema,
                   referenced_relation.relname AS referenced_table,
                   ARRAY(
                       SELECT attribute.attname
                       FROM unnest(constraint_row.confkey)
                            WITH ORDINALITY AS key(attnum, ordinality)
                       JOIN pg_catalog.pg_attribute AS attribute
                         ON attribute.attrelid = constraint_row.confrelid
                        AND attribute.attnum = key.attnum
                       ORDER BY key.ordinality
                   ) AS referenced_columns
            FROM pg_catalog.pg_constraint AS constraint_row
            JOIN pg_catalog.pg_class AS relation
              ON relation.oid = constraint_row.conrelid
            JOIN pg_catalog.pg_namespace AS namespace
              ON namespace.oid = relation.relnamespace
            LEFT JOIN pg_catalog.pg_class AS referenced_relation
              ON referenced_relation.oid = constraint_row.confrelid
            LEFT JOIN pg_catalog.pg_namespace AS referenced_namespace
              ON referenced_namespace.oid = referenced_relation.relnamespace
            WHERE namespace.nspname = 'public'
              AND relation.relname = :table_name
              AND constraint_row.conname = :constraint_name
            """
        ),
        {"table_name": table_name, "constraint_name": constraint_name},
    ).mappings().one_or_none()


def _assert_constraint(
    connection: Connection,
    *,
    table_name: str,
    constraint_name: str,
    constraint_type: str,
    columns: tuple[str, ...],
    referenced_table: str | None = None,
    referenced_columns: tuple[str, ...] | None = None,
    definition_terms: tuple[str, ...] = (),
) -> None:
    row = _constraint_details(connection, table_name, constraint_name)
    if row is None:
        raise RuntimeError(
            f"RW4-1 PR 2 preflight requires constraint "
            f"public.{table_name}.{constraint_name}"
        )
    definition = str(row["definition"]).lower()
    local_columns = tuple(row["local_columns"] or ())
    columns_match = (
        set(local_columns) == set(columns)
        if constraint_type == "c"
        else local_columns == columns
    )
    if (
        row["contype"] != constraint_type
        or not row["convalidated"]
        or not columns_match
        or any(term not in definition for term in definition_terms)
    ):
        raise RuntimeError(
            f"RW4-1 PR 2 found an invalid definition for "
            f"{table_name}.{constraint_name}: {dict(row)}"
        )
    if referenced_table is not None:
        if (
            row["referenced_schema"] != "public"
            or row["referenced_table"] != referenced_table
            or tuple(row["referenced_columns"] or ()) != referenced_columns
        ):
            raise RuntimeError(
                f"RW4-1 PR 2 found an invalid referenced key for "
                f"{table_name}.{constraint_name}: {dict(row)}"
            )


def _index_details(connection: Connection, index_name: str):
    return connection.execute(
        sa.text(
            """
            SELECT index_row.indisunique,
                   index_row.indisvalid,
                   index_row.indisready,
                   index_row.indpred IS NOT NULL AS is_partial,
                   pg_catalog.pg_get_expr(
                       index_row.indpred, index_row.indrelid
                   ) AS predicate,
                   table_namespace.nspname AS table_schema,
                   table_relation.relname AS table_name,
                   ARRAY(
                       SELECT attribute.attname
                       FROM unnest(index_row.indkey)
                            WITH ORDINALITY AS key(attnum, ordinality)
                       JOIN pg_catalog.pg_attribute AS attribute
                         ON attribute.attrelid = index_row.indrelid
                        AND attribute.attnum = key.attnum
                       ORDER BY key.ordinality
                   ) AS columns
            FROM pg_catalog.pg_index AS index_row
            JOIN pg_catalog.pg_class AS index_relation
              ON index_relation.oid = index_row.indexrelid
            JOIN pg_catalog.pg_class AS table_relation
              ON table_relation.oid = index_row.indrelid
            JOIN pg_catalog.pg_namespace AS table_namespace
              ON table_namespace.oid = table_relation.relnamespace
            WHERE table_namespace.nspname = 'public'
              AND index_relation.relname = :index_name
            """
        ),
        {"index_name": index_name},
    ).mappings().one_or_none()


def _assert_d2_schema(connection: Connection) -> None:
    _assert_columns(
        connection,
        "tasks",
        {
            "task_type": ("character varying", "NO"),
            "signal_id": ("uuid", "YES"),
            "identity_version": ("character varying", "YES"),
        },
    )
    _assert_columns(
        connection,
        "events",
        {"task_id": ("uuid", "NO"), "type": ("character varying", "NO")},
    )
    _assert_columns(
        connection,
        "signal_dispositions",
        {
            "decided_by_task_id": ("uuid", "NO"),
            "team_id": ("uuid", "NO"),
            "signal_id": ("uuid", "NO"),
            "identity_version": ("character varying", "NO"),
        },
    )

    _assert_constraint(
        connection,
        table_name="tasks",
        constraint_name="fk_tasks_signal",
        constraint_type="f",
        columns=("signal_id",),
        referenced_table="signals",
        referenced_columns=("id",),
    )
    _assert_constraint(
        connection,
        table_name="tasks",
        constraint_name="ck_tasks_triage_identity",
        constraint_type="c",
        columns=("signal_id", "identity_version", "task_type"),
        definition_terms=("triage_signal", "triage_identity_v1", "signal_id"),
    )
    _assert_constraint(
        connection,
        table_name="tasks",
        constraint_name="uq_tasks_team_signal_identity",
        constraint_type="u",
        columns=("team_id", "signal_id", "identity_version"),
    )
    _assert_constraint(
        connection,
        table_name="tasks",
        constraint_name=_TASK_SUPPORT_INDEX,
        constraint_type="u",
        columns=("id", "team_id", "signal_id", "identity_version"),
    )

    request_index = _index_details(
        connection, "uq_events_triage_signal_requested_task"
    )
    if (
        request_index is None
        or request_index["table_schema"] != "public"
        or request_index["table_name"] != "events"
        or not request_index["indisunique"]
        or not request_index["indisvalid"]
        or not request_index["indisready"]
        or not request_index["is_partial"]
        or tuple(request_index["columns"] or ()) != ("task_id",)
        or "type" not in str(request_index["predicate"]).lower()
        or "triage_signal_requested" not in str(request_index["predicate"])
    ):
        raise RuntimeError(
            "RW4-1 PR 2 preflight requires the valid D2 partial unique "
            "request-Event index on public.events(task_id)"
        )

    disposition_index = _index_details(
        connection, _DISPOSITION_SUPPORT_INDEX
    )
    if (
        disposition_index is None
        or disposition_index["table_schema"] != "public"
        or disposition_index["table_name"] != "signal_dispositions"
        or disposition_index["indisunique"]
        or not disposition_index["indisvalid"]
        or not disposition_index["indisready"]
        or disposition_index["is_partial"]
        or tuple(disposition_index["columns"] or ())
        != ("decided_by_task_id", "team_id", "signal_id", "identity_version")
    ):
        raise RuntimeError(
            "RW4-1 PR 2 preflight requires the exact disposition Task "
            "identity support index"
        )

    invalid_tasks = connection.scalar(
        sa.text(
            """
            SELECT count(*)
            FROM public.tasks AS task
            WHERE NOT (
                (
                    task.task_type = 'triage_signal'
                    AND task.signal_id IS NOT NULL
                    AND task.identity_version = 'triage_identity_v1'
                )
                OR (
                    task.task_type <> 'triage_signal'
                    AND task.signal_id IS NULL
                    AND task.identity_version IS NULL
                )
            )
            """
        )
    )
    if invalid_tasks:
        raise RuntimeError(
            "RW4-1 PR 2 preflight found Tasks that violate the merged "
            f"D2 identity invariant: {invalid_tasks}"
        )


def _history_counts(connection: Connection) -> tuple[int, int, int]:
    return (
        int(
            connection.scalar(
                sa.text("SELECT count(*) FROM public.signal_dispositions")
            )
        ),
        int(
            connection.scalar(
                sa.text(
                    "SELECT count(*) FROM public.tasks "
                    "WHERE task_type = :task_type"
                ),
                {"task_type": _TRIAGE_TASK_TYPE},
            )
        ),
        int(
            connection.scalar(
                sa.text(
                    "SELECT count(*) FROM public.events WHERE type = :event_type"
                ),
                {"event_type": _REQUEST_EVENT_TYPE},
            )
        ),
    )


def _assert_empty_cutover_boundary(connection: Connection) -> None:
    disposition_count, triage_task_count, request_event_count = _history_counts(
        connection
    )
    if disposition_count or triage_task_count or request_event_count:
        raise RuntimeError(
            "RW4-1 PR 2 refuses pre-gate triage/disposition history; "
            f"signal_dispositions={disposition_count}, "
            f"triage_signal_tasks={triage_task_count}, "
            f"triage_signal_requested_events={request_event_count}. "
            "No rows will be repaired, deleted, or backfilled."
        )


def _assert_disposition_select_only(connection: Connection) -> None:
    roles = connection.execute(
        sa.text(
            """
            SELECT rolname
            FROM pg_catalog.pg_roles
            WHERE rolname = ANY(:roles)
            """
        ),
        {"roles": ["watch_runtime", "watch_test_app"]},
    ).scalars().all()
    if set(roles) != {"watch_runtime", "watch_test_app"}:
        raise RuntimeError(
            "RW4-1 PR 2 requires both watch_runtime and watch_test_app roles"
        )

    public_grants = connection.execute(
        sa.text(
            """
            SELECT privilege.privilege_type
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
              AND relation.relname = 'signal_dispositions'
              AND privilege.grantee = 0
            ORDER BY privilege.privilege_type
            """
        )
    ).scalars().all()
    if public_grants:
        raise RuntimeError(
            "RW4-1 PR 2 requires no PUBLIC grants on signal_dispositions; "
            f"found={list(public_grants)}"
        )

    for role_name in ("watch_runtime", "watch_test_app"):
        privileges = connection.execute(
            sa.text(
                """
                SELECT
                    pg_catalog.has_table_privilege(
                        :role, 'public.signal_dispositions', 'SELECT'
                    ) AS can_select,
                    pg_catalog.has_table_privilege(
                        :role, 'public.signal_dispositions', 'INSERT'
                    )
                    OR pg_catalog.has_any_column_privilege(
                        :role, 'public.signal_dispositions', 'INSERT'
                    ) AS can_insert,
                    pg_catalog.has_table_privilege(
                        :role, 'public.signal_dispositions', 'UPDATE'
                    )
                    OR pg_catalog.has_any_column_privilege(
                        :role, 'public.signal_dispositions', 'UPDATE'
                    ) AS can_update,
                    pg_catalog.has_table_privilege(
                        :role, 'public.signal_dispositions', 'DELETE'
                    ) AS can_delete,
                    pg_catalog.has_table_privilege(
                        :role, 'public.signal_dispositions', 'TRUNCATE'
                    ) AS can_truncate,
                    pg_catalog.has_table_privilege(
                        :role, 'public.signal_dispositions', 'REFERENCES'
                    )
                    OR pg_catalog.has_any_column_privilege(
                        :role, 'public.signal_dispositions', 'REFERENCES'
                    ) AS can_reference,
                    pg_catalog.has_table_privilege(
                        :role, 'public.signal_dispositions', 'TRIGGER'
                    ) AS can_trigger
                """
            ),
            {"role": role_name},
        ).one()
        if not privileges[0] or any(privileges[1:]):
            raise RuntimeError(
                "RW4-1 PR 2 must preserve SELECT-only access to "
                f"signal_dispositions for {role_name}; found={tuple(privileges)}"
            )


def _assert_composite_fk(connection: Connection) -> None:
    row = _constraint_details(
        connection, "signal_dispositions", _DISPOSITION_TASK_FK
    )
    if (
        row is None
        or row["contype"] != "f"
        or not row["convalidated"]
        or row["condeferrable"]
        or row["referenced_schema"] != "public"
        or row["referenced_table"] != "tasks"
        or tuple(row["local_columns"] or ())
        != ("decided_by_task_id", "team_id", "signal_id", "identity_version")
        or tuple(row["referenced_columns"] or ())
        != ("id", "team_id", "signal_id", "identity_version")
    ):
        raise RuntimeError(
            "RW4-1 PR 2 composite Task FK has an unexpected catalog definition"
        )
    constraint = connection.execute(
        sa.text(
            """
            SELECT confupdtype, confdeltype, confmatchtype
            FROM pg_catalog.pg_constraint
            WHERE conname = :constraint_name
              AND conrelid = 'public.signal_dispositions'::regclass
            """
        ),
        {"constraint_name": _DISPOSITION_TASK_FK},
    ).one_or_none()
    if constraint is None or tuple(constraint) != ("r", "r", "s"):
        raise RuntimeError(
            "RW4-1 PR 2 composite Task FK must use RESTRICT/RESTRICT/MATCH SIMPLE"
        )


def upgrade() -> None:
    connection = op.get_bind()

    # This is the first potentially waiting operation and the only lock
    # acquisition in this migration. PostgreSQL DDL is transactional.
    connection.exec_driver_sql(
        "LOCK TABLE public.tasks, public.events, public.signal_dispositions "
        "IN SHARE ROW EXCLUSIVE MODE NOWAIT;"
    )

    _assert_watch_owner(connection)
    _assert_empty_cutover_boundary(connection)
    _assert_d2_schema(connection)

    connection.exec_driver_sql(
        """
        ALTER TABLE public.signal_dispositions
            ADD CONSTRAINT fk_signal_dispositions_task_identity
            FOREIGN KEY (
                decided_by_task_id, team_id, signal_id, identity_version
            )
            REFERENCES public.tasks (
                id, team_id, signal_id, identity_version
            )
            ON UPDATE RESTRICT ON DELETE RESTRICT NOT DEFERRABLE
        """
    )

    _assert_composite_fk(connection)
    _assert_disposition_select_only(connection)


def downgrade() -> None:
    connection = op.get_bind()

    connection.exec_driver_sql(
        "LOCK TABLE public.tasks, public.events, public.signal_dispositions "
        "IN SHARE ROW EXCLUSIVE MODE NOWAIT;"
    )

    _assert_watch_owner(connection)
    _assert_empty_cutover_boundary(connection)
    _assert_composite_fk(connection)
    connection.exec_driver_sql(
        "ALTER TABLE public.signal_dispositions "
        "DROP CONSTRAINT fk_signal_dispositions_task_identity"
    )
