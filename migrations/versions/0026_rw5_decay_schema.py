"""Add durable decay epochs, baselines, event history, and writer guards."""

from __future__ import annotations

from typing import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.engine import Connection

revision: str = "0026_rw5_decay_schema"
down_revision: str | None = "0025_rw4_3_canonical_hash_and_receipt_index"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_FUNCTIONS = (
    "guard_rw5_decay_epoch",
    "protect_rw5_append_only",
    "guard_rw5_evidence_link_insert",
    "protect_rw5_epoch_evidence_link",
    "guard_rw5_confidence_change_insert",
    "protect_rw5_epoch_confidence_change",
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
            "RW-5 decay schema migration requires the non-login, "
            "non-superuser watch_owner role; run Alembic through watch_migrator"
        )


def _create_functions(connection: Connection) -> None:
    definitions = (
        r"""
        CREATE FUNCTION public.guard_rw5_decay_epoch()
        RETURNS trigger
        LANGUAGE plpgsql VOLATILE SECURITY INVOKER
        SET search_path = pg_catalog
        AS $function$
        DECLARE
            v_predecessor_ordinal integer;
            v_predecessor_status text;
        BEGIN
            IF TG_OP = 'INSERT' THEN
                IF NEW.status IS DISTINCT FROM 'active'
                   OR NEW.clock_rebase_generation IS DISTINCT FROM 0
                   OR NEW.last_clock_at IS DISTINCT FROM NEW.origin_at
                THEN
                    RAISE EXCEPTION 'DecayEpoch must begin active at its origin clock'
                        USING ERRCODE = '55000';
                END IF;

                IF NEW.predecessor_epoch_id IS NOT NULL THEN
                    SELECT epoch.epoch_ordinal, epoch.status
                      INTO v_predecessor_ordinal, v_predecessor_status
                      FROM public.decay_epochs AS epoch
                     WHERE epoch.id = NEW.predecessor_epoch_id
                       AND epoch.team_id = NEW.team_id;
                    IF NOT FOUND
                       OR v_predecessor_ordinal <> NEW.epoch_ordinal - 1
                       OR v_predecessor_status IS DISTINCT FROM 'superseded'
                    THEN
                        RAISE EXCEPTION 'DecayEpoch predecessor is not the superseded prior epoch'
                            USING ERRCODE = '55000';
                    END IF;
                END IF;
                RETURN NEW;
            END IF;

            IF OLD.status IS DISTINCT FROM 'active' THEN
                RAISE EXCEPTION 'superseded DecayEpoch is immutable'
                    USING ERRCODE = '55000';
            END IF;

            IF OLD.id IS DISTINCT FROM NEW.id
               OR OLD.team_id IS DISTINCT FROM NEW.team_id
               OR OLD.epoch_ordinal IS DISTINCT FROM NEW.epoch_ordinal
               OR OLD.predecessor_epoch_id IS DISTINCT FROM NEW.predecessor_epoch_id
               OR OLD.transition_kind IS DISTINCT FROM NEW.transition_kind
               OR OLD.transition_key IS DISTINCT FROM NEW.transition_key
               OR OLD.policy_version IS DISTINCT FROM NEW.policy_version
               OR OLD.algorithm_version IS DISTINCT FROM NEW.algorithm_version
               OR OLD.baseline_team_revision IS DISTINCT FROM NEW.baseline_team_revision
               OR OLD.origin_at IS DISTINCT FROM NEW.origin_at
               OR OLD.created_by_actor IS DISTINCT FROM NEW.created_by_actor
               OR OLD.created_at IS DISTINCT FROM NEW.created_at
            THEN
                RAISE EXCEPTION 'DecayEpoch identity and policy fields are immutable'
                    USING ERRCODE = '55000';
            END IF;

            IF NEW.status = 'superseded' THEN
                IF NEW.last_clock_at IS DISTINCT FROM OLD.last_clock_at
                   OR NEW.clock_rebase_generation
                      IS DISTINCT FROM OLD.clock_rebase_generation
                THEN
                    RAISE EXCEPTION 'superseding a DecayEpoch cannot change its clock'
                        USING ERRCODE = '55000';
                END IF;
            ELSIF NEW.status = 'active' THEN
                IF NOT (
                    (
                        NEW.clock_rebase_generation = OLD.clock_rebase_generation
                        AND NEW.last_clock_at >= OLD.last_clock_at
                    )
                    OR NEW.clock_rebase_generation = OLD.clock_rebase_generation + 1
                ) THEN
                    RAISE EXCEPTION 'DecayEpoch clock must advance or use one rebase generation'
                        USING ERRCODE = '55000';
                END IF;
            ELSE
                RAISE EXCEPTION 'invalid DecayEpoch lifecycle transition'
                    USING ERRCODE = '55000';
            END IF;
            RETURN NEW;
        END;
        $function$
        """,
        r"""
        CREATE FUNCTION public.protect_rw5_append_only()
        RETURNS trigger
        LANGUAGE plpgsql VOLATILE SECURITY INVOKER
        SET search_path = pg_catalog
        AS $function$
        BEGIN
            RAISE EXCEPTION 'RW-5 decay history is immutable'
                USING ERRCODE = '55000';
        END;
        $function$
        """,
        r"""
        CREATE FUNCTION public.guard_rw5_evidence_link_insert()
        RETURNS trigger
        LANGUAGE plpgsql VOLATILE SECURITY DEFINER
        SET search_path = pg_catalog
        AS $function$
        DECLARE
            v_epoch_id uuid;
            v_team_revision bigint;
        BEGIN
            IF NEW.subject_kind <> 'hypothesis' THEN
                RETURN NEW;
            END IF;

            SELECT epoch.id
              INTO v_epoch_id
              FROM public.decay_epochs AS epoch
             WHERE epoch.team_id = NEW.team_id
               AND epoch.status = 'active';

            IF FOUND THEN
                SELECT team.world_memory_revision
                  INTO v_team_revision
                  FROM public.teams AS team
                 WHERE team.id = NEW.team_id;
                IF NOT FOUND
                   OR NEW.team_revision <= 0
                   OR NEW.epoch_id IS DISTINCT FROM v_epoch_id
                   OR NEW.accepted_at IS NULL
                   OR NEW.team_revision IS DISTINCT FROM v_team_revision
                THEN
                    RAISE EXCEPTION 'hypothesis EvidenceLink must use the active epoch and current Team revision'
                        USING ERRCODE = '23514';
                END IF;
            ELSIF NEW.team_revision <> 0
               OR NEW.epoch_id IS NOT NULL
               OR NEW.accepted_at IS NOT NULL
            THEN
                RAISE EXCEPTION 'pre-epoch EvidenceLink cannot carry decay metadata'
                    USING ERRCODE = '23514';
            END IF;
            RETURN NEW;
        END;
        $function$
        """,
        r"""
        CREATE FUNCTION public.protect_rw5_epoch_evidence_link()
        RETURNS trigger
        LANGUAGE plpgsql VOLATILE SECURITY INVOKER
        SET search_path = pg_catalog
        AS $function$
        BEGIN
            IF TG_OP = 'DELETE' THEN
                IF OLD.epoch_id IS NOT NULL THEN
                    RAISE EXCEPTION 'epoch-tracked EvidenceLink is immutable'
                        USING ERRCODE = '55000';
                END IF;
                RETURN OLD;
            END IF;

            IF OLD.epoch_id IS NOT NULL OR NEW.epoch_id IS NOT NULL THEN
                RAISE EXCEPTION 'epoch-tracked EvidenceLink is immutable'
                    USING ERRCODE = '55000';
            END IF;
            RETURN NEW;
        END;
        $function$
        """,
        r"""
        CREATE FUNCTION public.guard_rw5_confidence_change_insert()
        RETURNS trigger
        LANGUAGE plpgsql VOLATILE SECURITY DEFINER
        SET search_path = pg_catalog
        AS $function$
        DECLARE
            v_epoch_id uuid;
            v_policy_version integer;
            v_algorithm_version varchar(32);
            v_team_revision bigint;
            v_max_ordinal integer;
            v_prior_confidence varchar(16);
            v_anchor_exists boolean;
        BEGIN
            SELECT epoch.id, epoch.policy_version, epoch.algorithm_version
              INTO v_epoch_id, v_policy_version, v_algorithm_version
              FROM public.decay_epochs AS epoch
             WHERE epoch.team_id = NEW.team_id
               AND epoch.status = 'active';

            IF FOUND THEN
                SELECT team.world_memory_revision
                  INTO v_team_revision
                  FROM public.teams AS team
                 WHERE team.id = NEW.team_id;
                IF NOT FOUND
                   OR NEW.team_revision <= 0
                   OR NEW.epoch_id IS DISTINCT FROM v_epoch_id
                   OR NEW.accepted_at IS NULL
                   OR NEW.transition_ordinal IS NULL
                   OR NEW.transition_ordinal <= 0
                   OR NEW.team_revision IS DISTINCT FROM v_team_revision
                THEN
                    RAISE EXCEPTION 'ConfidenceChange must use the active epoch and current Team revision'
                        USING ERRCODE = '23514';
                END IF;

                SELECT COALESCE(pg_catalog.max(change.transition_ordinal), 0)
                  INTO v_max_ordinal
                  FROM public.confidence_changes AS change
                 WHERE change.hypothesis_id = NEW.hypothesis_id
                   AND change.team_id = NEW.team_id
                   AND change.transition_ordinal IS NOT NULL;
                IF NEW.transition_ordinal <> v_max_ordinal + 1 THEN
                    RAISE EXCEPTION 'ConfidenceChange transition ordinal is not contiguous'
                        USING ERRCODE = '23514';
                END IF;

                IF v_max_ordinal > 0 THEN
                    SELECT change.to_confidence
                      INTO v_prior_confidence
                      FROM public.confidence_changes AS change
                     WHERE change.hypothesis_id = NEW.hypothesis_id
                       AND change.team_id = NEW.team_id
                       AND change.transition_ordinal = v_max_ordinal;
                    IF NOT FOUND OR NEW.from_confidence IS DISTINCT FROM v_prior_confidence
                    THEN
                        RAISE EXCEPTION 'ConfidenceChange confidence chain is broken'
                            USING ERRCODE = '23514';
                    END IF;
                END IF;

                IF NEW.cause_kind = 'decay' THEN
                    IF NEW.policy_version IS DISTINCT FROM v_policy_version
                       OR NEW.algorithm_version IS DISTINCT FROM v_algorithm_version
                    THEN
                        RAISE EXCEPTION 'decay ConfidenceChange policy pins do not match the active epoch'
                            USING ERRCODE = '23514';
                    END IF;

                    v_anchor_exists := FALSE;
                    IF NEW.anchor_kind = 'evidence_link' THEN
                        SELECT EXISTS (
                            SELECT 1
                            FROM public.evidence_links AS link
                            WHERE link.id = NEW.anchor_id
                              AND link.hypothesis_id = NEW.hypothesis_id
                              AND link.team_id = NEW.team_id
                              AND link.epoch_id = NEW.epoch_id
                              AND link.stance IN ('supports', 'challenges')
                        ) INTO v_anchor_exists;
                    ELSIF NEW.anchor_kind = 'epoch_baseline' THEN
                        SELECT EXISTS (
                            SELECT 1
                            FROM public.decay_epoch_baselines AS baseline
                            WHERE baseline.id = NEW.anchor_id
                              AND baseline.hypothesis_id = NEW.hypothesis_id
                              AND baseline.team_id = NEW.team_id
                              AND baseline.epoch_id = NEW.epoch_id
                        ) INTO v_anchor_exists;
                    ELSIF NEW.anchor_kind = 'hypothesis_created_event' THEN
                        SELECT EXISTS (
                            SELECT 1
                            FROM public.events AS event
                            WHERE event.type = 'hypothesis_created'
                              AND event.payload ->> 'hypothesis_id'
                                  = NEW.hypothesis_id::text
                              AND event.payload ->> 'team_id' = NEW.team_id::text
                              AND event.payload ->> 'epoch_id' = NEW.epoch_id::text
                        ) INTO v_anchor_exists;
                    END IF;
                    IF NOT v_anchor_exists THEN
                        RAISE EXCEPTION 'decay ConfidenceChange anchor is missing or mismatched'
                            USING ERRCODE = '23514';
                    END IF;
                END IF;
            ELSE
                IF NEW.cause_kind <> 'evidence'
                   OR NEW.team_revision <> 0
                   OR NEW.epoch_id IS NOT NULL
                   OR NEW.accepted_at IS NOT NULL
                   OR NEW.transition_ordinal IS NOT NULL
                THEN
                    RAISE EXCEPTION 'pre-epoch ConfidenceChange must be untracked evidence history'
                        USING ERRCODE = '23514';
                END IF;
            END IF;
            RETURN NEW;
        END;
        $function$
        """,
        r"""
        CREATE FUNCTION public.protect_rw5_epoch_confidence_change()
        RETURNS trigger
        LANGUAGE plpgsql VOLATILE SECURITY INVOKER
        SET search_path = pg_catalog
        AS $function$
        BEGIN
            IF TG_OP = 'DELETE' THEN
                IF OLD.epoch_id IS NOT NULL THEN
                    RAISE EXCEPTION 'epoch-tracked ConfidenceChange is immutable'
                        USING ERRCODE = '55000';
                END IF;
                RETURN OLD;
            END IF;

            IF OLD.epoch_id IS NOT NULL OR NEW.epoch_id IS NOT NULL THEN
                RAISE EXCEPTION 'epoch-tracked ConfidenceChange is immutable'
                    USING ERRCODE = '55000';
            END IF;
            RETURN NEW;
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
        CREATE TRIGGER trg_decay_epochs_guard
        BEFORE INSERT OR UPDATE ON public.decay_epochs
        FOR EACH ROW EXECUTE FUNCTION public.guard_rw5_decay_epoch()
        """,
        """
        CREATE TRIGGER trg_decay_epochs_immutable
        BEFORE DELETE ON public.decay_epochs
        FOR EACH ROW EXECUTE FUNCTION public.protect_rw5_append_only()
        """,
        """
        CREATE TRIGGER trg_decay_epochs_no_truncate
        BEFORE TRUNCATE ON public.decay_epochs
        FOR EACH STATEMENT EXECUTE FUNCTION public.protect_rw5_append_only()
        """,
        """
        CREATE TRIGGER trg_decay_epoch_baselines_immutable
        BEFORE UPDATE OR DELETE ON public.decay_epoch_baselines
        FOR EACH ROW EXECUTE FUNCTION public.protect_rw5_append_only()
        """,
        """
        CREATE TRIGGER trg_decay_epoch_baselines_no_truncate
        BEFORE TRUNCATE ON public.decay_epoch_baselines
        FOR EACH STATEMENT EXECUTE FUNCTION public.protect_rw5_append_only()
        """,
        """
        CREATE TRIGGER trg_decay_events_immutable
        BEFORE UPDATE OR DELETE ON public.decay_events
        FOR EACH ROW EXECUTE FUNCTION public.protect_rw5_append_only()
        """,
        """
        CREATE TRIGGER trg_decay_events_no_truncate
        BEFORE TRUNCATE ON public.decay_events
        FOR EACH STATEMENT EXECUTE FUNCTION public.protect_rw5_append_only()
        """,
        """
        CREATE TRIGGER trg_evidence_links_rw5_insert_guard
        BEFORE INSERT ON public.evidence_links
        FOR EACH ROW EXECUTE FUNCTION public.guard_rw5_evidence_link_insert()
        """,
        """
        CREATE TRIGGER trg_evidence_links_rw5_immutable
        BEFORE UPDATE OR DELETE ON public.evidence_links
        FOR EACH ROW EXECUTE FUNCTION public.protect_rw5_epoch_evidence_link()
        """,
        """
        CREATE TRIGGER trg_evidence_links_rw5_no_truncate
        BEFORE TRUNCATE ON public.evidence_links
        FOR EACH STATEMENT EXECUTE FUNCTION public.protect_rw5_append_only()
        """,
        """
        CREATE TRIGGER trg_confidence_changes_rw5_insert_guard
        BEFORE INSERT ON public.confidence_changes
        FOR EACH ROW EXECUTE FUNCTION public.guard_rw5_confidence_change_insert()
        """,
        """
        CREATE TRIGGER trg_confidence_changes_rw5_immutable
        BEFORE UPDATE OR DELETE ON public.confidence_changes
        FOR EACH ROW EXECUTE FUNCTION public.protect_rw5_epoch_confidence_change()
        """,
        """
        CREATE TRIGGER trg_confidence_changes_rw5_no_truncate
        BEFORE TRUNCATE ON public.confidence_changes
        FOR EACH STATEMENT EXECUTE FUNCTION public.protect_rw5_append_only()
        """,
    )
    for statement in trigger_sql:
        connection.exec_driver_sql(statement)


