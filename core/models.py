"""Minimal persistence mappings for the K1 ingestion path."""

from datetime import datetime
from decimal import Decimal
from typing import Any
from uuid import UUID

import sqlalchemy as sa
from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    DateTime,
    FetchedValue,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Numeric,
    PrimaryKeyConstraint,
    SmallInteger,
    String,
    Text,
    UniqueConstraint,
    Uuid,
    func,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.ext.hybrid import hybrid_property
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from core.vector_type import Vector


class Base(DeclarativeBase):
    pass


class Team(Base):
    __tablename__ = "teams"
    __table_args__ = (
        CheckConstraint(
            "world_memory_revision >= 0",
            name="ck_teams_world_memory_revision_nonnegative",
        ),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True)
    domain: Mapped[str] = mapped_column(String, nullable=False)
    status: Mapped[str] = mapped_column(String, nullable=False)
    world_memory_revision: Mapped[int] = mapped_column(
        BigInteger, nullable=False, default=0, server_default="0"
    )


class TeamPolicy(Base):
    __tablename__ = "team_policies"
    __table_args__ = (
        UniqueConstraint("team_id", "version", name="uq_team_policies_team_version"),
        CheckConstraint(
            "schema_version IN (1, 2)",
            name="ck_team_policies_schema_version",
        ),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True)
    team_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("teams.id"), nullable=False
    )
    version: Mapped[int] = mapped_column(nullable=False)
    rules: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    schema_version: Mapped[int] = mapped_column(
        nullable=False, default=1, server_default="1"
    )


class DecayEpoch(Base):
    """One immutable decay-policy epoch and its monotonic database clock."""

    __tablename__ = "decay_epochs"
    __table_args__ = (
        ForeignKeyConstraint(
            ["team_id"], ["teams.id"], name="fk_decay_epochs_team"
        ),
        ForeignKeyConstraint(
            ["predecessor_epoch_id", "team_id"],
            ["decay_epochs.id", "decay_epochs.team_id"],
            name="fk_decay_epochs_predecessor_team",
        ),
        ForeignKeyConstraint(
            ["team_id", "policy_version"],
            ["team_policies.team_id", "team_policies.version"],
            name="fk_decay_epochs_team_policy_version",
        ),
        UniqueConstraint("id", "team_id", name="uq_decay_epochs_id_team"),
        UniqueConstraint(
            "team_id", "epoch_ordinal", name="uq_decay_epochs_team_ordinal"
        ),
        UniqueConstraint(
            "team_id", "transition_key", name="uq_decay_epochs_team_transition_key"
        ),
        CheckConstraint("epoch_ordinal >= 1", name="ck_decay_epochs_epoch_ordinal"),
        CheckConstraint(
            "transition_kind IN ('genesis', 'policy_change', 'algorithm_change')",
            name="ck_decay_epochs_transition_kind",
        ),
        CheckConstraint(
            "length(btrim(transition_key)) > 0",
            name="ck_decay_epochs_transition_key",
        ),
        CheckConstraint("policy_version >= 1", name="ck_decay_epochs_policy_version"),
        CheckConstraint(
            "length(btrim(algorithm_version)) > 0",
            name="ck_decay_epochs_algorithm_version",
        ),
        CheckConstraint(
            "baseline_team_revision >= 0",
            name="ck_decay_epochs_baseline_team_revision",
        ),
        CheckConstraint(
            "clock_rebase_generation >= 0",
            name="ck_decay_epochs_clock_rebase_generation",
        ),
        CheckConstraint(
            "status IN ('active', 'superseded')",
            name="ck_decay_epochs_status",
        ),
        CheckConstraint(
            "length(btrim(created_by_actor)) > 0",
            name="ck_decay_epochs_created_by_actor",
        ),
        CheckConstraint(
            "(transition_kind = 'genesis' AND epoch_ordinal = 1 "
            "AND predecessor_epoch_id IS NULL) OR "
            "(transition_kind IN ('policy_change', 'algorithm_change') "
            "AND epoch_ordinal > 1 AND predecessor_epoch_id IS NOT NULL)",
            name="ck_decay_epochs_genesis_or_successor",
        ),
        CheckConstraint(
            "clock_rebase_generation > 0 OR last_clock_at >= origin_at",
            name="ck_decay_epochs_initial_clock",
        ),
        Index(
            "uq_decay_epochs_genesis_team",
            "team_id",
            unique=True,
            postgresql_where=sa.text("transition_kind = 'genesis'"),
        ),
        Index(
            "uq_decay_epochs_active_team",
            "team_id",
            unique=True,
            postgresql_where=sa.text("status = 'active'"),
        ),
        Index(
            "uq_decay_epochs_successor_transition",
            "team_id",
            "predecessor_epoch_id",
            "transition_kind",
            "policy_version",
            "algorithm_version",
            unique=True,
            postgresql_where=sa.text("predecessor_epoch_id IS NOT NULL"),
        ),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True)
    team_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    epoch_ordinal: Mapped[int] = mapped_column(sa.Integer, nullable=False)
    predecessor_epoch_id: Mapped[UUID | None] = mapped_column(
        Uuid(as_uuid=True), nullable=True
    )
    transition_kind: Mapped[str] = mapped_column(String(32), nullable=False)
    transition_key: Mapped[str] = mapped_column(String(128), nullable=False)
    policy_version: Mapped[int] = mapped_column(sa.Integer, nullable=False)
    algorithm_version: Mapped[str] = mapped_column(String(32), nullable=False)
    baseline_team_revision: Mapped[int] = mapped_column(BigInteger, nullable=False)
    origin_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    last_clock_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    clock_rebase_generation: Mapped[int] = mapped_column(
        sa.Integer, nullable=False, default=0, server_default="0"
    )
    status: Mapped[str] = mapped_column(String(16), nullable=False)
    created_by_actor: Mapped[str] = mapped_column(String(128), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )


class DecayEpochBaseline(Base):
    """Immutable confidence anchor for one Hypothesis in one decay epoch."""

    __tablename__ = "decay_epoch_baselines"
    __table_args__ = (
        ForeignKeyConstraint(
            ["team_id"], ["teams.id"], name="fk_decay_epoch_baselines_team"
        ),
        ForeignKeyConstraint(
            ["epoch_id", "team_id"],
            ["decay_epochs.id", "decay_epochs.team_id"],
            name="fk_decay_epoch_baselines_epoch_team",
        ),
        ForeignKeyConstraint(
            ["hypothesis_id", "team_id"],
            ["hypotheses.id", "hypotheses.team_id"],
            name="fk_decay_epoch_baselines_hypothesis_team",
        ),
        ForeignKeyConstraint(
            ["last_included_evidence_link_id", "hypothesis_id", "team_id"],
            [
                "evidence_links.id",
                "evidence_links.hypothesis_id",
                "evidence_links.team_id",
            ],
            name="fk_decay_epoch_baselines_evidence_link",
        ),
        ForeignKeyConstraint(
            [
                "last_included_confidence_change_id",
                "hypothesis_id",
                "team_id",
            ],
            [
                "confidence_changes.id",
                "confidence_changes.hypothesis_id",
                "confidence_changes.team_id",
            ],
            name="fk_decay_epoch_baselines_confidence_change",
        ),
        UniqueConstraint(
            "epoch_id",
            "hypothesis_id",
            name="uq_decay_epoch_baselines_epoch_hypothesis",
        ),
        UniqueConstraint(
            "id",
            "hypothesis_id",
            "team_id",
            name="uq_decay_epoch_baselines_id_hypothesis_team",
        ),
        CheckConstraint(
            "baseline_confidence IN ('low', 'moderate', 'high')",
            name="ck_decay_epoch_baselines_confidence",
        ),
        CheckConstraint(
            "baseline_team_revision >= 0",
            name="ck_decay_epoch_baselines_team_revision",
        ),
        CheckConstraint(
            "anchor_kind = 'epoch_baseline'",
            name="ck_decay_epoch_baselines_anchor_kind",
        ),
        CheckConstraint("anchor_id = id", name="ck_decay_epoch_baselines_anchor_id"),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True)
    team_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    epoch_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    hypothesis_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    baseline_confidence: Mapped[str] = mapped_column(String(16), nullable=False)
    baseline_team_revision: Mapped[int] = mapped_column(BigInteger, nullable=False)
    baseline_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    anchor_kind: Mapped[str] = mapped_column(String(32), nullable=False)
    anchor_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    last_included_evidence_link_id: Mapped[UUID | None] = mapped_column(
        Uuid(as_uuid=True), nullable=True
    )
    last_included_confidence_change_id: Mapped[UUID | None] = mapped_column(
        Uuid(as_uuid=True), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )


class DecayEvent(Base):
    """Immutable operational event outside the Task-attributed Event ledger."""

    __tablename__ = "decay_events"
    __table_args__ = (
        ForeignKeyConstraint(
            ["team_id"], ["teams.id"], name="fk_decay_events_team"
        ),
        ForeignKeyConstraint(
            ["epoch_id", "team_id"],
            ["decay_epochs.id", "decay_epochs.team_id"],
            name="fk_decay_events_epoch_team",
        ),
        CheckConstraint(
            "type IN ('decay_task_rejected', 'decay_epoch_created', "
            "'decay_epoch_clock_rebased')",
            name="ck_decay_events_type",
        ),
        CheckConstraint(
            "type = 'decay_task_rejected' OR epoch_id IS NOT NULL",
            name="ck_decay_events_epoch_required",
        ),
        Index(
            "ix_decay_events_team_type_created",
            "team_id",
            "type",
            "created_at",
        ),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True)
    team_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    epoch_id: Mapped[UUID | None] = mapped_column(Uuid(as_uuid=True), nullable=True)
    type: Mapped[str] = mapped_column(String(64), nullable=False)
    payload: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )


class Objective(Base):
    __tablename__ = "objectives"
    __table_args__ = (
        CheckConstraint(
            "status IN ('draft', 'active', 'paused', 'blocked', "
            "'completed', 'cancelled')",
            name="ck_objectives_status",
        ),
        UniqueConstraint("id", "team_id", name="uq_objectives_id_team"),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True)
    team_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("teams.id"), nullable=False
    )
    statement: Mapped[str] = mapped_column(String, nullable=False)
    status: Mapped[str] = mapped_column(
        String, nullable=False, default="draft", server_default="draft"
    )


class Plan(Base):
    __tablename__ = "plans"
    __table_args__ = (
        ForeignKeyConstraint(
            ["objective_id", "team_id"],
            ["objectives.id", "objectives.team_id"],
            name="fk_plans_objective_team",
        ),
        UniqueConstraint("id", "team_id", name="uq_plans_id_team"),
        UniqueConstraint("id", "objective_id", name="uq_plans_id_objective"),
        UniqueConstraint("accepted_event_id", name="uq_plans_accepted_event"),
        UniqueConstraint("created_by_task_id", name="uq_plans_created_by_task"),
        CheckConstraint(
            "status IN ('active', 'completed', 'stopped')", name="ck_plans_status"
        ),
        CheckConstraint(
            "stopped_reason IS NULL OR "
            "stopped_reason IN ('abandoned', 'invalidated', 'superseded')",
            name="ck_plans_stopped_reason",
        ),
        CheckConstraint(
            "(status = 'stopped' AND stopped_reason IS NOT NULL AND "
            "((stopped_reason = 'superseded' AND successor_plan_id IS NOT NULL "
            "AND successor_plan_id <> id) OR "
            "(stopped_reason <> 'superseded' AND successor_plan_id IS NULL))) OR "
            "(status <> 'stopped' AND stopped_reason IS NULL AND "
            "successor_plan_id IS NULL)",
            name="ck_plans_lifecycle_state",
        ),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True)
    team_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("teams.id"), nullable=False
    )
    objective_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    created_by_task_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("tasks.id"), nullable=False
    )
    accepted_event_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("events.id"), nullable=False
    )
    proposal_hash: Mapped[str] = mapped_column(String, nullable=False)
    assessment_basis: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    assessment_created_at: Mapped[str] = mapped_column(String, nullable=False)
    budget: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    completion_condition: Mapped[str] = mapped_column(String, nullable=False)
    status: Mapped[str] = mapped_column(
        String, nullable=False, default="active", server_default="active"
    )
    stopped_reason: Mapped[str | None] = mapped_column(String, nullable=True)
    successor_plan_id: Mapped[UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("plans.id", name="fk_plans_successor"),
        nullable=True,
    )


