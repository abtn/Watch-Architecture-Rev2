"""Protect the KnowledgeChunk projection through its parent Signal."""

from __future__ import annotations

from typing import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.engine import Connection

revision: str = "0023_rw4_knowledge_chunk_signal_guard"
down_revision: str | None = "0022_rw4_1_disposition_task_fk"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_RELATIONS = ("signals", "knowledge_chunks")
_LOCK_FUNCTION = "lock_rw4_knowledge_chunk_parent_signal"
_TRUNCATE_FUNCTION = "reject_rw4_knowledge_chunk_truncate"
_LOCK_TRIGGER = "trg_knowledge_chunks_rw4_parent_signal_lock"
_TRUNCATE_TRIGGER = "trg_knowledge_chunks_rw4_no_truncate"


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
            "RW4-1 PR 2 migration requires the non-login, non-superuser "
            "watch_owner role; run Alembic through watch_migrator"
        )


def _assert_projection_topology(connection: Connection) -> None:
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
            {"relations": list(_RELATIONS)},
        ).scalars()
    )
    missing = sorted(set(_RELATIONS) - actual)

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
        {"relations": list(_RELATIONS)},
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
        {"relations": list(_RELATIONS)},
    ).scalars().all()
    if missing or partitioned or inherited:
        raise RuntimeError(
            "RW4-1 PR 2 refuses missing, partitioned, or inherited projection "
            f"relations; missing={missing}, partitioned={list(partitioned)}, "
            f"inherited={list(inherited)}"
        )

    owners = connection.execute(
        sa.text(
            """
            SELECT relation.relname,
                   pg_catalog.pg_get_userbyid(relation.relowner)
            FROM pg_catalog.pg_class AS relation
            JOIN pg_catalog.pg_namespace AS namespace
              ON namespace.oid = relation.relnamespace
            WHERE namespace.nspname = 'public'
              AND relation.relname = ANY(:relations)
            ORDER BY relation.relname
            """
        ),
        {"relations": list(_RELATIONS)},
    ).all()
    if any(owner != "watch_owner" for _, owner in owners):
        raise RuntimeError(
            "RW4-1 PR 2 requires watch_owner ownership of Signals and "
            f"KnowledgeChunks: {list(owners)}"
        )


def _assert_roles(connection: Connection) -> None:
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
            "RW4-1 PR 2 requires watch_runtime and watch_test_app roles"
        )


def _create_functions(connection: Connection) -> None:
    connection.exec_driver_sql(
        """
        CREATE FUNCTION public.lock_rw4_knowledge_chunk_parent_signal()
        RETURNS trigger
        LANGUAGE plpgsql
        VOLATILE
        SECURITY DEFINER
        SET search_path = pg_catalog
        AS $function$
        BEGIN
            IF TG_OP = 'UPDATE' THEN
                IF NEW.signal_id IS DISTINCT FROM OLD.signal_id THEN
                    RAISE EXCEPTION
                        'KnowledgeChunk parent Signal identity is immutable'
                        USING ERRCODE = '55000';
                END IF;
            END IF;

            IF TG_OP = 'DELETE' THEN
                PERFORM 1
                FROM public.signals AS signal_row
                WHERE signal_row.id = OLD.signal_id
                FOR UPDATE;

                IF NOT FOUND THEN
                    RETURN OLD;
                END IF;
                RETURN OLD;
            END IF;

            PERFORM 1
            FROM public.signals AS signal_row
            WHERE signal_row.id = NEW.signal_id
            FOR UPDATE;

            IF NOT FOUND THEN
                RAISE EXCEPTION
                    'KnowledgeChunk references a missing parent Signal'
                    USING ERRCODE = '23503';
            END IF;

            RETURN NEW;
        END;
        $function$
        """
    )
    connection.exec_driver_sql(
        "REVOKE ALL ON FUNCTION "
        "public.lock_rw4_knowledge_chunk_parent_signal() FROM PUBLIC"
    )
    connection.exec_driver_sql(
        "ALTER FUNCTION public.lock_rw4_knowledge_chunk_parent_signal() "
        "OWNER TO watch_owner"
    )

    connection.exec_driver_sql(
        """
        CREATE FUNCTION public.reject_rw4_knowledge_chunk_truncate()
        RETURNS trigger
        LANGUAGE plpgsql
        VOLATILE
        SECURITY INVOKER
        SET search_path = pg_catalog
        AS $function$
        BEGIN
            RAISE EXCEPTION 'TRUNCATE is prohibited on KnowledgeChunk history'
                USING ERRCODE = '55000';
        END;
        $function$
        """
    )
    connection.exec_driver_sql(
        "REVOKE ALL ON FUNCTION "
        "public.reject_rw4_knowledge_chunk_truncate() FROM PUBLIC"
    )
    connection.exec_driver_sql(
        "ALTER FUNCTION public.reject_rw4_knowledge_chunk_truncate() "
        "OWNER TO watch_owner"
    )