def _apply_privileges(connection: Connection) -> None:
    connection.exec_driver_sql(
        "REVOKE ALL ON TABLE public.decay_epochs, "
        "public.decay_epoch_baselines, public.decay_events FROM PUBLIC"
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
            "REVOKE ALL ON TABLE public.decay_epochs, "
            "public.decay_epoch_baselines, public.decay_events "
            f"FROM {role_name}"
        )
        connection.exec_driver_sql(
            "GRANT SELECT ON TABLE public.decay_epochs, "
            "public.decay_epoch_baselines, public.decay_events "
            f"TO {role_name}"
        )


def upgrade() -> None:
    connection = op.get_bind()
    _assert_watch_owner(connection)
    connection.exec_driver_sql(
        "LOCK TABLE public.evidence_links, public.confidence_changes "
        "IN ACCESS EXCLUSIVE MODE NOWAIT;"
    )

    connection.exec_driver_sql(
        """
        CREATE TABLE public.decay_epochs (
            id UUID NOT NULL,
            team_id UUID NOT NULL,
            epoch_ordinal INTEGER NOT NULL,
            predecessor_epoch_id UUID NULL,
            transition_kind VARCHAR(32) NOT NULL,
            transition_key VARCHAR(128) NOT NULL,
            policy_version INTEGER NOT NULL,
            algorithm_version VARCHAR(32) NOT NULL,
            baseline_team_revision BIGINT NOT NULL,
            origin_at TIMESTAMPTZ NOT NULL,
            last_clock_at TIMESTAMPTZ NOT NULL,
            clock_rebase_generation INTEGER NOT NULL DEFAULT 0,
            status VARCHAR(16) NOT NULL,
            created_by_actor VARCHAR(128) NOT NULL,
            created_at TIMESTAMPTZ NOT NULL,
            CONSTRAINT pk_decay_epochs PRIMARY KEY (id),
            CONSTRAINT fk_decay_epochs_team
                FOREIGN KEY (team_id) REFERENCES public.teams (id),
            CONSTRAINT fk_decay_epochs_predecessor_team
                FOREIGN KEY (predecessor_epoch_id, team_id)
                REFERENCES public.decay_epochs (id, team_id),
            CONSTRAINT fk_decay_epochs_team_policy_version
                FOREIGN KEY (team_id, policy_version)
                REFERENCES public.team_policies (team_id, version),
            CONSTRAINT uq_decay_epochs_id_team UNIQUE (id, team_id),
            CONSTRAINT uq_decay_epochs_team_ordinal UNIQUE (team_id, epoch_ordinal),
            CONSTRAINT uq_decay_epochs_team_transition_key
                UNIQUE (team_id, transition_key),
            CONSTRAINT ck_decay_epochs_epoch_ordinal CHECK (epoch_ordinal >= 1),
            CONSTRAINT ck_decay_epochs_transition_kind
                CHECK (transition_kind IN ('genesis', 'policy_change', 'algorithm_change')),
            CONSTRAINT ck_decay_epochs_transition_key
                CHECK (length(btrim(transition_key)) > 0),
            CONSTRAINT ck_decay_epochs_policy_version CHECK (policy_version >= 1),
            CONSTRAINT ck_decay_epochs_algorithm_version
                CHECK (length(btrim(algorithm_version)) > 0),
            CONSTRAINT ck_decay_epochs_baseline_team_revision
                CHECK (baseline_team_revision >= 0),
            CONSTRAINT ck_decay_epochs_clock_rebase_generation
                CHECK (clock_rebase_generation >= 0),
            CONSTRAINT ck_decay_epochs_status
                CHECK (status IN ('active', 'superseded')),
            CONSTRAINT ck_decay_epochs_created_by_actor
                CHECK (length(btrim(created_by_actor)) > 0),
            CONSTRAINT ck_decay_epochs_genesis_or_successor CHECK (
                (
                    transition_kind = 'genesis'
                    AND epoch_ordinal = 1
                    AND predecessor_epoch_id IS NULL
                )
                OR (
                    transition_kind IN ('policy_change', 'algorithm_change')
                    AND epoch_ordinal > 1
                    AND predecessor_epoch_id IS NOT NULL
                )
            ),
            CONSTRAINT ck_decay_epochs_initial_clock CHECK (
                clock_rebase_generation > 0 OR last_clock_at >= origin_at
            )
        )
        """
    )
    connection.exec_driver_sql(
        "ALTER TABLE public.decay_epochs OWNER TO watch_owner"
    )
    connection.exec_driver_sql(
        """
        CREATE UNIQUE INDEX uq_decay_epochs_genesis_team
        ON public.decay_epochs USING btree (team_id)
        WHERE transition_kind = 'genesis'
        """
    )
    connection.exec_driver_sql(
        """
        CREATE UNIQUE INDEX uq_decay_epochs_active_team
        ON public.decay_epochs USING btree (team_id)
        WHERE status = 'active'
        """
    )
    connection.exec_driver_sql(
        """
        CREATE UNIQUE INDEX uq_decay_epochs_successor_transition
        ON public.decay_epochs USING btree (
            team_id, predecessor_epoch_id, transition_kind,
            policy_version, algorithm_version
        )
        WHERE predecessor_epoch_id IS NOT NULL
        """
    )

    connection.exec_driver_sql(
        """
        ALTER TABLE public.evidence_links
            ADD COLUMN team_revision BIGINT NOT NULL DEFAULT 0,
            ADD COLUMN epoch_id UUID NULL,
            ADD COLUMN accepted_at TIMESTAMPTZ NULL
        """
    )
    connection.exec_driver_sql(
        """
        ALTER TABLE public.evidence_links
            ADD CONSTRAINT fk_evidence_links_epoch_team
                FOREIGN KEY (epoch_id, team_id)
                REFERENCES public.decay_epochs (id, team_id),
            ADD CONSTRAINT ck_evidence_links_revision_metadata CHECK (
                (
                    team_revision = 0
                    AND epoch_id IS NULL
                    AND accepted_at IS NULL
                )
                OR (
                    subject_kind = 'hypothesis'
                    AND team_revision > 0
                    AND epoch_id IS NOT NULL
                    AND accepted_at IS NOT NULL
                )
            )
        """
    )
    connection.exec_driver_sql(
        """
        CREATE INDEX ix_evidence_links_team_epoch_hyp_rev
        ON public.evidence_links USING btree (
            team_id, epoch_id, hypothesis_id, team_revision
        )
        WHERE subject_kind = 'hypothesis' AND epoch_id IS NOT NULL
        """
    )

    connection.exec_driver_sql(
        """
        ALTER TABLE public.confidence_changes
            ADD COLUMN team_revision BIGINT NOT NULL DEFAULT 0,
            ADD COLUMN epoch_id UUID NULL,
            ADD COLUMN accepted_at TIMESTAMPTZ NULL,
            ADD COLUMN transition_ordinal INTEGER NULL,
            ADD COLUMN policy_version INTEGER NULL,
            ADD COLUMN algorithm_version VARCHAR(32) NULL,
            ADD COLUMN anchor_kind VARCHAR(32) NULL,
            ADD COLUMN anchor_id UUID NULL,
            ADD COLUMN window_ordinal INTEGER NULL,
            ADD CONSTRAINT uq_confidence_changes_id_hypothesis_team
                UNIQUE (id, hypothesis_id, team_id),
            ADD CONSTRAINT fk_confidence_changes_epoch_team
                FOREIGN KEY (epoch_id, team_id)
                REFERENCES public.decay_epochs (id, team_id),
            ADD CONSTRAINT ck_confidence_changes_revision_metadata CHECK (
                (
                    team_revision = 0
                    AND epoch_id IS NULL
                    AND accepted_at IS NULL
                    AND transition_ordinal IS NULL
                )
                OR (
                    team_revision > 0
                    AND epoch_id IS NOT NULL
                    AND accepted_at IS NOT NULL
                    AND transition_ordinal IS NOT NULL
                    AND transition_ordinal > 0
                )
            ),
            ADD CONSTRAINT ck_confidence_changes_decay_fields CHECK (
                (
                    cause_kind = 'evidence'
                    AND policy_version IS NULL
                    AND algorithm_version IS NULL
                    AND anchor_kind IS NULL
                    AND anchor_id IS NULL
                    AND window_ordinal IS NULL
                )
                OR (
                    cause_kind = 'decay'
                    AND team_revision > 0
                    AND epoch_id IS NOT NULL
                    AND accepted_at IS NOT NULL
                    AND transition_ordinal IS NOT NULL
                    AND transition_ordinal > 0
                    AND policy_version IS NOT NULL
                    AND policy_version > 0
                    AND algorithm_version IS NOT NULL
                    AND length(btrim(algorithm_version)) > 0
                    AND anchor_kind IN (
                        'evidence_link', 'hypothesis_created_event', 'epoch_baseline'
                    )
                    AND anchor_id IS NOT NULL
                    AND window_ordinal IS NOT NULL
                    AND window_ordinal > 0
                )
            )
        """
    )
    connection.exec_driver_sql(
        """
        CREATE UNIQUE INDEX uq_confidence_changes_hyp_rev_ordinal
        ON public.confidence_changes USING btree (
            hypothesis_id, team_revision, transition_ordinal
        )
        WHERE transition_ordinal IS NOT NULL
        """
    )
    connection.exec_driver_sql(
        """
        CREATE UNIQUE INDEX uq_confidence_changes_hyp_ordinal
        ON public.confidence_changes USING btree (hypothesis_id, transition_ordinal)
        WHERE transition_ordinal IS NOT NULL
        """
    )
    connection.exec_driver_sql(
        """
        CREATE UNIQUE INDEX uq_confidence_changes_decay_step
        ON public.confidence_changes USING btree (
            team_id, hypothesis_id, epoch_id, policy_version,
            algorithm_version, anchor_kind, anchor_id, window_ordinal
        )
        WHERE cause_kind = 'decay'
        """
    )

    connection.exec_driver_sql(
        """
        CREATE TABLE public.decay_epoch_baselines (
            id UUID NOT NULL,
            team_id UUID NOT NULL,
            epoch_id UUID NOT NULL,
            hypothesis_id UUID NOT NULL,
            baseline_confidence VARCHAR(16) NOT NULL,
            baseline_team_revision BIGINT NOT NULL,
            baseline_at TIMESTAMPTZ NOT NULL,
            anchor_kind VARCHAR(32) NOT NULL,
            anchor_id UUID NOT NULL,
            last_included_evidence_link_id UUID NULL,
            last_included_confidence_change_id UUID NULL,
            created_at TIMESTAMPTZ NOT NULL,
            CONSTRAINT pk_decay_epoch_baselines PRIMARY KEY (id),
            CONSTRAINT fk_decay_epoch_baselines_team
                FOREIGN KEY (team_id) REFERENCES public.teams (id),
            CONSTRAINT fk_decay_epoch_baselines_epoch_team
                FOREIGN KEY (epoch_id, team_id)
                REFERENCES public.decay_epochs (id, team_id),
            CONSTRAINT fk_decay_epoch_baselines_hypothesis_team
                FOREIGN KEY (hypothesis_id, team_id)
                REFERENCES public.hypotheses (id, team_id),
            CONSTRAINT fk_decay_epoch_baselines_evidence_link
                FOREIGN KEY (
                    last_included_evidence_link_id, hypothesis_id, team_id
                )
                REFERENCES public.evidence_links (id, hypothesis_id, team_id),
            CONSTRAINT fk_decay_epoch_baselines_confidence_change
                FOREIGN KEY (
                    last_included_confidence_change_id, hypothesis_id, team_id
                )
                REFERENCES public.confidence_changes (id, hypothesis_id, team_id),
            CONSTRAINT uq_decay_epoch_baselines_epoch_hypothesis
                UNIQUE (epoch_id, hypothesis_id),
            CONSTRAINT uq_decay_epoch_baselines_id_hypothesis_team
                UNIQUE (id, hypothesis_id, team_id),
            CONSTRAINT ck_decay_epoch_baselines_confidence
                CHECK (baseline_confidence IN ('low', 'moderate', 'high')),
            CONSTRAINT ck_decay_epoch_baselines_team_revision
                CHECK (baseline_team_revision >= 0),
            CONSTRAINT ck_decay_epoch_baselines_anchor_kind
                CHECK (anchor_kind = 'epoch_baseline'),
            CONSTRAINT ck_decay_epoch_baselines_anchor_id
                CHECK (anchor_id = id)
        )
        """
    )
    connection.exec_driver_sql(
        "ALTER TABLE public.decay_epoch_baselines OWNER TO watch_owner"
    )

    connection.exec_driver_sql(
        """
        CREATE TABLE public.decay_events (
            id UUID NOT NULL,
            team_id UUID NOT NULL,
            epoch_id UUID NULL,
            type VARCHAR(64) NOT NULL,
            payload JSONB NOT NULL,
            created_at TIMESTAMPTZ NOT NULL,
            CONSTRAINT pk_decay_events PRIMARY KEY (id),
            CONSTRAINT fk_decay_events_team
                FOREIGN KEY (team_id) REFERENCES public.teams (id),
            CONSTRAINT fk_decay_events_epoch_team
                FOREIGN KEY (epoch_id, team_id)
                REFERENCES public.decay_epochs (id, team_id),
            CONSTRAINT ck_decay_events_type CHECK (
                type IN (
                    'decay_task_rejected',
                    'decay_epoch_created',
                    'decay_epoch_clock_rebased'
                )
            ),
            CONSTRAINT ck_decay_events_epoch_required CHECK (
                type = 'decay_task_rejected' OR epoch_id IS NOT NULL
            )
        )
        """
    )
    connection.exec_driver_sql(
        "ALTER TABLE public.decay_events OWNER TO watch_owner"
    )
    connection.exec_driver_sql(
        """
        CREATE INDEX ix_decay_events_team_type_created
        ON public.decay_events USING btree (team_id, type, created_at)
        """
    )

    _create_functions(connection)
    _create_triggers(connection)
    _apply_privileges(connection)