class PlanAction(Base):
    __tablename__ = "plan_actions"
    __table_args__ = (
        ForeignKeyConstraint(["plan_id"], ["plans.id"], name="fk_plan_actions_plan"),
        UniqueConstraint("plan_id", "action_id", name="uq_plan_actions_plan_action"),
    )

    plan_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True)
    action_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True)
    action: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)


class Task(Base):
    __tablename__ = "tasks"
    __table_args__ = (
        ForeignKeyConstraint(
            ["team_id", "policy_version"],
            ["team_policies.team_id", "team_policies.version"],
            name="fk_tasks_team_policy_version",
        ),
        ForeignKeyConstraint(
            ["objective_id", "team_id"],
            ["objectives.id", "objectives.team_id"],
            name="fk_tasks_objective_team",
        ),
        ForeignKeyConstraint(
            ["plan_id", "team_id"],
            ["plans.id", "plans.team_id"],
            name="fk_tasks_plan_team",
        ),
        ForeignKeyConstraint(
            ["plan_id", "objective_id"],
            ["plans.id", "plans.objective_id"],
            name="fk_tasks_plan_objective",
        ),
        ForeignKeyConstraint(
            ["plan_id", "plan_action_id"],
            ["plan_actions.plan_id", "plan_actions.action_id"],
            name="fk_tasks_plan_action",
        ),
        UniqueConstraint("plan_id", "plan_action_id", name="uq_tasks_plan_action"),
        UniqueConstraint("id", "team_id", name="uq_tasks_id_team"),
        UniqueConstraint(
            "team_id", "signal_id", "identity_version",
            name="uq_tasks_team_signal_identity",
        ),
        UniqueConstraint(
            "id", "team_id", "signal_id", "identity_version",
            name="uq_tasks_id_team_signal_identity",
        ),
        CheckConstraint(
            "(task_type = 'triage_signal' AND signal_id IS NOT NULL "
            "AND identity_version IS NOT NULL "
            "AND identity_version = 'triage_identity_v1') "
            "OR (task_type <> 'triage_signal' AND signal_id IS NULL "
            "AND identity_version IS NULL)",
            name="ck_tasks_triage_identity",
        ),
        CheckConstraint(
            "(plan_id IS NULL) = (plan_action_id IS NULL)",
            name="ck_tasks_plan_action_pair",
        ),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True)
    team_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("teams.id"), nullable=False
    )
    task_type: Mapped[str] = mapped_column(String, nullable=False)
    signal_id: Mapped[UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("signals.id", name="fk_tasks_signal"),
        nullable=True,
    )
    identity_version: Mapped[str | None] = mapped_column(String, nullable=True)
    status: Mapped[str] = mapped_column(String, nullable=False)
    attempt_count: Mapped[int] = mapped_column(
        nullable=False, default=0, server_default="0"
    )
    policy_version: Mapped[int] = mapped_column(nullable=False)
    objective_id: Mapped[UUID | None] = mapped_column(Uuid(as_uuid=True), nullable=True)
    plan_id: Mapped[UUID | None] = mapped_column(Uuid(as_uuid=True), nullable=True)
    plan_action_id: Mapped[UUID | None] = mapped_column(
        Uuid(as_uuid=True), nullable=True
    )
    allowed_writes: Mapped[list[str]] = mapped_column(JSONB, nullable=False)
    budget: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    completed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    max_attempts: Mapped[int] = mapped_column(
        nullable=False, default=3, server_default="3"
    )


class Signal(Base):
    __tablename__ = "signals"
    __table_args__ = (
        CheckConstraint(
            "content_hash ~ '^sha256:[0-9a-f]{64}$'",
            name="ck_signals_content_hash",
        ),
        UniqueConstraint(
            "origin_url", "content_hash", name="uq_signals_origin_content_hash"
        ),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True)
    domain: Mapped[str] = mapped_column(String, nullable=False)
    source_type: Mapped[str] = mapped_column(String, nullable=False)
    origin_url: Mapped[str] = mapped_column(String, nullable=False)
    fetched_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    content_hash: Mapped[str] = mapped_column(String, nullable=False)
    snapshot_ref: Mapped[str] = mapped_column(String, nullable=False)


class Event(Base):
    __tablename__ = "events"
    __table_args__ = (
        UniqueConstraint("id", "task_id", name="uq_events_id_task"),
        Index("ix_events_task_id_type", "task_id", "type"),
        Index(
            "uq_events_triage_signal_requested_task",
            "task_id",
            unique=True,
            postgresql_where=sa.text("type = 'triage_signal_requested'"),
        ),
        Index(
            "uq_events_triage_signal_assessed_task",
            "task_id",
            unique=True,
            postgresql_where=sa.text("type = 'triage_signal_assessed'"),
        ),
        Index(
            "uq_events_thread_reactivated_task",
            "task_id",
            unique=True,
            postgresql_where=sa.text("type = 'thread_reactivated'"),
        ),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True)
    task_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("tasks.id"), nullable=False
    )
    type: Mapped[str] = mapped_column(String, nullable=False)
    payload: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    intake_witness_version: Mapped[int | None] = mapped_column(
        SmallInteger, FetchedValue(), nullable=True
    )


class TeamCanonicalSignal(Base):
    __tablename__ = "team_canonical_signals"
    __table_args__ = (
        PrimaryKeyConstraint("id", name="pk_team_canonical_signals"),
        ForeignKeyConstraint(
            ["team_id"],
            ["teams.id"],
            name="fk_team_canonical_signals_team",
            onupdate="RESTRICT",
            ondelete="RESTRICT",
            deferrable=False,
        ),
        ForeignKeyConstraint(
            ["canonical_signal_id"],
            ["signals.id"],
            name="fk_team_canonical_signals_signal",
            onupdate="RESTRICT",
            ondelete="RESTRICT",
            deferrable=False,
        ),
        ForeignKeyConstraint(
            ["first_intake_event_id"],
            ["events.id"],
            name="fk_team_canonical_signals_event",
            onupdate="RESTRICT",
            ondelete="RESTRICT",
            deferrable=False,
        ),
        CheckConstraint(
            "content_hash ~ '^sha256:[0-9a-f]{64}$'",
            name="ck_team_canonical_signals_content_hash",
        ),
        UniqueConstraint(
            "team_id", "content_hash",
            name="uq_team_canonical_signals_team_hash",
        ),
        Index("ix_team_canonical_signals_signal_id", "canonical_signal_id"),
        Index("ix_team_canonical_signals_event_id", "first_intake_event_id"),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    team_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    content_hash: Mapped[str] = mapped_column(String, nullable=False)
    canonical_signal_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True), nullable=False
    )
    first_intake_event_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True), nullable=False
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=FetchedValue(), nullable=False
    )


class TaskGenerationCharge(Base):
    """One durable provider-cost reservation/reconciliation per Task attempt."""

    __tablename__ = "task_generation_charges"
    __table_args__ = (
        ForeignKeyConstraint(
            ["task_id"],
            ["tasks.id"],
            name="fk_task_generation_charges_task",
        ),
        UniqueConstraint(
            "task_id",
            "attempt_count",
            "operation",
            name="uq_task_generation_charges_attempt_operation",
        ),
        CheckConstraint(
            "attempt_count > 0 AND max_input_tokens >= 0 "
            "AND max_output_tokens > 0",
            name="ck_task_generation_charges_token_bounds",
        ),
        CheckConstraint(
            "reserved_cost_usd > 0 AND "
            "(accounted_cost_usd IS NULL OR accounted_cost_usd >= 0)",
            name="ck_task_generation_charges_costs",
        ),
        CheckConstraint(
            "length(provider) > 0 AND length(model) > 0 "
            "AND length(pricing_revision) > 0 AND length(operation) > 0",
            name="ck_task_generation_charges_identity",
        ),
        CheckConstraint(
            "(status = 'reserved' AND accounted_cost_usd IS NULL "
            "AND input_tokens IS NULL AND output_tokens IS NULL "
            "AND settled_at IS NULL AND failure_reason IS NULL) OR "
            "(status = 'unknown' AND accounted_cost_usd IS NULL "
            "AND input_tokens IS NULL AND output_tokens IS NULL "
            "AND settled_at IS NOT NULL AND failure_reason IS NOT NULL) OR "
            "(status IN ('reconciled', 'overrun') "
            "AND accounted_cost_usd IS NOT NULL "
            "AND input_tokens IS NOT NULL AND output_tokens IS NOT NULL "
            "AND settled_at IS NOT NULL)",
            name="ck_task_generation_charges_state",
        ),
        CheckConstraint(
            "input_tokens IS NULL OR input_tokens >= 0",
            name="ck_task_generation_charges_input_tokens",
        ),
        CheckConstraint(
            "output_tokens IS NULL OR output_tokens >= 0",
            name="ck_task_generation_charges_output_tokens",
        ),
        CheckConstraint(
            "status IN ('reserved', 'reconciled', 'unknown', 'overrun')",
            name="ck_task_generation_charges_status",
        ),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True)
    task_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    attempt_count: Mapped[int] = mapped_column(nullable=False)
    operation: Mapped[str] = mapped_column(String, nullable=False)
    provider: Mapped[str] = mapped_column(String, nullable=False)
    model: Mapped[str] = mapped_column(String, nullable=False)
    pricing_revision: Mapped[str] = mapped_column(String, nullable=False)
    max_input_tokens: Mapped[int] = mapped_column(nullable=False)
    max_output_tokens: Mapped[int] = mapped_column(nullable=False)
    input_usd_per_million_tokens: Mapped[Decimal] = mapped_column(
        Numeric(12, 9), nullable=False
    )
    output_usd_per_million_tokens: Mapped[Decimal] = mapped_column(
        Numeric(12, 9), nullable=False
    )
    reserved_cost_usd: Mapped[Decimal] = mapped_column(
        Numeric(20, 12), nullable=False
    )
    accounted_cost_usd: Mapped[Decimal | None] = mapped_column(
        Numeric(20, 12), nullable=True
    )
    input_tokens: Mapped[int | None] = mapped_column(nullable=True)
    output_tokens: Mapped[int | None] = mapped_column(nullable=True)
    request_id: Mapped[str | None] = mapped_column(String(255), nullable=True)
    status: Mapped[str] = mapped_column(String, nullable=False)
    failure_reason: Mapped[str | None] = mapped_column(String, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    settled_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )


class Outcome(Base):
    __tablename__ = "outcomes"
    __table_args__ = (
        UniqueConstraint("id", "team_id", name="uq_outcomes_id_team"),
        ForeignKeyConstraint(
            ["recorded_by_task_id", "team_id"],
            ["tasks.id", "tasks.team_id"],
            name="fk_outcomes_task_team",
        ),
        UniqueConstraint(
            "recorded_by_task_id", "outcome_type", name="uq_outcomes_task_type"
        ),
        CheckConstraint(
            "(outcome_type = 'prediction_registered' "
            "AND observation_snapshot_ref IS NULL "
            "AND observation_hash IS NULL "
            "AND observed_at IS NULL) OR "
            "(outcome_type <> 'prediction_registered' "
            "AND observation_snapshot_ref IS NOT NULL "
            "AND observation_hash IS NOT NULL "
            "AND observed_at IS NOT NULL)",
            name="ck_outcomes_observation_state",
        ),
        CheckConstraint(
            "outcome_type <> 'prediction_registered' OR expected IS NOT NULL",
            name="ck_outcomes_expected_present",
        ),
        CheckConstraint(
            "observation_snapshot_ref IS NULL OR "
            "observation_snapshot_ref ~ '^snap://sha256/[0-9a-f]{64}$'",
            name="ck_outcomes_observation_ref",
        ),
        CheckConstraint(
            "observation_hash IS NULL OR "
            "observation_hash ~ '^sha256:[0-9a-f]{64}$'",
            name="ck_outcomes_observation_hash",
        ),
        CheckConstraint(
            "observation_snapshot_ref IS NULL OR observation_hash IS NULL OR "
            "split_part(observation_snapshot_ref, '/', 4) = "
            "split_part(observation_hash, ':', 2)",
            name="ck_outcomes_observation_pair",
        ),
        CheckConstraint(
            "outcome_type <> 'task_execution' OR "
            "(subject_kind = 'task' AND subject_id = recorded_by_task_id)",
            name="ck_outcomes_task_execution_subject",
        ),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True)
    team_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("teams.id"), nullable=False
    )
    subject_kind: Mapped[str] = mapped_column(String, nullable=False)
    subject_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    outcome_type: Mapped[str] = mapped_column(String, nullable=False)
    expected: Mapped[dict[str, Any] | None] = mapped_column(
        JSONB(none_as_null=True), nullable=True
    )
    observation_snapshot_ref: Mapped[str | None] = mapped_column(
        String, nullable=True
    )
    observation_hash: Mapped[str | None] = mapped_column(String, nullable=True)
    observed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    recorded_by_task_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True), nullable=False
    )