def _create_triggers(connection: Connection) -> None:
    connection.exec_driver_sql(
        """
        CREATE TRIGGER trg_knowledge_chunks_rw4_parent_signal_lock
        BEFORE INSERT OR UPDATE OR DELETE ON public.knowledge_chunks
        FOR EACH ROW
        EXECUTE FUNCTION public.lock_rw4_knowledge_chunk_parent_signal()
        """
    )
    connection.exec_driver_sql(
        """
        CREATE TRIGGER trg_knowledge_chunks_rw4_no_truncate
        BEFORE TRUNCATE ON public.knowledge_chunks
        FOR EACH STATEMENT
        EXECUTE FUNCTION public.reject_rw4_knowledge_chunk_truncate()
        """
    )


def _apply_privileges(connection: Connection) -> None:
    _assert_roles(connection)
    connection.exec_driver_sql(
        "REVOKE TRUNCATE ON TABLE public.knowledge_chunks "
        "FROM PUBLIC, watch_runtime, watch_test_app"
    )


def _assert_privileges(connection: Connection) -> None:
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
            "RW4-1 PR 2 PUBLIC retains effective TRUNCATE grants: "
            f"{list(public_truncate)}"
        )

    for role_name in ("watch_runtime", "watch_test_app"):
        truncatable = connection.execute(
            sa.text(
                """
                SELECT relation.relname
                FROM pg_catalog.pg_class AS relation
                JOIN pg_catalog.pg_namespace AS namespace
                  ON namespace.oid = relation.relnamespace
                WHERE namespace.nspname = 'public'
                  AND relation.relkind IN ('r', 'p', 'f')
                  AND pg_catalog.has_table_privilege(
                      :role_name, relation.oid, 'TRUNCATE'
                  )
                ORDER BY relation.relname
                """
            ),
            {"role_name": role_name},
        ).scalars().all()
        if truncatable:
            raise RuntimeError(
                f"RW4-1 PR 2 {role_name} retains effective TRUNCATE grants: "
                f"{list(truncatable)}"
            )

        can_execute = connection.execute(
            sa.text(
                """
                SELECT
                    pg_catalog.has_function_privilege(
                        :role_name,
                        'public.lock_rw4_knowledge_chunk_parent_signal()',
                        'EXECUTE'
                    )
                    OR pg_catalog.has_function_privilege(
                        :role_name,
                        'public.reject_rw4_knowledge_chunk_truncate()',
                        'EXECUTE'
                    )
                """
            ),
            {"role_name": role_name},
        ).scalar_one()
        if can_execute:
            raise RuntimeError(
                f"RW4-1 PR 2 {role_name} must not execute trigger functions"
            )

    public_execute = connection.execute(
        sa.text(
            """
            SELECT pg_proc_row.proname
            FROM pg_catalog.pg_proc AS pg_proc_row
            JOIN pg_catalog.pg_namespace AS namespace
              ON namespace.oid = pg_proc_row.pronamespace
            CROSS JOIN LATERAL pg_catalog.aclexplode(
                COALESCE(
                    pg_proc_row.proacl,
                    pg_catalog.acldefault('f', pg_proc_row.proowner)
                )
            ) AS privilege
            WHERE namespace.nspname = 'public'
              AND pg_proc_row.proname = ANY(:functions)
              AND privilege.grantee = 0
              AND privilege.privilege_type = 'EXECUTE'
            ORDER BY pg_proc_row.proname
            """
        ),
        {"functions": [_LOCK_FUNCTION, _TRUNCATE_FUNCTION]},
    ).scalars().all()
    if public_execute:
        raise RuntimeError(
            "RW4-1 PR 2 trigger functions retain PUBLIC EXECUTE: "
            f"{list(public_execute)}"
        )