def downgrade() -> None:
    connection = op.get_bind()
    _assert_watch_owner(connection)
    connection.exec_driver_sql(
        "LOCK TABLE public.evidence_links, public.confidence_changes "
        "IN ACCESS EXCLUSIVE MODE NOWAIT;"
    )

    epoch_rows = connection.scalar(
        sa.text("SELECT EXISTS (SELECT 1 FROM public.decay_epochs)")
    )
    baseline_rows = connection.scalar(
        sa.text("SELECT EXISTS (SELECT 1 FROM public.decay_epoch_baselines)")
    )
    event_rows = connection.scalar(
        sa.text("SELECT EXISTS (SELECT 1 FROM public.decay_events)")
    )
    tracked_links = connection.scalar(
        sa.text(
            "SELECT EXISTS (SELECT 1 FROM public.evidence_links "
            "WHERE epoch_id IS NOT NULL)"
        )
    )
    tracked_changes = connection.scalar(
        sa.text(
            "SELECT EXISTS (SELECT 1 FROM public.confidence_changes "
            "WHERE epoch_id IS NOT NULL)"
        )
    )
    if any((epoch_rows, baseline_rows, event_rows, tracked_links, tracked_changes)):
        raise RuntimeError(
            "RW-5 decay schema downgrade refused: epoch-tracked history exists"
        )

    trigger_relations = (
        ("trg_confidence_changes_rw5_no_truncate", "confidence_changes"),
        ("trg_confidence_changes_rw5_immutable", "confidence_changes"),
        ("trg_confidence_changes_rw5_insert_guard", "confidence_changes"),
        ("trg_evidence_links_rw5_no_truncate", "evidence_links"),
        ("trg_evidence_links_rw5_immutable", "evidence_links"),
        ("trg_evidence_links_rw5_insert_guard", "evidence_links"),
        ("trg_decay_events_no_truncate", "decay_events"),
        ("trg_decay_events_immutable", "decay_events"),
        ("trg_decay_epoch_baselines_no_truncate", "decay_epoch_baselines"),
        ("trg_decay_epoch_baselines_immutable", "decay_epoch_baselines"),
        ("trg_decay_epochs_no_truncate", "decay_epochs"),
        ("trg_decay_epochs_immutable", "decay_epochs"),
        ("trg_decay_epochs_guard", "decay_epochs"),
    )
    for trigger_name, table_name in trigger_relations:
        connection.exec_driver_sql(
            f"DROP TRIGGER {trigger_name} ON public.{table_name}"
        )

    connection.exec_driver_sql(
        "DROP TABLE public.decay_events"
    )
    connection.exec_driver_sql(
        "DROP TABLE public.decay_epoch_baselines"
    )

    connection.exec_driver_sql(
        """
        DROP INDEX public.uq_confidence_changes_decay_step;
        DROP INDEX public.uq_confidence_changes_hyp_ordinal;
        DROP INDEX public.uq_confidence_changes_hyp_rev_ordinal;
        """
    )
    connection.exec_driver_sql(
        """
        ALTER TABLE public.confidence_changes
            DROP CONSTRAINT ck_confidence_changes_decay_fields,
            DROP CONSTRAINT ck_confidence_changes_revision_metadata,
            DROP CONSTRAINT fk_confidence_changes_epoch_team,
            DROP CONSTRAINT uq_confidence_changes_id_hypothesis_team,
            DROP COLUMN window_ordinal,
            DROP COLUMN anchor_id,
            DROP COLUMN anchor_kind,
            DROP COLUMN algorithm_version,
            DROP COLUMN policy_version,
            DROP COLUMN transition_ordinal,
            DROP COLUMN accepted_at,
            DROP COLUMN epoch_id,
            DROP COLUMN team_revision
        """
    )
    connection.exec_driver_sql(
        """
        DROP INDEX public.ix_evidence_links_team_epoch_hyp_rev;
        ALTER TABLE public.evidence_links
            DROP CONSTRAINT ck_evidence_links_revision_metadata,
            DROP CONSTRAINT fk_evidence_links_epoch_team,
            DROP COLUMN accepted_at,
            DROP COLUMN epoch_id,
            DROP COLUMN team_revision
        """
    )
    connection.exec_driver_sql(
        "DROP INDEX public.uq_decay_epochs_successor_transition"
    )
    connection.exec_driver_sql(
        "DROP INDEX public.uq_decay_epochs_active_team"
    )
    connection.exec_driver_sql(
        "DROP INDEX public.uq_decay_epochs_genesis_team"
    )
    connection.exec_driver_sql(
        "DROP TABLE public.decay_epochs"
    )
    for function_name in _FUNCTIONS:
        connection.exec_driver_sql(
            f"DROP FUNCTION public.{function_name}()"
        )