class KnowledgeChunk(Base):
    """Derived chunk and embedding projection for a canonical Signal Snapshot."""

    __tablename__ = "knowledge_chunks"
    __table_args__ = (
        UniqueConstraint(
            "signal_id",
            "chunk_index",
            "embedding_space_key",
            name="uq_knowledge_chunks_signal_index_space",
        ),
        CheckConstraint("chunk_index >= 0", name="ck_knowledge_chunks_chunk_index"),
        CheckConstraint(
            "chunk_hash ~ '^sha256:[0-9a-f]{64}$'",
            name="ck_knowledge_chunks_chunk_hash",
        ),
        CheckConstraint(
            "source_content_hash ~ '^sha256:[0-9a-f]{64}$'",
            name="ck_knowledge_chunks_source_hash",
        ),
        CheckConstraint(
            "source_snapshot_ref ~ '^snap://sha256/[0-9a-f]{64}$'",
            name="ck_knowledge_chunks_source_snapshot_ref",
        ),
        CheckConstraint(
            "embedding_dimensions > 0 AND "
            "vector_dims(embedding) = embedding_dimensions",
            name="ck_knowledge_chunks_embedding_dimensions",
        ),
        CheckConstraint(
            "embedding_space_key ~ '^sha256:[0-9a-f]{64}$'",
            name="ck_knowledge_chunks_embedding_space_key",
        ),
        CheckConstraint(
            "length(chunking_version) > 0 AND "
            "length(embedding_configuration) > 0",
            name="ck_knowledge_chunks_configuration_nonempty",
        ),
        Index(
            "ix_knowledge_chunks_space_signal",
            "embedding_space_key",
            "signal_id",
        ),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True)
    signal_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("signals.id", ondelete="CASCADE"),
        nullable=False,
    )
    chunk_index: Mapped[int] = mapped_column(nullable=False)
    chunk_text: Mapped[str] = mapped_column(Text, nullable=False)
    chunk_hash: Mapped[str] = mapped_column(String, nullable=False)
    source_snapshot_ref: Mapped[str] = mapped_column(String, nullable=False)
    source_content_hash: Mapped[str] = mapped_column(String, nullable=False)
    chunking_version: Mapped[str] = mapped_column(String, nullable=False)
    embedding: Mapped[list[float]] = mapped_column(Vector(), nullable=False)
    embedding_provider: Mapped[str] = mapped_column(String, nullable=False)
    embedding_model: Mapped[str] = mapped_column(String, nullable=False)
    embedding_revision: Mapped[str] = mapped_column(String, nullable=False)
    embedding_configuration: Mapped[str] = mapped_column(String, nullable=False)
    embedding_dimensions: Mapped[int] = mapped_column(nullable=False)
    embedding_space_key: Mapped[str] = mapped_column(String, nullable=False)
    indexed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

class TeamExperienceChunk(Base):
    """Rebuildable projection for one accepted canonical KnowledgeItem version."""

    __tablename__ = "team_experience_chunks"
    __table_args__ = (
        ForeignKeyConstraint(
            ["knowledge_item_id", "team_id"],
            ["knowledge_items.id", "knowledge_items.team_id"],
            name="fk_team_experience_chunks_item_team",
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["origin_learning_change_id", "team_id"],
            ["learning_changes.id", "learning_changes.team_id"],
            name="fk_team_experience_chunks_learning_change_team",
        ),
        ForeignKeyConstraint(
            ["current_learning_change_id", "team_id"],
            ["learning_changes.id", "learning_changes.team_id"],
            name="fk_team_experience_chunks_current_learning_change_team",
        ),
        UniqueConstraint(
            "knowledge_item_id",
            "item_version",
            "chunk_index",
            "embedding_space_key",
            name="uq_team_experience_chunks_item_index_space",
        ),
        CheckConstraint(
            "item_version > 0 AND chunk_index >= 0",
            name="ck_team_experience_chunks_item_chunk",
        ),
        CheckConstraint(
            "content_hash_scheme IN ('legacy-opaque', "
            "'watch.r7b.knowledge-content.v2') "
            "AND ((content_hash_scheme = 'legacy-opaque' "
            "AND current_learning_change_id IS NULL) OR "
            "(content_hash_scheme = 'watch.r7b.knowledge-content.v2' "
            "AND current_learning_change_id IS NOT NULL))",
            name="ck_team_experience_chunks_history_pins",
        ),
        CheckConstraint(
            "item_content_hash ~ '^sha256:[0-9a-f]{64}$' AND "
            "chunk_hash ~ '^sha256:[0-9a-f]{64}$'",
            name="ck_team_experience_chunks_hashes",
        ),
        CheckConstraint(
            "embedding_dimensions > 0 AND "
            "vector_dims(embedding) = embedding_dimensions",
            name="ck_team_experience_chunks_embedding_dimensions",
        ),
        CheckConstraint(
            "embedding_space_key ~ '^sha256:[0-9a-f]{64}$'",
            name="ck_team_experience_chunks_embedding_space_key",
        ),
        CheckConstraint(
            "length(chunking_version) > 0 AND "
            "length(embedding_configuration) > 0",
            name="ck_team_experience_chunks_configuration",
        ),
        Index(
            "ix_team_experience_chunks_team_space_item",
            "team_id",
            "embedding_space_key",
            "knowledge_item_id",
        ),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True)
    knowledge_item_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    team_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    item_version: Mapped[int] = mapped_column(nullable=False)
    item_content_hash: Mapped[str] = mapped_column(String, nullable=False)
    origin_learning_change_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True), nullable=False
    )
    current_learning_change_id: Mapped[UUID | None] = mapped_column(
        Uuid(as_uuid=True), nullable=True
    )
    content_hash_scheme: Mapped[str] = mapped_column(String(64), nullable=False)
    chunk_index: Mapped[int] = mapped_column(nullable=False)
    chunk_text: Mapped[str] = mapped_column(Text, nullable=False)
    chunk_hash: Mapped[str] = mapped_column(String, nullable=False)
    chunking_version: Mapped[str] = mapped_column(String, nullable=False)
    embedding: Mapped[list[float]] = mapped_column(Vector(), nullable=False)
    embedding_provider: Mapped[str] = mapped_column(String, nullable=False)
    embedding_model: Mapped[str] = mapped_column(String, nullable=False)
    embedding_revision: Mapped[str] = mapped_column(String, nullable=False)
    embedding_configuration: Mapped[str] = mapped_column(String, nullable=False)
    embedding_dimensions: Mapped[int] = mapped_column(nullable=False)
    embedding_space_key: Mapped[str] = mapped_column(String, nullable=False)
    indexed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class TeamExperienceIndexState(Base):
    """Operational publication state for one canonical Team Experience item."""

    __tablename__ = "team_experience_index_state"
    __table_args__ = (
        ForeignKeyConstraint(
            ["knowledge_item_id", "team_id"],
            ["knowledge_items.id", "knowledge_items.team_id"],
            name="fk_team_experience_index_state_item_team",
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["origin_learning_change_id", "team_id"],
            ["learning_changes.id", "learning_changes.team_id"],
            name="fk_team_experience_index_state_learning_change_team",
        ),
        ForeignKeyConstraint(
            ["current_learning_change_id", "team_id"],
            ["learning_changes.id", "learning_changes.team_id"],
            name="fk_team_experience_index_state_current_learning_change_team",
        ),
        UniqueConstraint(
            "knowledge_item_id",
            "team_id",
            name="uq_team_experience_index_state_item_team",
        ),
        CheckConstraint(
            "status IN ('stale', 'published', 'ineligible')",
            name="ck_team_experience_index_state_status",
        ),
        CheckConstraint(
            "content_hash_scheme IN ('legacy-opaque', "
            "'watch.r7b.knowledge-content.v2') "
            "AND ((content_hash_scheme = 'legacy-opaque' "
            "AND current_learning_change_id IS NULL) OR "
            "(content_hash_scheme = 'watch.r7b.knowledge-content.v2' "
            "AND current_learning_change_id IS NOT NULL))",
            name="ck_team_experience_index_state_history_pins",
        ),
        CheckConstraint(
            "item_version > 0 AND attempt_count >= 0 AND chunk_count >= 0",
            name="ck_team_experience_index_state_counts",
        ),
        CheckConstraint(
            "item_content_hash ~ '^sha256:[0-9a-f]{64}$'",
            name="ck_team_experience_index_state_item_hash",
        ),
        CheckConstraint(
            "embedding_space_key IS NULL OR "
            "embedding_space_key ~ '^sha256:[0-9a-f]{64}$'",
            name="ck_team_experience_index_state_space_key",
        ),
        Index(
            "ix_team_experience_index_state_team_status",
            "team_id",
            "status",
            "knowledge_item_id",
        ),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True)
    knowledge_item_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    team_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    item_version: Mapped[int] = mapped_column(nullable=False)
    item_content_hash: Mapped[str] = mapped_column(String, nullable=False)
    origin_learning_change_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True), nullable=False
    )
    current_learning_change_id: Mapped[UUID | None] = mapped_column(
        Uuid(as_uuid=True), nullable=True
    )
    content_hash_scheme: Mapped[str] = mapped_column(String(64), nullable=False)
    status: Mapped[str] = mapped_column(String, nullable=False)
    embedding_space_key: Mapped[str | None] = mapped_column(String, nullable=True)
    chunk_count: Mapped[int] = mapped_column(
        nullable=False, default=0, server_default="0"
    )
    attempt_count: Mapped[int] = mapped_column(
        nullable=False, default=0, server_default="0"
    )
    last_error_kind: Mapped[str | None] = mapped_column(String, nullable=True)
    last_attempt_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    indexed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class LearningChange(Base):
    """Evidence-backed proposal or durable learning disposition."""
    __tablename__ = "learning_changes"
    __table_args__ = (
        ForeignKeyConstraint(["proposed_by_task_id", "team_id"], ["tasks.id",
            "tasks.team_id"], name="fk_learning_changes_proposed_task_team"),
        ForeignKeyConstraint(["committed_by_task_id", "team_id"], ["tasks.id",
            "tasks.team_id"], name="fk_learning_changes_committed_task_team"),
        UniqueConstraint("id", "team_id", name="uq_learning_changes_id_team"),
        UniqueConstraint(
            "id", "operation", "team_id",
            name="uq_learning_changes_id_operation_team",
        ),
        UniqueConstraint(
            "id", "target_id", "team_id",
            name="uq_learning_changes_id_target_team",
        ),
        UniqueConstraint("proposed_by_task_id", "idempotency_key",
            name="uq_learning_changes_task_idempotency"),
        CheckConstraint("target_kind = 'knowledge_item'",
            name="ck_learning_changes_target_kind"),
        CheckConstraint(
            "operation IN ('create', 'revise', 'revalidate', 'supersede', 'retire')",
            name="ck_learning_changes_operation",
        ),
        CheckConstraint("(operation = 'create' AND target_id IS NULL) "
            "OR (operation IN ('revise', 'revalidate', 'supersede', 'retire') AND "
            "target_id IS NOT NULL)", name="ck_learning_changes_target_state"),
        CheckConstraint("status IN ('proposed', 'accepted', 'rejected')",
            name="ck_learning_changes_status"),
        CheckConstraint("evidence_basis_hash ~ '^sha256:[0-9a-f]{64}$'",
            name="ck_learning_changes_evidence_basis_hash"),
        CheckConstraint("length(idempotency_key) > 0 AND "
            "jsonb_typeof(proposed_state) = 'object' AND "
            "jsonb_typeof(evidence_basis) = 'array'",
            name="ck_learning_changes_payload_shape"),
        CheckConstraint(
            "(status = 'proposed' AND "
                "committed_by_task_id IS NULL AND operator_id "
                "IS NULL AND committed_at IS NULL AND "
                "committed_state IS NULL) OR "
            "(status = 'accepted' AND "
                "committed_by_task_id IS NOT NULL AND "
                "operator_id IS NOT NULL AND "
                "length(operator_id) > 0 AND committed_at IS "
                "NOT NULL AND committed_state IS NOT NULL) OR "
                ""
            "(status = 'rejected' AND "
                "committed_by_task_id IS NOT NULL AND "
                "operator_id IS NOT NULL AND "
                "length(operator_id) > 0 AND committed_at IS "
                "NOT NULL AND committed_state IS NULL AND "
                "decision_reason IS NOT NULL AND "
                "length(decision_reason) > 0)",
            name="ck_learning_changes_disposition",
        ),
    )
    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True)
    team_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True),
        ForeignKey("teams.id"), nullable=False)
    target_kind: Mapped[str] = mapped_column(String, nullable=False)
    target_id: Mapped[UUID | None] = mapped_column(Uuid(as_uuid=True), nullable=True)
    operation: Mapped[str] = mapped_column(String, nullable=False)
    proposed_state: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    previous_state: Mapped[dict[str, Any] | None] = mapped_column(
        JSONB(none_as_null=True), nullable=True
    )
    committed_state: Mapped[dict[str, Any] | None] = mapped_column(
        JSONB(none_as_null=True), nullable=True
    )
    evidence_basis: Mapped[list[dict[str, Any]]] = mapped_column(JSONB, nullable=False)
    evidence_basis_hash: Mapped[str] = mapped_column(String, nullable=False)
    status: Mapped[str] = mapped_column(String, nullable=False, default="proposed",
        server_default="proposed")
    idempotency_key: Mapped[str] = mapped_column(String(128), nullable=False)
    proposed_by_task_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True),
        nullable=False)
    committed_by_task_id: Mapped[UUID | None] = mapped_column(Uuid(as_uuid=True),
        nullable=True)
    operator_id: Mapped[str | None] = mapped_column(String(255), nullable=True)
    decision_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True),
        nullable=False, server_default=func.now())
    committed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True),
        nullable=True)