def _assert_functions_and_triggers(connection: Connection) -> None:
    function_rows = connection.execute(
        sa.text(
            """
            SELECT pg_proc_row.proname,
                   pg_catalog.pg_get_userbyid(pg_proc_row.proowner),
                   pg_proc_row.proconfig,
                   pg_proc_row.provolatile,
                   pg_proc_row.prosecdef
            FROM pg_catalog.pg_proc AS pg_proc_row
            JOIN pg_catalog.pg_namespace AS namespace
              ON namespace.oid = pg_proc_row.pronamespace
            WHERE namespace.nspname = 'public'
              AND pg_proc_row.proname = ANY(:functions)
              AND pg_proc_row.pronargs = 0
            ORDER BY pg_proc_row.proname
            """
        ),
        {"functions": [_LOCK_FUNCTION, _TRUNCATE_FUNCTION]},
    ).all()
    expected_functions = {
        _LOCK_FUNCTION: True,
        _TRUNCATE_FUNCTION: False,
    }
    if len(function_rows) != 2:
        raise RuntimeError(
            "RW4-1 PR 2 trigger functions are missing or duplicated"
        )
    for name, owner, config, volatility, security_definer in function_rows:
        if (
            owner != "watch_owner"
            or config is None
            or "search_path=pg_catalog" not in config
            or volatility != "v"
            or security_definer is not expected_functions[name]
        ):
            raise RuntimeError(
                "RW4-1 PR 2 trigger function security/ownership mismatch: "
                f"{name}, {owner}, {config}, {volatility}, {security_definer}"
            )

    trigger_rows = connection.execute(
        sa.text(
            """
            SELECT relation.relname,
                   trigger_row.tgname,
                   pg_proc_row.proname,
                   trigger_row.tgenabled,
                   trigger_row.tgtype,
                   pg_catalog.pg_get_triggerdef(trigger_row.oid, true)
            FROM pg_catalog.pg_trigger AS trigger_row
            JOIN pg_catalog.pg_class AS relation
              ON relation.oid = trigger_row.tgrelid
            JOIN pg_catalog.pg_namespace AS namespace
              ON namespace.oid = relation.relnamespace
            JOIN pg_catalog.pg_proc AS pg_proc_row
              ON pg_proc_row.oid = trigger_row.tgfoid
            WHERE namespace.nspname = 'public'
              AND relation.relname = 'knowledge_chunks'
              AND trigger_row.tgname = ANY(:triggers)
              AND NOT trigger_row.tgisinternal
            ORDER BY trigger_row.tgname
            """
        ),
        {"triggers": [_LOCK_TRIGGER, _TRUNCATE_TRIGGER]},
    ).all()
    expected = {
        _LOCK_TRIGGER: (_LOCK_FUNCTION, 31),
        _TRUNCATE_TRIGGER: (_TRUNCATE_FUNCTION, 34),
    }
    if len(trigger_rows) != 2:
        raise RuntimeError(
            "RW4-1 PR 2 KnowledgeChunk trigger inventory is incomplete"
        )
    for table_name, trigger_name, function_name, enabled, trigger_type, definition in (
        trigger_rows
    ):
        if trigger_name == _LOCK_TRIGGER:
            definition_valid = all(
                fragment in definition
                for fragment in (
                    "BEFORE",
                    "INSERT",
                    "UPDATE",
                    "DELETE",
                    "FOR EACH ROW",
                    "EXECUTE FUNCTION",
                    "lock_rw4_knowledge_chunk_parent_signal()",
                )
            )
        else:
            definition_valid = all(
                fragment in definition
                for fragment in (
                    "BEFORE TRUNCATE",
                    "FOR EACH STATEMENT",
                    "EXECUTE FUNCTION",
                    "reject_rw4_knowledge_chunk_truncate()",
                )
            )
        if (
            table_name != "knowledge_chunks"
            or function_name != expected[trigger_name][0]
            or enabled != "O"
            or trigger_type != expected[trigger_name][1]
            or not definition_valid
        ):
            raise RuntimeError(
                "RW4-1 PR 2 KnowledgeChunk trigger definition mismatch: "
                f"{trigger_rows}"
            )


def upgrade() -> None:
    connection = op.get_bind()

    # Parent-first lock order is deliberate. NOWAIT makes any overlap with an
    # indexer or direct projection writer abort the whole transaction cleanly.
    connection.exec_driver_sql(
        "LOCK TABLE public.signals, public.knowledge_chunks "
        "IN ACCESS EXCLUSIVE MODE NOWAIT;"
    )

    _assert_watch_owner(connection)
    _assert_projection_topology(connection)
    _create_functions(connection)
    _create_triggers(connection)
    _apply_privileges(connection)
    _assert_functions_and_triggers(connection)
    _assert_privileges(connection)
    _assert_projection_topology(connection)


def downgrade() -> None:
    connection = op.get_bind()

    connection.exec_driver_sql(
        "LOCK TABLE public.signals, public.knowledge_chunks "
        "IN ACCESS EXCLUSIVE MODE NOWAIT;"
    )

    _assert_watch_owner(connection)
    _assert_projection_topology(connection)
    connection.exec_driver_sql(
        "DROP TRIGGER trg_knowledge_chunks_rw4_parent_signal_lock "
        "ON public.knowledge_chunks"
    )
    connection.exec_driver_sql(
        "DROP TRIGGER trg_knowledge_chunks_rw4_no_truncate "
        "ON public.knowledge_chunks"
    )
    connection.exec_driver_sql(
        "DROP FUNCTION public.lock_rw4_knowledge_chunk_parent_signal()"
    )
    connection.exec_driver_sql(
        "DROP FUNCTION public.reject_rw4_knowledge_chunk_truncate()"
    )