class KnowledgeItem(Base):
    """Canonical versioned Team Experience; embeddings belong in projections."""
    __tablename__ = "knowledge_items"
    __table_args__ = (
        ForeignKeyConstraint(["origin_learning_change_id", "team_id"],
            ["learning_changes.id", "learning_changes.team_id"],
            name="fk_knowledge_items_origin_learning_change_team"),
        ForeignKeyConstraint(["current_learning_change_id", "team_id"],
            ["learning_changes.id", "learning_changes.team_id"],
            name="fk_knowledge_items_current_learning_change_team"),
        ForeignKeyConstraint(["supersedes_item_id", "team_id"],
            ["knowledge_items.id", "knowledge_items.team_id"],
            name="fk_knowledge_items_supersedes_team"),
        ForeignKeyConstraint(["superseded_by_id", "team_id"],
            ["knowledge_items.id", "knowledge_items.team_id"],
            name="fk_knowledge_items_superseded_by_team"),
        CheckConstraint("kind IN ('practice', 'pattern', 'method', 'playbook')",
            name="ck_knowledge_items_kind"),
        CheckConstraint("status IN ('active', 'needs_review', 'retired')",
            name="ck_knowledge_items_status"),
        CheckConstraint("version >= 1 AND confidence >= 0 AND confidence <= 1",
            name="ck_knowledge_items_version_confidence"),
        CheckConstraint("(supersedes_item_id IS NULL OR supersedes_item_id <> id) "
            "AND (superseded_by_id IS NULL OR superseded_by_id <> id)",
            name="ck_knowledge_items_no_self_supersession"),
        CheckConstraint("length(title) > 0 AND length(statement) > 0 "
            "AND length(body) > 0", name="ck_knowledge_items_content"),
        CheckConstraint(
            "jsonb_typeof(applicability) = 'object' AND "
                "jsonb_typeof(preconditions) = 'array' AND "
            "jsonb_typeof(assumptions) = 'array' AND "
                "jsonb_typeof(limitations) = 'array' AND "
            "jsonb_typeof(non_applicability) = 'array' "
                "AND jsonb_typeof(failure_modes) = 'array' "
                "AND "
            "jsonb_typeof(known_counterexamples) = "
                "'array' AND "
                "jsonb_typeof(missing_information) = 'array' "
                "AND "
            "jsonb_typeof(uncertainty) = 'array'",
            name="ck_knowledge_items_payload_shape",
        ),
        UniqueConstraint("id", "team_id", name="uq_knowledge_items_id_team"),
        UniqueConstraint("current_learning_change_id",
            name="uq_knowledge_items_current_learning_change"),
        UniqueConstraint("superseded_by_id", name="uq_knowledge_items_superseded_by"),
        Index("uq_knowledge_items_pending_candidate", "supersedes_item_id",
            unique=True, postgresql_where=sa.text(
                "supersedes_item_id IS NOT NULL AND status <> 'retired'"
            )),
        Index("ix_knowledge_items_team_status", "team_id", "status"),
    )
    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True)
    team_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True),
        ForeignKey("teams.id"), nullable=False)
    kind: Mapped[str] = mapped_column(String, nullable=False)
    title: Mapped[str] = mapped_column(String(500), nullable=False)
    statement: Mapped[str] = mapped_column(Text, nullable=False)
    body: Mapped[str] = mapped_column(Text, nullable=False)
    applicability: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    preconditions: Mapped[list[Any]] = mapped_column(JSONB, nullable=False)
    assumptions: Mapped[list[Any]] = mapped_column(JSONB, nullable=False)
    limitations: Mapped[list[Any]] = mapped_column(JSONB, nullable=False)
    non_applicability: Mapped[list[Any]] = mapped_column(JSONB, nullable=False)
    failure_modes: Mapped[list[Any]] = mapped_column(JSONB, nullable=False)
    known_counterexamples: Mapped[list[Any]] = mapped_column(JSONB, nullable=False)
    missing_information: Mapped[list[Any]] = mapped_column(JSONB, nullable=False)
    uncertainty: Mapped[list[Any]] = mapped_column(JSONB, nullable=False)
    confidence: Mapped[Decimal] = mapped_column(Numeric(4, 3), nullable=False)
    status: Mapped[str] = mapped_column(String, nullable=False, default="active",
        server_default="active")
    version: Mapped[int] = mapped_column(nullable=False, default=1, server_default="1")
    last_validated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)  # noqa: E501
    review_after: Mapped[datetime | None] = mapped_column(DateTime(timezone=True),
        nullable=True)
    origin_learning_change_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True),
        nullable=False)
    current_learning_change_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True), nullable=False
    )
    supersedes_item_id: Mapped[UUID | None] = mapped_column(
        Uuid(as_uuid=True), nullable=True
    )
    superseded_by_id: Mapped[UUID | None] = mapped_column(
        Uuid(as_uuid=True), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True),
        nullable=False, server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True),
        nullable=False, server_default=func.now())


class TaskKnowledgeReference(Base):
    """Immutable application-validated claim-to-Context reference."""
    __tablename__ = "task_knowledge_references"
    __table_args__ = (
        PrimaryKeyConstraint("id", name="pk_task_knowledge_references"),
        ForeignKeyConstraint(
            ["task_id", "team_id"], ["tasks.id", "tasks.team_id"],
            name="fk_tkr_task_team", onupdate="RESTRICT", ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["context_event_id", "task_id"], ["events.id", "events.task_id"],
            name="fk_tkr_context_event_task",
            onupdate="RESTRICT", ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["knowledge_item_id", "team_id"],
            ["knowledge_items.id", "knowledge_items.team_id"],
            name="fk_tkr_knowledge_item_team",
            onupdate="RESTRICT", ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["origin_learning_change_id", "team_id"],
            ["learning_changes.id", "learning_changes.team_id"],
            name="fk_tkr_origin_change_team",
            onupdate="RESTRICT", ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["current_learning_change_id", "team_id"],
            ["learning_changes.id", "learning_changes.team_id"],
            name="fk_tkr_current_change_team",
            onupdate="RESTRICT", ondelete="RESTRICT",
        ),
        UniqueConstraint(
            "id", "team_id", name="uq_task_knowledge_references_id_team"
        ),
        UniqueConstraint(
            "task_id", "claim_id", "knowledge_item_id",
            name="uq_tkr_task_claim_item",
        ),
        CheckConstraint(
            "context_snapshot_ref ~ '^snap://sha256/[0-9a-f]{64}$'",
            name="ck_tkr_context_snapshot_ref",
        ),
        CheckConstraint(
            "context_content_hash ~ '^sha256:[0-9a-f]{64}$'",
            name="ck_tkr_context_content_hash",
        ),
        CheckConstraint(
            "split_part(context_snapshot_ref, '/', 4) = "
            "split_part(context_content_hash, ':', 2)",
            name="ck_tkr_context_hash_pair",
        ),
        CheckConstraint("length(btrim(claim_id)) > 0", name="ck_tkr_claim_id"),
        CheckConstraint(
            "claim_text_hash ~ '^sha256:[0-9a-f]{64}$'",
            name="ck_tkr_claim_text_hash",
        ),
        CheckConstraint(
            "knowledge_item_version >= 1", name="ck_tkr_item_version"
        ),
        CheckConstraint(
            "knowledge_item_content_hash ~ '^sha256:[0-9a-f]{64}$'",
            name="ck_tkr_item_content_hash",
        ),
        CheckConstraint(
            "length(btrim(content_hash_scheme)) > 0",
            name="ck_tkr_content_hash_scheme",
        ),
        CheckConstraint(
            "chunk_hash ~ '^sha256:[0-9a-f]{64}$'",
            name="ck_tkr_chunk_hash",
        ),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True)
    team_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey(
            "teams.id", name="fk_tkr_team",
            onupdate="RESTRICT", ondelete="RESTRICT",
        ),
        nullable=False,
    )
    task_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    context_event_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True), nullable=False
    )
    context_snapshot_ref: Mapped[str] = mapped_column(String, nullable=False)
    context_content_hash: Mapped[str] = mapped_column(String, nullable=False)
    claim_id: Mapped[str] = mapped_column(String(128), nullable=False)
    claim_text_hash: Mapped[str] = mapped_column(String, nullable=False)
    knowledge_item_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True), nullable=False
    )
    knowledge_item_version: Mapped[int] = mapped_column(sa.Integer, nullable=False)
    knowledge_item_content_hash: Mapped[str] = mapped_column(
        String, nullable=False
    )
    content_hash_scheme: Mapped[str] = mapped_column(String, nullable=False)
    origin_learning_change_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True), nullable=False
    )
    current_learning_change_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True), nullable=False
    )
    chunk_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    chunk_hash: Mapped[str] = mapped_column(String, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class KnowledgeUseAssessment(Base):
    """Immutable typed assessment bound to one claim reference and Outcome."""
    __tablename__ = "knowledge_use_assessments"
    __table_args__ = (
        PrimaryKeyConstraint("id", name="pk_knowledge_use_assessments"),
        ForeignKeyConstraint(
            ["task_id", "team_id"], ["tasks.id", "tasks.team_id"],
            name="fk_kua_task_team", onupdate="RESTRICT", ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["outcome_id", "team_id"],
            ["outcomes.id", "outcomes.team_id"],
            name="fk_kua_outcome_team",
            onupdate="RESTRICT", ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["task_knowledge_reference_id", "team_id"],
            ["task_knowledge_references.id", "task_knowledge_references.team_id"],
            name="fk_kua_reference_team",
            onupdate="RESTRICT", ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["context_event_id", "task_id"], ["events.id", "events.task_id"],
            name="fk_kua_context_event_task",
            onupdate="RESTRICT", ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["knowledge_item_id", "team_id"],
            ["knowledge_items.id", "knowledge_items.team_id"],
            name="fk_kua_knowledge_item_team",
            onupdate="RESTRICT", ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["origin_learning_change_id", "team_id"],
            ["learning_changes.id", "learning_changes.team_id"],
            name="fk_kua_origin_change_team",
            onupdate="RESTRICT", ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["current_learning_change_id", "team_id"],
            ["learning_changes.id", "learning_changes.team_id"],
            name="fk_kua_current_change_team",
            onupdate="RESTRICT", ondelete="RESTRICT",
        ),
        UniqueConstraint(
            "id", "team_id", name="uq_knowledge_use_assessments_id_team"
        ),
        UniqueConstraint(
            "task_knowledge_reference_id", "outcome_id", "idempotency_key",
            name="uq_kua_ref_outcome_idempotency",
        ),
        CheckConstraint(
            "context_snapshot_ref ~ '^snap://sha256/[0-9a-f]{64}$'",
            name="ck_kua_context_snapshot_ref",
        ),
        CheckConstraint(
            "context_content_hash ~ '^sha256:[0-9a-f]{64}$'",
            name="ck_kua_context_content_hash",
        ),
        CheckConstraint(
            "split_part(context_snapshot_ref, '/', 4) = "
            "split_part(context_content_hash, ':', 2)",
            name="ck_kua_context_hash_pair",
        ),
        CheckConstraint(
            "knowledge_item_version >= 1", name="ck_kua_item_version"
        ),
        CheckConstraint(
            "knowledge_item_content_hash ~ '^sha256:[0-9a-f]{64}$'",
            name="ck_kua_item_content_hash",
        ),
        CheckConstraint(
            "length(btrim(content_hash_scheme)) > 0",
            name="ck_kua_content_hash_scheme",
        ),
        CheckConstraint(
            "length(btrim(assessor_id)) > 0", name="ck_kua_assessor_id"
        ),
        CheckConstraint(
            "length(btrim(idempotency_key)) > 0",
            name="ck_kua_idempotency_key",
        ),
        CheckConstraint(
            "use_classification IN ("
            "'qualifying_applied', 'qualifying_not_applied', "
            "'non_qualifying', 'indeterminate')",
            name="ck_kua_use_classification",
        ),
        CheckConstraint(
            "length(btrim(rationale)) > 0", name="ck_kua_rationale"
        ),
        CheckConstraint(
            "jsonb_typeof(evidence_notes) = 'object'",
            name="ck_kua_evidence_notes",
        ),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True)
    team_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey(
            "teams.id", name="fk_kua_team",
            onupdate="RESTRICT", ondelete="RESTRICT",
        ),
        nullable=False,
    )
    task_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    outcome_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    task_knowledge_reference_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True), nullable=False
    )
    context_event_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True), nullable=False
    )
    context_snapshot_ref: Mapped[str] = mapped_column(String, nullable=False)
    context_content_hash: Mapped[str] = mapped_column(String, nullable=False)
    knowledge_item_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True), nullable=False
    )
    knowledge_item_version: Mapped[int] = mapped_column(sa.Integer, nullable=False)
    knowledge_item_content_hash: Mapped[str] = mapped_column(
        String, nullable=False
    )
    content_hash_scheme: Mapped[str] = mapped_column(String, nullable=False)
    origin_learning_change_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True), nullable=False
    )
    current_learning_change_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True), nullable=False
    )
    assessor_id: Mapped[str] = mapped_column(String(128), nullable=False)
    idempotency_key: Mapped[str] = mapped_column(String(128), nullable=False)
    use_classification: Mapped[str] = mapped_column(String(32), nullable=False)
    rationale: Mapped[str] = mapped_column(Text, nullable=False)
    evidence_notes: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class Thread(Base):
    """Team-owned canonical discussion thread for world-memory reasoning."""

    __tablename__ = "threads"
    __table_args__ = (
        UniqueConstraint("id", "team_id", name="uq_threads_id_team"),
        CheckConstraint(
            "status IN ('active', 'dormant', 'resolved')",
            name="ck_threads_status",
        ),
        CheckConstraint(
            "length(btrim(domain)) > 0 AND length(btrim(title)) > 0",
            name="ck_threads_text",
        ),
        Index(
            "ix_threads_team_status_updated",
            "team_id",
            "status",
            "last_updated_at",
        ),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True)
    team_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("teams.id"), nullable=False
    )
    domain: Mapped[str] = mapped_column(String, nullable=False)
    title: Mapped[str] = mapped_column(String(500), nullable=False)
    status: Mapped[str] = mapped_column(
        String(16), nullable=False, default="active", server_default="active"
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    last_updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class Hypothesis(Base):
    """A Team-owned proposition attached to one canonical Thread."""

    __tablename__ = "hypotheses"
    __table_args__ = (
        ForeignKeyConstraint(
            ["thread_id", "team_id"],
            ["threads.id", "threads.team_id"],
            name="fk_hypotheses_thread_team",
        ),
        UniqueConstraint("id", "team_id", name="uq_hypotheses_id_team"),
        CheckConstraint(
            "status IN ('active', 'superseded', 'rejected')",
            name="ck_hypotheses_status",
        ),
        CheckConstraint(
            "confidence IN ('low', 'moderate', 'high')",
            name="ck_hypotheses_confidence",
        ),
        CheckConstraint(
            "length(btrim(statement)) > 0",
            name="ck_hypotheses_statement",
        ),
        Index(
            "ix_hypotheses_team_thread_status",
            "team_id",
            "thread_id",
            "status",
        ),
        Index(
            "ix_hypotheses_team_status_touched",
            "team_id",
            "status",
            "last_touched_at",
        ),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True)
    team_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("teams.id"), nullable=False
    )
    thread_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    statement: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[str] = mapped_column(
        String(16), nullable=False, default="active", server_default="active"
    )
    confidence: Mapped[str] = mapped_column(
        String(16), nullable=False, default="low", server_default="low"
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    last_touched_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class ConfidenceChange(Base):
    """Append-only, Task-attributed change to one Hypothesis confidence band."""

    __tablename__ = "confidence_changes"
    __table_args__ = (
        ForeignKeyConstraint(
            ["hypothesis_id", "team_id"],
            ["hypotheses.id", "hypotheses.team_id"],
            name="fk_confidence_changes_hypothesis_team",
        ),
        ForeignKeyConstraint(
            ["evidence_link_id", "hypothesis_id", "team_id"],
            [
                "evidence_links.id",
                "evidence_links.hypothesis_id",
                "evidence_links.team_id",
            ],
            name="fk_confidence_changes_evidence_hypothesis_team",
        ),
        ForeignKeyConstraint(
            ["created_by_task_id", "team_id"],
            ["tasks.id", "tasks.team_id"],
            name="fk_confidence_changes_task_team",
        ),
        UniqueConstraint(
            "created_by_task_id",
            "idempotency_key",
            name="uq_confidence_changes_task_idempotency",
        ),
        CheckConstraint(
            "from_confidence IN ('low', 'moderate', 'high') AND "
            "to_confidence IN ('low', 'moderate', 'high') AND "
            "from_confidence <> to_confidence",
            name="ck_confidence_changes_bands",
        ),
        CheckConstraint(
            "cause_kind IN ('evidence', 'decay')",
            name="ck_confidence_changes_cause_kind",
        ),
        CheckConstraint(
            "length(btrim(idempotency_key)) > 0",
            name="ck_confidence_changes_idempotency_key",
        ),
        CheckConstraint(
            "(cause_kind = 'evidence' AND evidence_link_id IS NOT NULL) OR "
            "(cause_kind = 'decay' AND evidence_link_id IS NULL)",
            name="ck_confidence_changes_cause",
        ),
        UniqueConstraint(
            "id",
            "hypothesis_id",
            "team_id",
            name="uq_confidence_changes_id_hypothesis_team",
        ),
        ForeignKeyConstraint(
            ["epoch_id", "team_id"],
            ["decay_epochs.id", "decay_epochs.team_id"],
            name="fk_confidence_changes_epoch_team",
        ),
        CheckConstraint(
            "(team_revision = 0 AND epoch_id IS NULL AND accepted_at IS NULL "
            "AND transition_ordinal IS NULL) OR "
            "(team_revision > 0 AND epoch_id IS NOT NULL AND accepted_at IS NOT NULL "
            "AND transition_ordinal IS NOT NULL AND transition_ordinal > 0)",
            name="ck_confidence_changes_revision_metadata",
        ),
        CheckConstraint(
            "(cause_kind = 'evidence' AND policy_version IS NULL "
            "AND algorithm_version IS NULL AND anchor_kind IS NULL "
            "AND anchor_id IS NULL AND window_ordinal IS NULL) OR "
            "(cause_kind = 'decay' AND team_revision > 0 AND epoch_id IS NOT NULL "
            "AND accepted_at IS NOT NULL AND transition_ordinal IS NOT NULL "
            "AND transition_ordinal > 0 AND policy_version IS NOT NULL "
            "AND policy_version > 0 AND algorithm_version IS NOT NULL "
            "AND length(btrim(algorithm_version)) > 0 "
            "AND anchor_kind IN ('evidence_link', 'hypothesis_created_event', "
            "'epoch_baseline') AND anchor_id IS NOT NULL "
            "AND window_ordinal IS NOT NULL AND window_ordinal > 0)",
            name="ck_confidence_changes_decay_fields",
        ),
        Index(
            "uq_confidence_changes_hyp_rev_ordinal",
            "hypothesis_id",
            "team_revision",
            "transition_ordinal",
            unique=True,
            postgresql_where=sa.text("transition_ordinal IS NOT NULL"),
        ),
        Index(
            "uq_confidence_changes_hyp_ordinal",
            "hypothesis_id",
            "transition_ordinal",
            unique=True,
            postgresql_where=sa.text("transition_ordinal IS NOT NULL"),
        ),
        Index(
            "uq_confidence_changes_decay_step",
            "team_id",
            "hypothesis_id",
            "epoch_id",
            "policy_version",
            "algorithm_version",
            "anchor_kind",
            "anchor_id",
            "window_ordinal",
            unique=True,
            postgresql_where=sa.text("cause_kind = 'decay'"),
        ),
        Index(
            "ix_confidence_changes_team_hypothesis_created",
            "team_id",
            "hypothesis_id",
            "created_at",
        ),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True)
    team_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("teams.id"), nullable=False
    )
    hypothesis_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    from_confidence: Mapped[str] = mapped_column(String(16), nullable=False)
    to_confidence: Mapped[str] = mapped_column(String(16), nullable=False)
    cause_kind: Mapped[str] = mapped_column(String(16), nullable=False)
    evidence_link_id: Mapped[UUID | None] = mapped_column(
        Uuid(as_uuid=True), nullable=True
    )
    created_by_task_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    idempotency_key: Mapped[str] = mapped_column(String(128), nullable=False)
    team_revision: Mapped[int] = mapped_column(
        BigInteger, nullable=False, default=0, server_default="0"
    )
    epoch_id: Mapped[UUID | None] = mapped_column(Uuid(as_uuid=True), nullable=True)
    accepted_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    transition_ordinal: Mapped[int | None] = mapped_column(sa.Integer, nullable=True)
    policy_version: Mapped[int | None] = mapped_column(sa.Integer, nullable=True)
    algorithm_version: Mapped[str | None] = mapped_column(String(32), nullable=True)
    anchor_kind: Mapped[str | None] = mapped_column(String(32), nullable=True)
    anchor_id: Mapped[UUID | None] = mapped_column(Uuid(as_uuid=True), nullable=True)
    window_ordinal: Mapped[int | None] = mapped_column(sa.Integer, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class Evaluation(Base):
    """An attributable assessment of one immutable Outcome."""
    __tablename__ = "evaluations"
    __table_args__ = (
        ForeignKeyConstraint(["outcome_id", "team_id"], ["outcomes.id",
            "outcomes.team_id"], name="fk_evaluations_outcome_team"),
        ForeignKeyConstraint(["created_by_task_id", "team_id"], ["tasks.id",
            "tasks.team_id"], name="fk_evaluations_created_task_team"),
        ForeignKeyConstraint(["resolved_by_task_id", "team_id"], ["tasks.id",
            "tasks.team_id"], name="fk_evaluations_resolved_task_team"),
        CheckConstraint("conclusion IN ('worked', 'mixed', 'failed', "
            "'inconclusive')", name="ck_evaluations_conclusion"),
        CheckConstraint("evaluator_kind IN ('rule', 'human', 'model')",
            name="ck_evaluations_evaluator_kind"),
        CheckConstraint("status IN ('proposed', 'recorded', 'rejected')",
            name="ck_evaluations_status"),
        CheckConstraint("length(evaluator_identity) > 0 AND "
            "length(evaluator_revision) > 0 AND "
            "length(idempotency_key) > 0 AND "
            "proposal_hash ~ '^sha256:[0-9a-f]{64}$' AND "
            "jsonb_typeof(findings) = 'object'", name="ck_evaluations_payload"),
        CheckConstraint(
            "(status = 'proposed' AND resolved_by_task_id "
                "IS NULL AND resolved_at IS NULL AND "
                "rejection_reason IS NULL) OR "
            "(status = 'recorded' AND resolved_by_task_id "
                "IS NOT NULL AND resolved_at IS NOT NULL AND "
                "rejection_reason IS NULL) OR "
            "(status = 'rejected' AND resolved_by_task_id "
                "IS NOT NULL AND resolved_at IS NOT NULL AND "
                "rejection_reason IS NOT NULL AND "
                "length(rejection_reason) > 0)",
            name="ck_evaluations_disposition",
        ),
        UniqueConstraint("id", "team_id", name="uq_evaluations_id_team"),
        UniqueConstraint("created_by_task_id", "idempotency_key",
            name="uq_evaluations_task_idempotency"),
        Index("ix_evaluations_team_outcome_status", "team_id", "outcome_id", "status"),
    )
    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True)
    team_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True),
        ForeignKey("teams.id"), nullable=False)
    outcome_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    conclusion: Mapped[str] = mapped_column(String, nullable=False)
    findings: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    evaluator_kind: Mapped[str] = mapped_column(String, nullable=False)
    evaluator_identity: Mapped[str] = mapped_column(String(255), nullable=False)
    evaluator_revision: Mapped[str] = mapped_column(String(255), nullable=False)
    status: Mapped[str] = mapped_column(String, nullable=False, default="proposed",
        server_default="proposed")
    idempotency_key: Mapped[str] = mapped_column(String(128), nullable=False)
    proposal_hash: Mapped[str] = mapped_column(String, nullable=False)
    created_by_task_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    resolved_by_task_id: Mapped[UUID | None] = mapped_column(Uuid(as_uuid=True),
        nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True),
        nullable=False, server_default=func.now())
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True),
        nullable=True)
    rejection_reason: Mapped[str | None] = mapped_column(Text, nullable=True)


class EvidenceLink(Base):
    """One logical evidence link with typed, same-Team subject references."""

    __tablename__ = "evidence_links"
    __table_args__ = (
        ForeignKeyConstraint(
            ["evaluation_id", "team_id"],
            ["evaluations.id", "evaluations.team_id"],
            name="fk_evidence_links_evaluation_subject_team",
        ),
        ForeignKeyConstraint(
            ["hypothesis_id", "team_id"],
            ["hypotheses.id", "hypotheses.team_id"],
            name="fk_evidence_links_hypothesis_team",
        ),
        ForeignKeyConstraint(
            ["originating_task_id", "team_id"],
            ["tasks.id", "tasks.team_id"],
            name="fk_evidence_links_originating_task_team",
        ),
        ForeignKeyConstraint(
            ["signal_id"],
            ["signals.id"],
            name="fk_evidence_links_signal",
        ),
        ForeignKeyConstraint(
            ["outcome_id", "team_id"],
            ["outcomes.id", "outcomes.team_id"],
            name="fk_evidence_links_outcome_team",
        ),
        ForeignKeyConstraint(
            ["epoch_id", "team_id"],
            ["decay_epochs.id", "decay_epochs.team_id"],
            name="fk_evidence_links_epoch_team",
        ),
        UniqueConstraint("id", "team_id", name="uq_evidence_links_id_team"),
        UniqueConstraint(
            "id",
            "hypothesis_id",
            "team_id",
            name="uq_evidence_links_id_hypothesis_team",
        ),
        UniqueConstraint(
            "evaluation_id",
            "reference_key",
            name="uq_evidence_links_evaluation_reference",
        ),
        UniqueConstraint(
            "hypothesis_id",
            "reference_key",
            name="uq_evidence_links_hypothesis_reference",
        ),
        CheckConstraint(
            "((subject_kind = 'evaluation' AND evaluation_id IS NOT NULL "
            "AND hypothesis_id IS NULL) OR "
            "(subject_kind = 'hypothesis' AND hypothesis_id IS NOT NULL "
            "AND evaluation_id IS NULL))",
            name="ck_evidence_links_subject",
        ),
        CheckConstraint(
            "(source_kind = 'outcome' AND outcome_id IS NOT NULL "
            "AND signal_id IS NULL) OR "
            "(source_kind = 'signal' AND signal_id IS NOT NULL "
            "AND outcome_id IS NULL)",
            name="ck_evidence_links_source",
        ),
        CheckConstraint(
            "stance IN ('supports', 'challenges', 'mentions')",
            name="ck_evidence_links_stance",
        ),
        CheckConstraint(
            "(snapshot_ref IS NULL AND snapshot_hash IS NULL) OR "
            "(snapshot_ref IS NOT NULL AND snapshot_hash IS NOT NULL "
            "AND snapshot_ref ~ '^snap://sha256/[0-9a-f]{64}$' "
            "AND snapshot_hash ~ '^sha256:[0-9a-f]{64}$' "
            "AND split_part(snapshot_ref, '/', 4) = "
            "split_part(snapshot_hash, ':', 2))",
            name="ck_evidence_links_snapshot_pair",
        ),
        CheckConstraint(
            "(quote_text IS NULL AND quote_start IS NULL AND quote_end IS NULL) OR "
            "(quote_text IS NOT NULL AND quote_start IS NOT NULL "
            "AND quote_end IS NOT NULL AND quote_start >= 0 "
            "AND quote_end > quote_start)",
            name="ck_evidence_links_quote_offsets",
        ),
        CheckConstraint(
            "length(reference_key) > 0",
            name="ck_evidence_links_reference_key",
        ),
        CheckConstraint(
            "((team_revision = 0 AND epoch_id IS NULL AND accepted_at IS NULL) OR "
            "(subject_kind = 'hypothesis' AND team_revision > 0 "
            "AND epoch_id IS NOT NULL AND accepted_at IS NOT NULL))",
            name="ck_evidence_links_revision_metadata",
        ),
        Index(
            "ix_evidence_links_team_epoch_hyp_rev",
            "team_id",
            "epoch_id",
            "hypothesis_id",
            "team_revision",
            postgresql_where=sa.text(
                "subject_kind = 'hypothesis' AND epoch_id IS NOT NULL"
            ),
        ),
        Index(
            "ix_evidence_links_team_source",
            "team_id",
            "source_kind",
            "outcome_id",
            "signal_id",
        ),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True)
    team_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("teams.id"), nullable=False
    )
    subject_kind: Mapped[str] = mapped_column(String, nullable=False)
    evaluation_id: Mapped[UUID | None] = mapped_column(
        Uuid(as_uuid=True), nullable=True
    )
    hypothesis_id: Mapped[UUID | None] = mapped_column(
        Uuid(as_uuid=True), nullable=True
    )
    originating_task_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True), nullable=False
    )
    source_kind: Mapped[str] = mapped_column(String, nullable=False)
    outcome_id: Mapped[UUID | None] = mapped_column(Uuid(as_uuid=True), nullable=True)
    signal_id: Mapped[UUID | None] = mapped_column(Uuid(as_uuid=True), nullable=True)
    snapshot_ref: Mapped[str | None] = mapped_column(String, nullable=True)
    snapshot_hash: Mapped[str | None] = mapped_column(String, nullable=True)
    stance: Mapped[str] = mapped_column(String, nullable=False)
    quote_text: Mapped[str | None] = mapped_column(Text, nullable=True)
    quote_start: Mapped[int | None] = mapped_column(nullable=True)
    quote_end: Mapped[int | None] = mapped_column(nullable=True)
    reference_key: Mapped[str] = mapped_column(String, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    team_revision: Mapped[int] = mapped_column(
        BigInteger, nullable=False, default=0, server_default="0"
    )
    epoch_id: Mapped[UUID | None] = mapped_column(Uuid(as_uuid=True), nullable=True)
    accepted_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )

    @hybrid_property
    def subject_id(self) -> UUID:
        """Expose the historical polymorphic subject ID to existing callers."""
        subject_id = self.evaluation_id or self.hypothesis_id
        if subject_id is None:
            raise ValueError("EvidenceLink subject is not set")
        return subject_id

    @subject_id.inplace.setter
    def _set_subject_id(self, value: UUID) -> None:
        if self.subject_kind == "evaluation":
            self.evaluation_id = value
            self.hypothesis_id = None
        elif self.subject_kind == "hypothesis":
            self.hypothesis_id = value
            self.evaluation_id = None
        else:
            raise ValueError("Unsupported EvidenceLink subject kind")

    @subject_id.inplace.expression
    @classmethod
    def _subject_id_expression(cls) -> sa.ColumnElement[UUID | None]:
        return sa.case(
            (cls.subject_kind == "evaluation", cls.evaluation_id),
            (cls.subject_kind == "hypothesis", cls.hypothesis_id),
            else_=None,
        )


class KnowledgeQualityAssessment(Base):
    """Immutable, evidence-bound quality assessment of a create or revise proposal."""

    __tablename__ = "knowledge_quality_assessments"
    __table_args__ = (
        ForeignKeyConstraint(
            ["learning_change_id", "team_id"],
            ["learning_changes.id", "learning_changes.team_id"],
            name="fk_knowledge_quality_assessments_learning_change_team",
        ),
        ForeignKeyConstraint(
            ["creating_task_id", "team_id"],
            ["tasks.id", "tasks.team_id"],
            name="fk_knowledge_quality_assessments_task_team",
        ),
        UniqueConstraint(
            "learning_change_id",
            name="uq_knowledge_quality_assessments_learning_change",
        ),
        UniqueConstraint(
            "id",
            "team_id",
            name="uq_knowledge_quality_assessments_id_team",
        ),
        UniqueConstraint(
            "creating_task_id",
            "idempotency_key",
            name="uq_knowledge_quality_assessments_task_idempotency",
        ),
        CheckConstraint(
            "status = 'recorded'",
            name="ck_knowledge_quality_assessments_status",
        ),
        CheckConstraint(
            "evaluator_kind IN ('rule', 'human', 'model')",
            name="ck_knowledge_quality_assessments_evaluator_kind",
        ),
        CheckConstraint(
            "length(rubric_identity) > 0 AND length(rubric_revision) > 0 "
            "AND length(evaluator_identity) > 0 "
            "AND length(evaluator_revision) > 0 "
            "AND length(idempotency_key) > 0",
            name="ck_knowledge_quality_assessments_identity",
        ),
        CheckConstraint(
            "proposal_hash ~ '^sha256:[0-9a-f]{64}$' AND "
            "evidence_basis_hash ~ '^sha256:[0-9a-f]{64}$' AND "
            "lineage_report_hash ~ '^sha256:[0-9a-f]{64}$' AND "
            "evidence_reference_hash ~ '^sha256:[0-9a-f]{64}$' AND "
            "assessment_payload_hash ~ '^sha256:[0-9a-f]{64}$'",
            name="ck_knowledge_quality_assessments_hashes",
        ),
        CheckConstraint(
            "jsonb_typeof(dimensions) = 'object' AND "
            "jsonb_typeof(lineage_report) = 'object' AND "
            "length(narrative) > 0",
            name="ck_knowledge_quality_assessments_payload",
        ),
        Index(
            "ix_knowledge_quality_assessments_team_learning_change",
            "team_id",
            "learning_change_id",
        ),
    )
    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True)
    team_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("teams.id"), nullable=False
    )
    status: Mapped[str] = mapped_column(
        String(16), nullable=False, default="recorded", server_default="recorded"
    )
    learning_change_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True), nullable=False
    )
    creating_task_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True), nullable=False
    )
    proposal_hash: Mapped[str] = mapped_column(String, nullable=False)
    evidence_basis_hash: Mapped[str] = mapped_column(String, nullable=False)
    rubric_identity: Mapped[str] = mapped_column(String(255), nullable=False)
    rubric_revision: Mapped[str] = mapped_column(String(64), nullable=False)
    evaluator_kind: Mapped[str] = mapped_column(String(16), nullable=False)
    evaluator_identity: Mapped[str] = mapped_column(String(255), nullable=False)
    evaluator_revision: Mapped[str] = mapped_column(String(255), nullable=False)
    dimensions: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    narrative: Mapped[str] = mapped_column(Text, nullable=False)
    lineage_report: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    lineage_report_hash: Mapped[str] = mapped_column(String, nullable=False)
    evidence_reference_hash: Mapped[str] = mapped_column(String, nullable=False)
    assessment_payload_hash: Mapped[str] = mapped_column(String, nullable=False)
    idempotency_key: Mapped[str] = mapped_column(String(128), nullable=False)
    recorded_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )



class LearningChangeOperatorProvenance(Base):
    """Immutable host-authenticated Operator identity for a lifecycle proposal."""

    __tablename__ = "learning_change_operator_provenance"
    __table_args__ = (
        ForeignKeyConstraint(
            ["learning_change_id", "team_id"],
            ["learning_changes.id", "learning_changes.team_id"],
            name="fk_learning_change_operator_provenance_learning_change_team",
        ),
        CheckConstraint(
            "length(btrim(issuer)) > 0 AND length(btrim(subject)) > 0",
            name="ck_learning_change_operator_provenance_identity",
        ),
    )

    learning_change_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True), primary_key=True
    )
    team_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    issuer: Mapped[str] = mapped_column(String(512), nullable=False)
    subject: Mapped[str] = mapped_column(String(512), nullable=False)
    recorded_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class KnowledgeRevalidationAssessment(Base):
    """Immutable evidence-bound assessment of one revalidation proposal."""

    __tablename__ = "knowledge_revalidation_assessments"
    __table_args__ = (
        ForeignKeyConstraint(
            ["task_id", "team_id"],
            ["tasks.id", "tasks.team_id"],
            name="fk_knowledge_revalidation_assessments_task_team",
        ),
        ForeignKeyConstraint(
            ["learning_change_id", "operation", "team_id"],
            [
                "learning_changes.id",
                "learning_changes.operation",
                "learning_changes.team_id",
            ],
            name="fk_kra_learning_change_operation_team",
        ),
        ForeignKeyConstraint(
            ["learning_change_id", "knowledge_item_id", "team_id"],
            [
                "learning_changes.id",
                "learning_changes.target_id",
                "learning_changes.team_id",
            ],
            name="fk_kra_learning_change_target_team",
        ),
        ForeignKeyConstraint(
            ["knowledge_item_id", "team_id"],
            ["knowledge_items.id", "knowledge_items.team_id"],
            name="fk_knowledge_revalidation_assessments_knowledge_item_team",
        ),
        ForeignKeyConstraint(
            ["current_learning_change_id", "team_id"],
            ["learning_changes.id", "learning_changes.team_id"],
            name="fk_knowledge_revalidation_assessments_current_change_team",
        ),
        ForeignKeyConstraint(
            ["request_event_id", "task_id"],
            ["events.id", "events.task_id"],
            name="fk_knowledge_revalidation_assessments_request_event_task",
        ),
        ForeignKeyConstraint(
            ["recorded_event_id", "task_id"],
            ["events.id", "events.task_id"],
            name="fk_knowledge_revalidation_assessments_recorded_event_task",
        ),
        UniqueConstraint(
            "id", "team_id",
            name="uq_knowledge_revalidation_assessments_id_team",
        ),
        UniqueConstraint(
            "team_id", "learning_change_id",
            name="uq_knowledge_revalidation_assessments_team_learning_change",
        ),
        UniqueConstraint(
            "task_id", name="uq_knowledge_revalidation_assessments_task"
        ),
        UniqueConstraint(
            "task_id", "idempotency_key",
            name="uq_knowledge_revalidation_assessments_task_idempotency",
        ),
        UniqueConstraint(
            "request_event_id",
            name="uq_knowledge_revalidation_assessments_request_event",
        ),
        UniqueConstraint(
            "recorded_event_id",
            name="uq_knowledge_revalidation_assessments_recorded_event",
        ),
        CheckConstraint(
            "operation = 'revalidate'",
            name="ck_knowledge_revalidation_assessments_operation",
        ),
        CheckConstraint(
            "assessment_version > 0 AND task_attempt > 0 "
            "AND target_content_version > 0",
            name="ck_knowledge_revalidation_assessments_version_attempt",
        ),
        CheckConstraint(
            "length(btrim(idempotency_key)) > 0 AND "
            "length(btrim(evaluator_identity)) > 0 AND "
            "length(btrim(evaluator_revision)) > 0",
            name="ck_knowledge_revalidation_assessments_identity",
        ),
        CheckConstraint(
            "target_content_hash ~ '^sha256:[0-9a-f]{64}$' AND "
            "target_state_hash ~ '^sha256:[0-9a-f]{64}$' AND "
            "proposal_hash ~ '^sha256:[0-9a-f]{64}$' AND "
            "proposed_state_hash ~ '^sha256:[0-9a-f]{64}$' AND "
            "evidence_basis_hash ~ '^sha256:[0-9a-f]{64}$' AND "
            "request_hash ~ '^sha256:[0-9a-f]{64}$' AND "
            "request_event_payload_hash ~ '^sha256:[0-9a-f]{64}$' AND "
            "payload_hash ~ '^sha256:[0-9a-f]{64}$'",
            name="ck_knowledge_revalidation_assessments_hashes",
        ),
        CheckConstraint(
            "target_content_hash_scheme = 'watch.r7b.knowledge-content.v2'",
            name="ck_knowledge_revalidation_assessments_content_hash_scheme",
        ),
        CheckConstraint(
            "freshness_disposition IN "
            "('current', 'stale', 'insufficient', 'conflicting', 'unassessable')",
            name="ck_knowledge_revalidation_assessments_freshness",
        ),
        CheckConstraint(
            "assessment_result IN ('supported', 'not_supported', 'indeterminate')",
            name="ck_knowledge_revalidation_assessments_result",
        ),
        CheckConstraint(
            "jsonb_typeof(evidence_refs) = 'array' "
            "AND jsonb_typeof(findings) = 'array'",
            name="ck_knowledge_revalidation_assessments_payload_shape",
        ),
        CheckConstraint(
            "request_event_id <> recorded_event_id",
            name="ck_knowledge_revalidation_assessments_distinct_events",
        ),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True)
    team_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    task_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    task_attempt: Mapped[int] = mapped_column(nullable=False)
    learning_change_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True), nullable=False
    )
    operation: Mapped[str] = mapped_column(
        String(16), nullable=False, default="revalidate", server_default="revalidate"
    )
    knowledge_item_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True), nullable=False
    )
    current_learning_change_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True), nullable=False
    )
    target_content_version: Mapped[int] = mapped_column(nullable=False)
    target_content_hash: Mapped[str] = mapped_column(String(71), nullable=False)
    target_content_hash_scheme: Mapped[str] = mapped_column(
        String(64), nullable=False
    )
    target_state_hash: Mapped[str] = mapped_column(String(71), nullable=False)
    proposal_hash: Mapped[str] = mapped_column(String(71), nullable=False)
    proposed_state_hash: Mapped[str] = mapped_column(String(71), nullable=False)
    evidence_basis_hash: Mapped[str] = mapped_column(String(71), nullable=False)
    evidence_refs: Mapped[list[dict[str, Any]]] = mapped_column(
        JSONB, nullable=False
    )
    assessment_version: Mapped[int] = mapped_column(nullable=False)
    evaluator_identity: Mapped[str] = mapped_column(String(255), nullable=False)
    evaluator_revision: Mapped[str] = mapped_column(String(255), nullable=False)
    freshness_disposition: Mapped[str] = mapped_column(String(32), nullable=False)
    findings: Mapped[list[dict[str, Any]]] = mapped_column(JSONB, nullable=False)
    assessment_result: Mapped[str] = mapped_column(String(32), nullable=False)
    idempotency_key: Mapped[str] = mapped_column(String(128), nullable=False)
    request_hash: Mapped[str] = mapped_column(String(71), nullable=False)
    request_event_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True), nullable=False
    )
    request_event_payload_hash: Mapped[str] = mapped_column(
        String(71), nullable=False
    )
    recorded_event_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True), nullable=False
    )
    recorded_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    payload_hash: Mapped[str] = mapped_column(String(71), nullable=False)


class KnowledgeLifecycleAssessment(Base):
    """Immutable deterministic assessment of one retire or supersede proposal."""

    __tablename__ = "knowledge_lifecycle_assessments"
    __table_args__ = (
        ForeignKeyConstraint(
            ["task_id", "team_id"],
            ["tasks.id", "tasks.team_id"],
            name="fk_knowledge_lifecycle_assessments_task_team",
        ),
        ForeignKeyConstraint(
            ["learning_change_id", "operation", "team_id"],
            [
                "learning_changes.id",
                "learning_changes.operation",
                "learning_changes.team_id",
            ],
            name="fk_kla_learning_change_operation_team",
        ),
        ForeignKeyConstraint(
            ["learning_change_id", "knowledge_item_id", "team_id"],
            [
                "learning_changes.id",
                "learning_changes.target_id",
                "learning_changes.team_id",
            ],
            name="fk_knowledge_lifecycle_assessments_learning_change_target_team",
        ),
        ForeignKeyConstraint(
            ["knowledge_item_id", "team_id"],
            ["knowledge_items.id", "knowledge_items.team_id"],
            name="fk_knowledge_lifecycle_assessments_knowledge_item_team",
        ),
        ForeignKeyConstraint(
            ["current_learning_change_id", "team_id"],
            ["learning_changes.id", "learning_changes.team_id"],
            name="fk_knowledge_lifecycle_assessments_current_change_team",
        ),
        ForeignKeyConstraint(
            ["successor_knowledge_item_id", "team_id"],
            ["knowledge_items.id", "knowledge_items.team_id"],
            name="fk_knowledge_lifecycle_assessments_successor_item_team",
        ),
        ForeignKeyConstraint(
            ["successor_current_learning_change_id", "team_id"],
            ["learning_changes.id", "learning_changes.team_id"],
            name="fk_kla_successor_current_change_team",
        ),
        ForeignKeyConstraint(
            ["learning_change_id"],
            ["learning_change_operator_provenance.learning_change_id"],
            name="fk_knowledge_lifecycle_assessments_operator_provenance",
        ),
        ForeignKeyConstraint(
            ["request_event_id", "task_id"],
            ["events.id", "events.task_id"],
            name="fk_knowledge_lifecycle_assessments_request_event_task",
        ),
        ForeignKeyConstraint(
            ["recorded_event_id", "task_id"],
            ["events.id", "events.task_id"],
            name="fk_knowledge_lifecycle_assessments_recorded_event_task",
        ),
        UniqueConstraint(
            "id", "team_id",
            name="uq_knowledge_lifecycle_assessments_id_team",
        ),
        UniqueConstraint(
            "team_id", "learning_change_id",
            name="uq_knowledge_lifecycle_assessments_team_learning_change",
        ),
        UniqueConstraint(
            "task_id", name="uq_knowledge_lifecycle_assessments_task"
        ),
        UniqueConstraint(
            "task_id", "idempotency_key",
            name="uq_knowledge_lifecycle_assessments_task_idempotency",
        ),
        UniqueConstraint(
            "request_event_id",
            name="uq_knowledge_lifecycle_assessments_request_event",
        ),
        UniqueConstraint(
            "recorded_event_id",
            name="uq_knowledge_lifecycle_assessments_recorded_event",
        ),
        CheckConstraint(
            "operation IN ('retire', 'supersede')",
            name="ck_knowledge_lifecycle_assessments_operation",
        ),
        CheckConstraint(
            "assessment_version > 0 AND task_attempt > 0 "
            "AND target_content_version > 0 "
            "AND (successor_content_version IS NULL OR successor_content_version > 0)",
            name="ck_knowledge_lifecycle_assessments_version_attempt",
        ),
        CheckConstraint(
            "length(btrim(idempotency_key)) > 0",
            name="ck_knowledge_lifecycle_assessments_idempotency",
        ),
        CheckConstraint(
            "target_content_hash ~ '^sha256:[0-9a-f]{64}$' AND "
            "target_state_hash ~ '^sha256:[0-9a-f]{64}$' AND "
            "proposal_hash ~ '^sha256:[0-9a-f]{64}$' AND "
            "proposed_state_hash ~ '^sha256:[0-9a-f]{64}$' AND "
            "evidence_basis_hash ~ '^sha256:[0-9a-f]{64}$' AND "
            "request_hash ~ '^sha256:[0-9a-f]{64}$' AND "
            "request_event_payload_hash ~ '^sha256:[0-9a-f]{64}$' AND "
            "payload_hash ~ '^sha256:[0-9a-f]{64}$'",
            name="ck_knowledge_lifecycle_assessments_hashes",
        ),
        CheckConstraint(
            "target_content_hash_scheme = 'watch.r7b.knowledge-content.v2'",
            name="ck_knowledge_lifecycle_assessments_content_hash_scheme",
        ),
        CheckConstraint(
            "jsonb_typeof(evidence_refs) = 'array' AND "
            "jsonb_typeof(findings) = 'array' AND "
            "jsonb_typeof(operator_rationale) = 'object' AND "
            "jsonb_typeof(variant_payload) = 'object'",
            name="ck_knowledge_lifecycle_assessments_payload_shape",
        ),
        CheckConstraint(
            "(operation = 'retire' AND variant_payload = '{}'::jsonb AND "
            "successor_knowledge_item_id IS NULL AND "
            "successor_current_learning_change_id IS NULL AND "
            "successor_content_version IS NULL AND successor_content_hash IS NULL AND "
            "successor_content_hash_scheme IS NULL AND successor_status IS NULL AND "
            "successor_review_after IS NULL AND successor_state_hash IS NULL) OR "
            "(operation = 'supersede' AND "
            "variant_payload = jsonb_build_object("
            "'successor_team_id', variant_payload->'successor_team_id') AND "
            "variant_payload ? 'successor_team_id' AND "
            "variant_payload->>'successor_team_id' IS NOT NULL AND "
            "variant_payload->>'successor_team_id' = team_id::text AND "
            "successor_knowledge_item_id IS NOT NULL AND "
            "successor_current_learning_change_id IS NOT NULL AND "
            "successor_content_version IS NOT NULL AND "
            "successor_content_hash IS NOT NULL AND "
            "successor_content_hash_scheme IS NOT NULL AND "
            "successor_status IS NOT NULL AND "
            "(successor_review_after IS NOT NULL OR "
            "assessment_result = 'ineligible') AND "
            "successor_state_hash IS NOT NULL)",
            name="ck_knowledge_lifecycle_assessments_variant_shape",
        ),
        CheckConstraint(
            "successor_knowledge_item_id IS NULL OR "
            "successor_knowledge_item_id <> knowledge_item_id",
            name="ck_knowledge_lifecycle_assessments_no_self_supersession",
        ),
        CheckConstraint(
            "successor_content_hash IS NULL OR "
            "successor_content_hash ~ '^sha256:[0-9a-f]{64}$'",
            name="ck_knowledge_lifecycle_assessments_successor_hash",
        ),
        CheckConstraint(
            "successor_content_hash_scheme IS NULL OR "
            "successor_content_hash_scheme = 'watch.r7b.knowledge-content.v2'",
            name="ck_knowledge_lifecycle_assessments_successor_hash_scheme",
        ),
        CheckConstraint(
            "successor_status IS NULL OR "
            "successor_status IN ('active', 'needs_review', 'retired')",
            name="ck_knowledge_lifecycle_assessments_successor_status",
        ),
        CheckConstraint(
            "successor_state_hash IS NULL OR "
            "successor_state_hash ~ '^sha256:[0-9a-f]{64}$'",
            name="ck_knowledge_lifecycle_assessments_successor_state_hash",
        ),
        CheckConstraint(
            "assessment_result IN ('eligible', 'ineligible')",
            name="ck_knowledge_lifecycle_assessments_result",
        ),
        CheckConstraint(
            "request_event_id <> recorded_event_id",
            name="ck_knowledge_lifecycle_assessments_distinct_events",
        ),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True)
    team_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    task_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    task_attempt: Mapped[int] = mapped_column(nullable=False)
    learning_change_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True), nullable=False
    )
    operation: Mapped[str] = mapped_column(String(16), nullable=False)
    knowledge_item_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True), nullable=False
    )
    current_learning_change_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True), nullable=False
    )
    target_content_version: Mapped[int] = mapped_column(nullable=False)
    target_content_hash: Mapped[str] = mapped_column(String(71), nullable=False)
    target_content_hash_scheme: Mapped[str] = mapped_column(
        String(64), nullable=False
    )
    target_state_hash: Mapped[str] = mapped_column(String(71), nullable=False)
    proposal_hash: Mapped[str] = mapped_column(String(71), nullable=False)
    proposed_state_hash: Mapped[str] = mapped_column(String(71), nullable=False)
    evidence_basis_hash: Mapped[str] = mapped_column(String(71), nullable=False)
    evidence_refs: Mapped[list[dict[str, Any]]] = mapped_column(
        JSONB, nullable=False
    )
    assessment_version: Mapped[int] = mapped_column(nullable=False)
    operator_rationale: Mapped[dict[str, Any]] = mapped_column(
        JSONB, nullable=False
    )
    findings: Mapped[list[dict[str, Any]]] = mapped_column(JSONB, nullable=False)
    assessment_result: Mapped[str] = mapped_column(String(32), nullable=False)
    variant_payload: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    successor_knowledge_item_id: Mapped[UUID | None] = mapped_column(
        Uuid(as_uuid=True), nullable=True
    )
    successor_current_learning_change_id: Mapped[UUID | None] = mapped_column(
        Uuid(as_uuid=True), nullable=True
    )
    successor_content_version: Mapped[int | None] = mapped_column(nullable=True)
    successor_content_hash: Mapped[str | None] = mapped_column(
        String(71), nullable=True
    )
    successor_content_hash_scheme: Mapped[str | None] = mapped_column(
        String(64), nullable=True
    )
    successor_status: Mapped[str | None] = mapped_column(
        String(32), nullable=True
    )
    successor_review_after: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    successor_state_hash: Mapped[str | None] = mapped_column(
        String(71), nullable=True
    )
    idempotency_key: Mapped[str] = mapped_column(String(128), nullable=False)
    request_hash: Mapped[str] = mapped_column(String(71), nullable=False)
    request_event_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True), nullable=False
    )
    request_event_payload_hash: Mapped[str] = mapped_column(
        String(71), nullable=False
    )
    recorded_event_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True), nullable=False
    )
    recorded_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    payload_hash: Mapped[str] = mapped_column(String(71), nullable=False)


class SignalDisposition(Base):
    """Immutable physical record of one Signal triage disposition."""

    __tablename__ = "signal_dispositions"
    __table_args__ = (
        PrimaryKeyConstraint("id", name="pk_signal_dispositions"),
        UniqueConstraint(
            "team_id",
            "signal_id",
            name="uq_signal_dispositions_team_signal",
        ),
        CheckConstraint(
            "disposition IN ('matched', 'duplicate', 'deferred')",
            name="ck_signal_dispositions_disposition",
        ),
        CheckConstraint(
            "("
            "disposition = 'matched' AND thread_id IS NOT NULL "
            "AND duplicate_of_signal_id IS NULL AND reason_code IS NULL"
            ") OR ("
            "disposition = 'duplicate' AND thread_id IS NULL "
            "AND duplicate_of_signal_id IS NOT NULL AND reason_code IS NULL"
            ") OR ("
            "disposition = 'deferred' AND thread_id IS NULL "
            "AND duplicate_of_signal_id IS NULL AND reason_code IS NOT NULL"
            ")",
            name="ck_signal_dispositions_reference_matrix",
        ),
        CheckConstraint(
            "identity_version = 'triage_identity_v1'",
            name="ck_signal_dispositions_identity_version",
        ),
        CheckConstraint(
            "duplicate_of_signal_id IS NULL "
            "OR duplicate_of_signal_id <> signal_id",
            name="ck_signal_dispositions_not_self_duplicate",
        ),
        CheckConstraint(
            "("
            "disposition = 'deferred' AND reason_code IS NOT NULL "
            "AND reason_code IN ("
            "'no_eligible_thread', 'ambiguous_thread_match', "
            "'insufficient_evidence', 'no_compatible_evidence', "
            "'evidence_limit_exceeded', "
            "'dormant_thread_requires_reactivation'"
            ")"
            ") OR ("
            "disposition IN ('matched', 'duplicate') AND reason_code IS NULL"
            ")",
            name="ck_signal_dispositions_deferred_reason",
        ),
        ForeignKeyConstraint(
            ["team_id"],
            ["teams.id"],
            name="fk_signal_dispositions_team",
            onupdate="RESTRICT",
            ondelete="RESTRICT",
            deferrable=False,
        ),
        ForeignKeyConstraint(
            ["signal_id"],
            ["signals.id"],
            name="fk_signal_dispositions_signal",
            onupdate="RESTRICT",
            ondelete="RESTRICT",
            deferrable=False,
        ),
        ForeignKeyConstraint(
            ["duplicate_of_signal_id"],
            ["signals.id"],
            name="fk_signal_dispositions_duplicate_signal",
            onupdate="RESTRICT",
            ondelete="RESTRICT",
            deferrable=False,
        ),
        ForeignKeyConstraint(
            ["thread_id", "team_id"],
            ["threads.id", "threads.team_id"],
            name="fk_signal_dispositions_thread_team",
            match="SIMPLE",
            onupdate="RESTRICT",
            ondelete="RESTRICT",
            deferrable=False,
        ),
        ForeignKeyConstraint(
            [
                "decided_by_task_id",
                "team_id",
                "signal_id",
                "identity_version",
            ],
            [
                "tasks.id",
                "tasks.team_id",
                "tasks.signal_id",
                "tasks.identity_version",
            ],
            name="fk_signal_dispositions_task_identity",
            onupdate="RESTRICT",
            ondelete="RESTRICT",
            deferrable=False,
        ),
        Index("ix_signal_dispositions_signal_id", "signal_id"),
        Index(
            "ix_signal_dispositions_duplicate_of_signal_id",
            "duplicate_of_signal_id",
            postgresql_where=sa.text("duplicate_of_signal_id IS NOT NULL"),
        ),
        Index(
            "ix_signal_dispositions_thread_id_team_id",
            "thread_id",
            "team_id",
            postgresql_where=sa.text("thread_id IS NOT NULL"),
        ),
        Index(
            "ix_signal_dispositions_decided_by_task_identity",
            "decided_by_task_id",
            "team_id",
            "signal_id",
            "identity_version",
        ),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    team_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    signal_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    disposition: Mapped[str] = mapped_column(String, nullable=False)
    thread_id: Mapped[UUID | None] = mapped_column(Uuid(as_uuid=True))
    duplicate_of_signal_id: Mapped[UUID | None] = mapped_column(Uuid(as_uuid=True))
    reason_code: Mapped[str | None] = mapped_column(String)
    decided_by_task_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    identity_version: Mapped[str] = mapped_column(String, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=FetchedValue(), nullable=False
    )
