"""RW-5 decay schema, policy, and World Memory writer retrofit proofs."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterator
from uuid import UUID, uuid4

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import func, select, text
from sqlalchemy.engine import Engine
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session, sessionmaker

import core.update_thread as update_thread_module
import core.world_memory as world_memory_module
from core.database_locking import CanonicalLockCoordinator
from core.models import (
    ConfidenceChange,
    DecayEpoch,
    DecayEpochBaseline,
    DecayEvent,
    Evaluation,
    Event,
    EvidenceLink,
    Hypothesis,
    Outcome,
    Signal,
    Task,
    Team,
    TeamPolicy,
    Thread,
)
from core.operator_approval import canonical_operator_identity
from core.policy import (
    DECAY_ACTION_LOWER_ONE_BAND,
    DecayPolicy,
    InvalidPolicyError,
    daily_task_quota,
    decay_policy,
    knowledge_item_review_interval_days,
)
from core.snapshot_store import SnapshotStore
from core.state_assessment import _timestamp
from core.world_memory import (
    ConfidenceChangeProposal,
    EvidenceLinkProposal,
    HypothesisCreateProposal,
    ModelUpdateThreadEnvelope,
    OperatorUpdateRequest,
    ResolveThreadRequest,
    WorldMemoryCommitService,
    build_request_event_payload,
    task_id_for_request,
)

pytestmark = pytest.mark.isolated_db


@dataclass(frozen=True)
class DecayWriterContext:
    team_id: UUID
    policy_id: UUID
    thread_id: UUID
    source_task_id: UUID
    signal_id: UUID
    hypothesis_id: UUID
    evidence_link_ids: tuple[UUID, UUID]
    snapshot_ref: str
    snapshot_hash: str
    epoch_id: UUID


@pytest.fixture
def decay_writer_context(
    session_factory: sessionmaker[Session],
    snapshot_store: SnapshotStore,
) -> Iterator[DecayWriterContext]:
    team_id, policy_id, thread_id, source_task_id, signal_id, hypothesis_id = (
        uuid4() for _ in range(6)
    )
    evidence_ids = (uuid4(), uuid4())
    epoch_id = uuid4()
    snapshot_ref, snapshot_hash = snapshot_store.put(
        b"RW-5 writer retrofit evidence fixture."
    )
    now = datetime.now(timezone.utc)
    context = DecayWriterContext(
        team_id=team_id,
        policy_id=policy_id,
        thread_id=thread_id,
        source_task_id=source_task_id,
        signal_id=signal_id,
        hypothesis_id=hypothesis_id,
        evidence_link_ids=evidence_ids,
        snapshot_ref=snapshot_ref,
        snapshot_hash=snapshot_hash,
        epoch_id=epoch_id,
    )
    with session_factory.begin() as session:
        session.add(Team(id=team_id, domain="rw5_decay_test", status="active"))
        session.flush()
        session.add(
            TeamPolicy(
                id=policy_id,
                team_id=team_id,
                version=1,
                rules={"decay": {"decay_window_seconds": 3600}},
            )
        )
        # Persist the composite policy key before creating dependent Tasks.
        session.flush()
        session.add(
            Thread(
                id=thread_id,
                team_id=team_id,
                domain="rw5_decay_test",
                title="RW-5 decay writer target",
                status="active",
            )
        )
        session.add(
            Task(
                id=source_task_id,
                team_id=team_id,
                task_type="ingest_source",
                status="done",
                attempt_count=1,
                policy_version=1,
                allowed_writes=["Signal"],
                budget={
                    "max_tool_calls": 0,
                    "max_cost_usd": 0.0,
                    "deadline_seconds": 60,
                },
                completed_at=now,
                max_attempts=3,
            )
        )
        session.flush()
        session.add(
            Signal(
                id=signal_id,
                domain="rw5_decay_test",
                source_type="fixture",
                origin_url=f"https://example.test/rw5/{signal_id}",
                fetched_at=now,
                content_hash=snapshot_hash,
                snapshot_ref=snapshot_ref,
            )
        )
        session.add(
            Hypothesis(
                id=hypothesis_id,
                team_id=team_id,
                thread_id=thread_id,
                statement="Existing hypothesis for ordered confidence changes.",
                status="active",
                confidence="low",
                created_at=now,
                last_touched_at=now,
            )
        )
        session.flush()
        session.add_all(
            [
                EvidenceLink(
                    id=evidence_ids[0],
                    team_id=team_id,
                    subject_kind="hypothesis",
                    evaluation_id=None,
                    hypothesis_id=hypothesis_id,
                    originating_task_id=source_task_id,
                    source_kind="signal",
                    outcome_id=None,
                    signal_id=signal_id,
                    snapshot_ref=snapshot_ref,
                    snapshot_hash=snapshot_hash,
                    stance="supports",
                    quote_text=None,
                    quote_start=None,
                    quote_end=None,
                    reference_key="rw5-legacy-evidence-one",
                    created_at=now,
                ),
                EvidenceLink(
                    id=evidence_ids[1],
                    team_id=team_id,
                    subject_kind="hypothesis",
                    evaluation_id=None,
                    hypothesis_id=hypothesis_id,
                    originating_task_id=source_task_id,
                    source_kind="signal",
                    outcome_id=None,
                    signal_id=signal_id,
                    snapshot_ref=snapshot_ref,
                    snapshot_hash=snapshot_hash,
                    stance="challenges",
                    quote_text=None,
                    quote_start=None,
                    quote_end=None,
                    reference_key="rw5-legacy-evidence-two",
                    created_at=now,
                ),
            ]
        )
        session.flush()
        session.add(
            DecayEpoch(
                id=epoch_id,
                team_id=team_id,
                epoch_ordinal=1,
                predecessor_epoch_id=None,
                transition_kind="genesis",
                transition_key="rw5-test-genesis",
                policy_version=1,
                algorithm_version="rw5-decay-v1",
                baseline_team_revision=0,
                origin_at=now,
                last_clock_at=now,
                clock_rebase_generation=0,
                status="active",
                created_by_actor="operator:rw5-test",
                created_at=now,
            )
        )
        session.flush()
    yield context


def _sqlstate(error: DBAPIError) -> str | None:
    return getattr(error.orig, "sqlstate", None) or getattr(
        error.orig, "pgcode", None
    )


def _assert_sqlstate(
    session_factory: sessionmaker[Session],
    statement: str,
    parameters: dict[str, object],
    expected: str,
) -> None:
    with pytest.raises(DBAPIError) as error:
        with session_factory.begin() as session:
            session.execute(text(statement), parameters)
    assert _sqlstate(error.value) == expected


def _migrate(engine: Engine, operation: str, revision: str) -> None:
    config = Config(str(Path(__file__).resolve().parents[1] / "alembic.ini"))
    with engine.begin() as connection:
        connection.exec_driver_sql("SET LOCAL ROLE watch_owner")
        config.attributes["connection"] = connection
        if operation == "upgrade":
            command.upgrade(config, revision)
        elif operation == "downgrade":
            command.downgrade(config, revision)
        else:
            raise ValueError("unsupported migration operation")


def _make_operator_task(
    session_factory: sessionmaker[Session],
    context: DecayWriterContext,
    proposals: list[Any],
) -> tuple[UUID, str]:
    operator_id = canonical_operator_identity(
        "https://host.example/identity",
        "operator-rw5-decay-writer",
    )
    request = OperatorUpdateRequest(
        thread_id=context.thread_id,
        idempotency_key=uuid4(),
        proposals=proposals,
    )
    task_id = task_id_for_request(context.team_id, request.idempotency_key)
    payload = build_request_event_payload(
        task_id=task_id,
        team_id=context.team_id,
        policy_version=1,
        operator_id=operator_id,
        request=request,
    )
    now = datetime.now(timezone.utc)
    with session_factory.begin() as session:
        session.add(
            Task(
                id=task_id,
                team_id=context.team_id,
                task_type="operator_update",
                status="running",
                attempt_count=1,
                policy_version=1,
                objective_id=None,
                plan_id=None,
                plan_action_id=None,
                allowed_writes=["EvidenceLink", "Hypothesis", "ConfidenceChange"],
                budget={"max_tool_calls": 0, "max_cost_usd": 0.0},
                completed_at=None,
                max_attempts=3,
            )
        )
        session.flush()
        session.add(
            Event(
                id=uuid4(),
                task_id=task_id,
                type="operator_update_requested",
                payload=payload,
                created_at=now,
            )
        )
    return task_id, operator_id


def _writer_proposals(context: DecayWriterContext) -> list[object]:
    new_hypothesis_id = uuid4()
    return [
        HypothesisCreateProposal(
            kind="hypothesis_create",
            key="rw5-create-hypothesis",
            hypothesis_id=new_hypothesis_id,
            statement="A hypothesis created under an active decay epoch.",
        ),
        EvidenceLinkProposal(
            kind="evidence_link_add",
            key="rw5-add-epoch-evidence",
            hypothesis_id=new_hypothesis_id,
            source_kind="signal",
            signal_id=context.signal_id,
            stance="supports",
            snapshot_ref=context.snapshot_ref,
            snapshot_hash=context.snapshot_hash,
        ),
        ConfidenceChangeProposal(
            kind="confidence_change",
            key="rw5-confidence-step-one",
            hypothesis_id=context.hypothesis_id,
            evidence_link_id=context.evidence_link_ids[0],
            to_confidence="moderate",
        ),
        ConfidenceChangeProposal(
            kind="confidence_change",
            key="rw5-confidence-step-two",
            hypothesis_id=context.hypothesis_id,
            evidence_link_id=context.evidence_link_ids[1],
            to_confidence="high",
        ),
    ]


def _create_epoch(
    session: Session,
    *,
    team_id: UUID,
    policy_version: int,
    ordinal: int,
    predecessor: UUID | None,
    transition_kind: str,
    transition_key: str,
    algorithm_version: str = "rw5-decay-v1",
    now: datetime | None = None,
) -> DecayEpoch:
    created_at = now or datetime.now(timezone.utc)
    epoch = DecayEpoch(
        id=uuid4(),
        team_id=team_id,
        epoch_ordinal=ordinal,
        predecessor_epoch_id=predecessor,
        transition_kind=transition_kind,
        transition_key=transition_key,
        policy_version=policy_version,
        algorithm_version=algorithm_version,
        baseline_team_revision=0,
        origin_at=created_at,
        last_clock_at=created_at,
        clock_rebase_generation=0,
        status="active",
        created_by_actor="operator:rw5-test",
        created_at=created_at,
    )
    session.add(epoch)
    session.flush()
    return epoch


@pytest.mark.parametrize(
    ("rules", "expected_seconds", "expected_action"),
    [
        (
            {"decay": {"decay_window_seconds": 3600}},
            3600,
            DECAY_ACTION_LOWER_ONE_BAND,
        ),
        (
            {
                "decay": {
                    "decay_window_seconds": 1.5,
                    "decay_action": DECAY_ACTION_LOWER_ONE_BAND,
                }
            },
            1.5,
            DECAY_ACTION_LOWER_ONE_BAND,
        ),
    ],
)
def test_decay_policy_accepts_positive_finite_windows(
    rules: dict[str, object],
    expected_seconds: float,
    expected_action: str,
) -> None:
    result = decay_policy(rules)
    assert isinstance(result, DecayPolicy)
    assert result.decay_window.total_seconds() == expected_seconds
    assert result.decay_action == expected_action


@pytest.mark.parametrize(
    ("rules", "reason"),
    [
        ({}, "invalid_team_policy_decay"),
        ({"decay": None}, "invalid_team_policy_decay"),
        (
            {"decay": {"decay_window_seconds": 60, "dormancy": True}},
            "unsupported_team_policy_decay_key",
        ),
        ({"decay": {}}, "invalid_team_policy_decay_window"),
        (
            {"decay": {"decay_window_seconds": 0}},
            "invalid_team_policy_decay_window",
        ),
        (
            {"decay": {"decay_window_seconds": -1}},
            "invalid_team_policy_decay_window",
        ),
        (
            {"decay": {"decay_window_seconds": True}},
            "invalid_team_policy_decay_window",
        ),
        (
            {"decay": {"decay_window_seconds": "60"}},
            "invalid_team_policy_decay_window",
        ),
        (
            {"decay": {"decay_window_seconds": float("nan")}},
            "invalid_team_policy_decay_window",
        ),
        (
            {"decay": {"decay_window_seconds": float("inf")}},
            "invalid_team_policy_decay_window",
        ),
        (
            {
                "decay": {
                    "decay_window_seconds": 60,
                    "decay_action": "dormant_when_low",
                }
            },
            "unsupported_team_policy_decay_action",
        ),
    ],
)
def test_decay_policy_fails_closed(rules: dict[str, object], reason: str) -> None:
    with pytest.raises(InvalidPolicyError) as error:
        decay_policy(rules)
    assert str(error.value) == reason


def test_decay_policy_does_not_change_existing_policy_helpers() -> None:
    assert daily_task_quota({}) is None
    assert knowledge_item_review_interval_days({}, 1) is None


def test_0026_migration_roundtrips_from_0025(
    database_engine: Engine,
) -> None:
    _migrate(
        database_engine,
        "downgrade",
        "0025_rw4_3_canonical_hash_and_receipt_index",
    )
    _migrate(database_engine, "upgrade", "0026_rw5_decay_schema")
    _migrate(
        database_engine,
        "downgrade",
        "0025_rw4_3_canonical_hash_and_receipt_index",
    )
    _migrate(database_engine, "upgrade", "0026_rw5_decay_schema")

    with database_engine.connect() as connection:
        assert connection.scalar(
            text("SELECT version_num FROM public.alembic_version")
        ) == "0026_rw5_decay_schema"
        constraints = set(
            connection.scalars(
                text(
                    """
                    SELECT constraint_row.conname
                    FROM pg_catalog.pg_constraint AS constraint_row
                    JOIN pg_catalog.pg_class AS relation
                      ON relation.oid = constraint_row.conrelid
                    JOIN pg_catalog.pg_namespace AS namespace
                      ON namespace.oid = relation.relnamespace
                    WHERE namespace.nspname = 'public'
                      AND relation.relname IN (
                          'decay_epochs', 'decay_epoch_baselines', 'decay_events',
                          'evidence_links', 'confidence_changes'
                      )
                    """
                )
            )
        )
        expected_constraints = {
            "uq_confidence_changes_id_hypothesis_team",
            "fk_decay_epoch_baselines_confidence_change",
            "fk_decay_epoch_baselines_evidence_link",
            "ck_evidence_links_revision_metadata",
            "ck_confidence_changes_revision_metadata",
            "ck_confidence_changes_decay_fields",
            "ck_decay_epochs_genesis_or_successor",
            "ck_decay_epochs_initial_clock",
            "ck_decay_events_type",
            "ck_decay_events_epoch_required",
        }
        assert expected_constraints <= constraints

        indexes = set(
            connection.scalars(
                text(
                    "SELECT indexname FROM pg_catalog.pg_indexes "
                    "WHERE schemaname = 'public'"
                )
            )
        )
        assert {
            "uq_decay_epochs_genesis_team",
            "uq_decay_epochs_active_team",
            "uq_decay_epochs_successor_transition",
            "uq_confidence_changes_hyp_rev_ordinal",
            "uq_confidence_changes_hyp_ordinal",
            "uq_confidence_changes_decay_step",
            "ix_evidence_links_team_epoch_hyp_rev",
            "ix_decay_events_team_type_created",
        } <= indexes

        triggers = set(
            connection.scalars(
                text(
                    """
                    SELECT trigger_row.tgname
                    FROM pg_catalog.pg_trigger AS trigger_row
                    JOIN pg_catalog.pg_class AS relation
                      ON relation.oid = trigger_row.tgrelid
                    JOIN pg_catalog.pg_namespace AS namespace
                      ON namespace.oid = relation.relnamespace
                    WHERE namespace.nspname = 'public'
                      AND NOT trigger_row.tgisinternal
                      AND relation.relname IN (
                          'decay_epochs',
                          'decay_epoch_baselines',
                          'decay_events',
                          'evidence_links',
                          'confidence_changes'
                      )
                    """
                )
            )
        )
        assert {
            "trg_decay_epochs_guard",
            "trg_decay_epochs_immutable",
            "trg_decay_epochs_no_truncate",
            "trg_decay_epoch_baselines_immutable",
            "trg_decay_epoch_baselines_no_truncate",
            "trg_decay_events_immutable",
            "trg_decay_events_no_truncate",
            "guard_rw5_evidence_link_insert",
            "trg_evidence_links_rw5_immutable",
            "trg_evidence_links_rw5_no_truncate",
            "guard_rw5_confidence_change_insert",
            "trg_confidence_changes_rw5_immutable",
            "trg_confidence_changes_rw5_no_truncate",
        } <= triggers


def test_decay_epoch_clock_and_lifecycle_guards(
    session_factory: sessionmaker[Session],
) -> None:
    team_id, policy_id = uuid4(), uuid4()
    now = datetime.now(timezone.utc)
    with session_factory.begin() as session:
        session.add(Team(id=team_id, domain="rw5_epoch_guard", status="active"))
        session.flush()
        session.add(
            TeamPolicy(id=policy_id, team_id=team_id, version=1, rules={})
        )
        session.flush()
        epoch = _create_epoch(
            session,
            team_id=team_id,
            policy_version=1,
            ordinal=1,
            predecessor=None,
            transition_kind="genesis",
            transition_key="rw5-epoch-guard-genesis",
            now=now,
        )
        epoch_id = epoch.id

    _assert_sqlstate(
        session_factory,
        "UPDATE public.decay_epochs SET origin_at = :value WHERE id = :id",
        {"value": now + timedelta(seconds=1), "id": epoch_id},
        "55000",
    )
    _assert_sqlstate(
        session_factory,
        "UPDATE public.decay_epochs SET policy_version = 2 WHERE id = :id",
        {"id": epoch_id},
        "55000",
    )
    _assert_sqlstate(
        session_factory,
        "UPDATE public.decay_epochs SET last_clock_at = :value WHERE id = :id",
        {"value": now - timedelta(seconds=1), "id": epoch_id},
        "55000",
    )

    with session_factory.begin() as session:
        session.execute(
            text(
                "UPDATE public.decay_epochs "
                "SET last_clock_at = :value WHERE id = :id"
            ),
            {"value": now + timedelta(seconds=30), "id": epoch_id},
        )
        session.execute(
            text(
                "UPDATE public.decay_epochs "
                "SET last_clock_at = :value, clock_rebase_generation = 1 "
                "WHERE id = :id"
            ),
            {"value": now - timedelta(seconds=30), "id": epoch_id},
        )
        session.execute(
            text("UPDATE public.decay_epochs SET status = 'superseded' WHERE id = :id"),
            {"id": epoch_id},
        )
        successor = _create_epoch(
            session,
            team_id=team_id,
            policy_version=1,
            ordinal=2,
            predecessor=epoch_id,
            transition_kind="policy_change",
            transition_key="rw5-epoch-guard-successor",
            now=now + timedelta(seconds=60),
        )
        successor_id = successor.id

    _assert_sqlstate(
        session_factory,
        "UPDATE public.decay_epochs SET last_clock_at = :value WHERE id = :id",
        {"value": now + timedelta(seconds=120), "id": epoch_id},
        "55000",
    )
    _assert_sqlstate(
        session_factory,
        "INSERT INTO public.decay_epochs "
        "(id, team_id, epoch_ordinal, predecessor_epoch_id, transition_kind, "
        "transition_key, policy_version, algorithm_version, baseline_team_revision, "
        "origin_at, last_clock_at, clock_rebase_generation, status, "
        "created_by_actor, created_at) "
        "SELECT :id, team_id, 1, NULL, 'genesis', 'rw5-epoch-guard-duplicate', "
        "1, 'rw5-decay-v1', 0, :now, :now, 0, 'active', 'operator:test', :now "
        "FROM public.decay_epochs WHERE id = :successor",
        {
            "id": uuid4(),
            "now": now,
            "successor": successor_id,
        },
        "23505",
    )


def test_epoch_history_tables_and_tracked_rows_are_immutable(
    session_factory: sessionmaker[Session],
    decay_writer_context: DecayWriterContext,
) -> None:
    context = decay_writer_context
    baseline_id, decay_event_id, task_id = uuid4(), uuid4(), uuid4()
    active_link_id, confidence_change_id = uuid4(), uuid4()
    accepted_at = datetime.now(timezone.utc)
    with session_factory.begin() as session:
        team = session.get(Team, context.team_id)
        assert team is not None
        team.world_memory_revision = 1
        session.flush()
        session.add(
            Task(
                id=task_id,
                team_id=context.team_id,
                task_type="operator_update",
                status="running",
                attempt_count=1,
                policy_version=1,
                allowed_writes=["ConfidenceChange"],
                budget={"max_tool_calls": 0, "max_cost_usd": 0.0},
                max_attempts=3,
            )
        )
        session.flush()
        session.add(
            DecayEpochBaseline(
                id=baseline_id,
                team_id=context.team_id,
                epoch_id=context.epoch_id,
                hypothesis_id=context.hypothesis_id,
                baseline_confidence="low",
                baseline_team_revision=0,
                baseline_at=accepted_at,
                anchor_kind="epoch_baseline",
                anchor_id=baseline_id,
                last_included_evidence_link_id=None,
                last_included_confidence_change_id=None,
                created_at=accepted_at,
            )
        )
        session.add(
            DecayEvent(
                id=decay_event_id,
                team_id=context.team_id,
                epoch_id=context.epoch_id,
                type="decay_epoch_created",
                payload={"epoch_id": str(context.epoch_id)},
                created_at=accepted_at,
            )
        )
        session.add(
            EvidenceLink(
                id=active_link_id,
                team_id=context.team_id,
                subject_kind="hypothesis",
                evaluation_id=None,
                hypothesis_id=context.hypothesis_id,
                originating_task_id=context.source_task_id,
                source_kind="signal",
                outcome_id=None,
                signal_id=context.signal_id,
                snapshot_ref=context.snapshot_ref,
                snapshot_hash=context.snapshot_hash,
                stance="supports",
                quote_text=None,
                quote_start=None,
                quote_end=None,
                reference_key="rw5-active-epoch-link",
                created_at=accepted_at,
                team_revision=1,
                epoch_id=context.epoch_id,
                accepted_at=accepted_at,
            )
        )
        session.flush()
        session.add(
            ConfidenceChange(
                id=confidence_change_id,
                team_id=context.team_id,
                hypothesis_id=context.hypothesis_id,
                from_confidence="low",
                to_confidence="moderate",
                cause_kind="evidence",
                evidence_link_id=active_link_id,
                created_by_task_id=task_id,
                idempotency_key="rw5-immutable-confidence",
                created_at=accepted_at,
                team_revision=1,
                epoch_id=context.epoch_id,
                accepted_at=accepted_at,
                transition_ordinal=1,
            )
        )

    _assert_sqlstate(
        session_factory,
        "UPDATE public.decay_epoch_baselines "
        "SET baseline_confidence = 'high' WHERE id = :id",
        {"id": baseline_id},
        "55000",
    )
    _assert_sqlstate(
        session_factory,
        "DELETE FROM public.decay_events WHERE id = :id",
        {"id": decay_event_id},
        "55000",
    )
    _assert_sqlstate(
        session_factory,
        "UPDATE public.evidence_links SET stance = 'challenges' WHERE id = :id",
        {"id": active_link_id},
        "55000",
    )
    _assert_sqlstate(
        session_factory,
        "DELETE FROM public.evidence_links WHERE id = :id",
        {"id": active_link_id},
        "55000",
    )
    _assert_sqlstate(
        session_factory,
        "UPDATE public.confidence_changes SET to_confidence = 'high' WHERE id = :id",
        {"id": confidence_change_id},
        "55000",
    )
    _assert_sqlstate(
        session_factory,
        "DELETE FROM public.confidence_changes WHERE id = :id",
        {"id": confidence_change_id},
        "55000",
    )
    _assert_sqlstate(
        session_factory,
        "DELETE FROM public.decay_epoch_baselines WHERE id = :id",
        {"id": baseline_id},
        "55000",
    )
    _assert_sqlstate(
        session_factory,
        "UPDATE public.decay_events SET type = 'decay_epoch_clock_rebased' "
        "WHERE id = :id",
        {"id": decay_event_id},
        "55000",
    )
    for table in (
        "decay_epochs",
        "decay_epoch_baselines",
        "decay_events",
        "evidence_links",
        "confidence_changes",
    ):
        _assert_sqlstate(
            session_factory,
            f"TRUNCATE public.{table} CASCADE",
            {},
            "55000",
        )
    _assert_sqlstate(session_factory, "TRUNCATE public.teams", {}, "0A000")


def test_active_epoch_evidence_and_confidence_guards_reject_stale_metadata(
    session_factory: sessionmaker[Session],
    decay_writer_context: DecayWriterContext,
) -> None:
    context = decay_writer_context
    accepted_at = datetime.now(timezone.utc)
    valid_link_id = uuid4()
    valid_change_id = uuid4()
    with session_factory.begin() as session:
        team = session.get(Team, context.team_id)
        assert team is not None
        team.world_memory_revision = 1
        session.flush()
        session.add(
            EvidenceLink(
                id=valid_link_id,
                team_id=context.team_id,
                subject_kind="hypothesis",
                evaluation_id=None,
                hypothesis_id=context.hypothesis_id,
                originating_task_id=context.source_task_id,
                source_kind="signal",
                outcome_id=None,
                signal_id=context.signal_id,
                snapshot_ref=context.snapshot_ref,
                snapshot_hash=context.snapshot_hash,
                stance="supports",
                quote_text=None,
                quote_start=None,
                quote_end=None,
                reference_key="rw5-valid-active-link",
                created_at=accepted_at,
                team_revision=1,
                epoch_id=context.epoch_id,
                accepted_at=accepted_at,
            )
        )
        session.flush()
        session.add(
            ConfidenceChange(
                id=valid_change_id,
                team_id=context.team_id,
                hypothesis_id=context.hypothesis_id,
                from_confidence="low",
                to_confidence="moderate",
                cause_kind="evidence",
                evidence_link_id=valid_link_id,
                created_by_task_id=context.source_task_id,
                idempotency_key="rw5-valid-active-change",
                created_at=accepted_at,
                team_revision=1,
                epoch_id=context.epoch_id,
                accepted_at=accepted_at,
                transition_ordinal=1,
            )
        )
        hypothesis_created_event_id = uuid4()
        session.add(
            Event(
                id=hypothesis_created_event_id,
                task_id=context.source_task_id,
                type="hypothesis_created",
                payload={
                    "hypothesis_id": str(context.hypothesis_id),
                    "team_id": str(context.team_id),
                    "epoch_id": str(context.epoch_id),
                },
                created_at=accepted_at,
            )
        )
        session.flush()
        session.add(
            ConfidenceChange(
                id=uuid4(),
                team_id=context.team_id,
                hypothesis_id=context.hypothesis_id,
                from_confidence="moderate",
                to_confidence="high",
                cause_kind="decay",
                evidence_link_id=None,
                created_by_task_id=context.source_task_id,
                idempotency_key="rw5-valid-hypothesis-created-anchor",
                created_at=accepted_at,
                team_revision=1,
                epoch_id=context.epoch_id,
                accepted_at=accepted_at,
                transition_ordinal=2,
                policy_version=1,
                algorithm_version="rw5-decay-v1",
                anchor_kind="hypothesis_created_event",
                anchor_id=hypothesis_created_event_id,
                window_ordinal=1,
            )
        )
        session.flush()

    _assert_sqlstate(
        session_factory,
        """
        INSERT INTO public.confidence_changes (
            id, team_id, hypothesis_id, from_confidence, to_confidence,
            cause_kind, evidence_link_id, created_by_task_id, idempotency_key,
            created_at, team_revision, epoch_id, accepted_at, transition_ordinal,
            policy_version, algorithm_version, anchor_kind, anchor_id, window_ordinal
        ) VALUES (
            :id, :team_id, :hypothesis_id, 'high', 'moderate',
            'decay', NULL, :task_id, 'rw5-mismatched-hypothesis-created-anchor',
            :created_at, 1, :epoch_id, :accepted_at, 3, 1, 'rw5-decay-v1',
            'hypothesis_created_event', :anchor_id, 1
        )
        """,
        {
            "id": uuid4(),
            "team_id": context.team_id,
            "hypothesis_id": context.hypothesis_id,
            "task_id": context.source_task_id,
            "created_at": accepted_at,
            "epoch_id": context.epoch_id,
            "accepted_at": accepted_at,
            "anchor_id": uuid4(),
        },
        "23514",
    )

    stale_link_id = uuid4()
    _assert_sqlstate(
        session_factory,
        """
        INSERT INTO public.evidence_links (
            id, team_id, subject_kind, evaluation_id, hypothesis_id,
            originating_task_id, source_kind, outcome_id, signal_id,
            snapshot_ref, snapshot_hash, stance, quote_text, quote_start,
            quote_end, reference_key, created_at, team_revision, epoch_id,
            accepted_at
        ) VALUES (
            :id, :team_id, 'hypothesis', NULL, :hypothesis_id,
            :task_id, 'signal', NULL, :signal_id, :snapshot_ref, :snapshot_hash,
            'supports', NULL, NULL, NULL, 'rw5-stale-link', :created_at,
            0, NULL, NULL
        )
        """,
        {
            "id": stale_link_id,
            "team_id": context.team_id,
            "hypothesis_id": context.hypothesis_id,
            "task_id": context.source_task_id,
            "signal_id": context.signal_id,
            "snapshot_ref": context.snapshot_ref,
            "snapshot_hash": context.snapshot_hash,
            "created_at": accepted_at,
        },
        "23514",
    )
    _assert_sqlstate(
        session_factory,
        """
        INSERT INTO public.evidence_links (
            id, team_id, subject_kind, evaluation_id, hypothesis_id,
            originating_task_id, source_kind, outcome_id, signal_id,
            snapshot_ref, snapshot_hash, stance, quote_text, quote_start,
            quote_end, reference_key, created_at, team_revision, epoch_id,
            accepted_at
        ) VALUES (
            :id, :team_id, 'hypothesis', NULL, :hypothesis_id,
            :task_id, 'signal', NULL, :signal_id, :snapshot_ref, :snapshot_hash,
            'supports', NULL, NULL, NULL, 'rw5-stale-revision-link', :created_at,
            0, :epoch_id, :accepted_at
        )
        """,
        {
            "id": uuid4(),
            "team_id": context.team_id,
            "hypothesis_id": context.hypothesis_id,
            "task_id": context.source_task_id,
            "signal_id": context.signal_id,
            "snapshot_ref": context.snapshot_ref,
            "snapshot_hash": context.snapshot_hash,
            "created_at": accepted_at,
            "epoch_id": context.epoch_id,
            "accepted_at": accepted_at,
        },
        "23514",
    )
    _assert_sqlstate(
        session_factory,
        """
        INSERT INTO public.confidence_changes (
            id, team_id, hypothesis_id, from_confidence, to_confidence,
            cause_kind, evidence_link_id, created_by_task_id, idempotency_key,
            created_at, team_revision, epoch_id, accepted_at, transition_ordinal
        ) VALUES (
            :id, :team_id, :hypothesis_id, 'moderate', 'high',
            'evidence', :link_id, :task_id, 'rw5-stale-confidence',
            :created_at, 0, NULL, NULL, 2
        )
        """,
        {
            "id": uuid4(),
            "team_id": context.team_id,
            "hypothesis_id": context.hypothesis_id,
            "link_id": valid_link_id,
            "task_id": context.source_task_id,
            "created_at": accepted_at,
        },
        "23514",
    )
    _assert_sqlstate(
        session_factory,
        """
        INSERT INTO public.confidence_changes (
            id, team_id, hypothesis_id, from_confidence, to_confidence,
            cause_kind, evidence_link_id, created_by_task_id, idempotency_key,
            created_at, team_revision, epoch_id, accepted_at, transition_ordinal
        ) VALUES (
            :id, :team_id, :hypothesis_id, 'low', 'high',
            'evidence', :link_id, :task_id, 'rw5-gapped-confidence',
            :created_at, 1, :epoch_id, :accepted_at, 4
        )
        """,
        {
            "id": uuid4(),
            "team_id": context.team_id,
            "hypothesis_id": context.hypothesis_id,
            "link_id": valid_link_id,
            "task_id": context.source_task_id,
            "created_at": accepted_at,
            "epoch_id": context.epoch_id,
            "accepted_at": accepted_at,
        },
        "23514",
    )
    _assert_sqlstate(
        session_factory,
        """
        INSERT INTO public.confidence_changes (
            id, team_id, hypothesis_id, from_confidence, to_confidence,
            cause_kind, evidence_link_id, created_by_task_id, idempotency_key,
            created_at, team_revision, epoch_id, accepted_at, transition_ordinal
        ) VALUES (
            :id, :team_id, :hypothesis_id, 'low', 'high',
            'evidence', :link_id, :task_id, 'rw5-broken-confidence-chain',
            :created_at, 1, :epoch_id, :accepted_at, 3
        )
        """,
        {
            "id": uuid4(),
            "team_id": context.team_id,
            "hypothesis_id": context.hypothesis_id,
            "link_id": valid_link_id,
            "task_id": context.source_task_id,
            "created_at": accepted_at,
            "epoch_id": context.epoch_id,
            "accepted_at": accepted_at,
        },
        "23514",
    )


def test_pre_epoch_teams_allow_legacy_metadata_and_reject_partial_metadata(
    session_factory: sessionmaker[Session],
) -> None:
    team_id, policy_id, thread_id, task_id, signal_id, hypothesis_id = (
        uuid4() for _ in range(6)
    )
    link_id = uuid4()
    confidence_change_id = uuid4()
    now = datetime.now(timezone.utc)
    with session_factory.begin() as session:
        session.add(Team(id=team_id, domain="rw5_pre_epoch", status="active"))
        session.flush()
        session.add(
            TeamPolicy(id=policy_id, team_id=team_id, version=1, rules={})
        )
        session.flush()
        session.add(
            Thread(
                id=thread_id,
                team_id=team_id,
                domain="rw5_pre_epoch",
                title="Legacy",
                status="active",
            )
        )
        session.add(
            Task(
                id=task_id,
                team_id=team_id,
                task_type="ingest_source",
                status="done",
                attempt_count=1,
                policy_version=1,
                allowed_writes=["Signal"],
                budget={"max_tool_calls": 0, "max_cost_usd": 0.0},
                completed_at=now,
                max_attempts=3,
            )
        )
        session.flush()
        session.add(
            Signal(
                id=signal_id,
                domain="rw5_pre_epoch",
                source_type="fixture",
                origin_url=f"https://example.test/pre-epoch/{signal_id}",
                fetched_at=now,
                content_hash="sha256:" + "a" * 64,
                snapshot_ref="snap://sha256/" + "a" * 64,
            )
        )
        session.add(
            Hypothesis(
                id=hypothesis_id,
                team_id=team_id,
                thread_id=thread_id,
                statement="Pre-epoch hypothesis.",
                status="active",
                confidence="low",
                created_at=now,
                last_touched_at=now,
            )
        )
        session.flush()
        session.add(
            EvidenceLink(
                id=link_id,
                team_id=team_id,
                subject_kind="hypothesis",
                evaluation_id=None,
                hypothesis_id=hypothesis_id,
                originating_task_id=task_id,
                source_kind="signal",
                outcome_id=None,
                signal_id=signal_id,
                snapshot_ref="snap://sha256/" + "a" * 64,
                snapshot_hash="sha256:" + "a" * 64,
                stance="supports",
                quote_text=None,
                quote_start=None,
                quote_end=None,
                reference_key="rw5-pre-epoch-valid",
                created_at=now,
                team_revision=0,
                epoch_id=None,
                accepted_at=None,
            )
        )
        session.flush()
        session.add(
            ConfidenceChange(
                id=confidence_change_id,
                team_id=team_id,
                hypothesis_id=hypothesis_id,
                from_confidence="low",
                to_confidence="moderate",
                cause_kind="evidence",
                evidence_link_id=link_id,
                created_by_task_id=task_id,
                idempotency_key="rw5-pre-epoch-confidence",
                created_at=now,
                team_revision=0,
                epoch_id=None,
                accepted_at=None,
                transition_ordinal=None,
            )
        )

    _assert_sqlstate(
        session_factory,
        """
        INSERT INTO public.evidence_links (
            id, team_id, subject_kind, evaluation_id, hypothesis_id,
            originating_task_id, source_kind, outcome_id, signal_id,
            snapshot_ref, snapshot_hash, stance, reference_key, created_at,
            team_revision, epoch_id, accepted_at
        ) VALUES (
            :id, :team_id, 'hypothesis', NULL, :hypothesis_id,
            :task_id, 'signal', NULL, :signal_id, :snapshot_ref, :snapshot_hash,
            'supports', 'rw5-pre-epoch-partial', :created_at, 1, NULL, NULL
        )
        """,
        {
            "id": uuid4(),
            "team_id": team_id,
            "hypothesis_id": hypothesis_id,
            "task_id": task_id,
            "signal_id": signal_id,
            "snapshot_ref": "snap://sha256/" + "a" * 64,
            "snapshot_hash": "sha256:" + "a" * 64,
            "created_at": now,
        },
        "23514",
    )

    _assert_sqlstate(
        session_factory,
        "UPDATE public.evidence_links SET stance = 'challenges' WHERE id = :id",
        {"id": link_id},
        "55000",
    )
    _assert_sqlstate(
        session_factory,
        "UPDATE public.confidence_changes SET to_confidence = 'high' WHERE id = :id",
        {"id": confidence_change_id},
        "55000",
    )
    with session_factory.begin() as session:
        assert session.execute(
            text("DELETE FROM public.confidence_changes WHERE id = :id"),
            {"id": confidence_change_id},
        ).rowcount == 1
        assert session.execute(
            text("DELETE FROM public.evidence_links WHERE id = :id"),
            {"id": link_id},
        ).rowcount == 1


def test_evaluation_subject_rejects_decay_metadata(
    session_factory: sessionmaker[Session],
) -> None:
    team_id, policy_id, task_id, outcome_id, evaluation_id = (
        uuid4() for _ in range(5)
    )
    now = datetime.now(timezone.utc)
    content_hash = "sha256:" + "c" * 64
    snapshot_ref = "snap://sha256/" + "c" * 64
    with session_factory.begin() as session:
        session.add(Team(id=team_id, domain="rw5_evaluation", status="active"))
        session.flush()
        session.add(TeamPolicy(id=policy_id, team_id=team_id, version=1, rules={}))
        session.flush()
        session.add(
            Task(
                id=task_id,
                team_id=team_id,
                task_type="evaluate_outcome",
                status="done",
                attempt_count=1,
                policy_version=1,
                objective_id=None,
                plan_id=None,
                plan_action_id=None,
                allowed_writes=["Evaluation", "EvidenceLink"],
                budget={"max_tool_calls": 0, "max_cost_usd": 0.0},
                completed_at=now,
                max_attempts=3,
            )
        )
        session.flush()
        session.add(
            Outcome(
                id=outcome_id,
                team_id=team_id,
                subject_kind="task",
                subject_id=task_id,
                outcome_type="task_execution",
                expected=None,
                observation_snapshot_ref=snapshot_ref,
                observation_hash=content_hash,
                observed_at=now,
                recorded_by_task_id=task_id,
            )
        )
        session.flush()
        session.add(
            Evaluation(
                id=evaluation_id,
                team_id=team_id,
                outcome_id=outcome_id,
                conclusion="worked",
                findings={},
                evaluator_kind="rule",
                evaluator_identity="rw5-test",
                evaluator_revision="1",
                status="proposed",
                idempotency_key="rw5-evaluation-decay-metadata",
                proposal_hash=content_hash,
                created_by_task_id=task_id,
            )
        )

    with pytest.raises(DBAPIError) as error:
        with session_factory.begin() as session:
            session.add(
                EvidenceLink(
                    id=uuid4(),
                    team_id=team_id,
                    subject_kind="evaluation",
                    evaluation_id=evaluation_id,
                    hypothesis_id=None,
                    originating_task_id=task_id,
                    source_kind="outcome",
                    outcome_id=outcome_id,
                    signal_id=None,
                    snapshot_ref=None,
                    snapshot_hash=None,
                    stance="mentions",
                    quote_text=None,
                    quote_start=None,
                    quote_end=None,
                    reference_key="rw5-evaluation-decay-metadata-invalid",
                    created_at=now,
                    team_revision=1,
                    epoch_id=None,
                    accepted_at=None,
                )
            )
            session.flush()
    assert getattr(error.value.orig, "sqlstate", None) == "23514"


def test_world_memory_operator_writer_stamps_epoch_and_replay_is_noop(
    session_factory: sessionmaker[Session],
    snapshot_store: SnapshotStore,
    decay_writer_context: DecayWriterContext,
) -> None:
    context = decay_writer_context
    task_id, operator_id = _make_operator_task(
        session_factory, context, _writer_proposals(context)
    )
    service = WorldMemoryCommitService(session_factory, snapshot_store)
    result = service.commit(task_id, 1, operator_id)
    assert result.status == "committed"
    assert result.committed_count == 4

    with session_factory() as session:
        team = session.get(Team, context.team_id)
        assert team is not None and team.world_memory_revision == 1
        created_hypothesis = session.scalar(
            select(Hypothesis).where(
                Hypothesis.team_id == context.team_id,
                Hypothesis.id != context.hypothesis_id,
            )
        )
        assert created_hypothesis is not None
        created_event = session.scalar(
            select(Event).where(
                Event.task_id == task_id,
                Event.type == "hypothesis_created",
            )
        )
        new_link = session.scalar(
            select(EvidenceLink).where(
                EvidenceLink.originating_task_id == task_id
            )
        )
        changes = list(
            session.scalars(
                select(ConfidenceChange)
                .where(ConfidenceChange.created_by_task_id == task_id)
                .order_by(ConfidenceChange.transition_ordinal)
            )
        )
        evidence_event = session.scalar(
            select(Event).where(
                Event.task_id == task_id,
                Event.type == "evidence_link_added",
            )
        )
        confidence_events = list(
            session.scalars(
                select(Event).where(
                    Event.task_id == task_id,
                    Event.type == "confidence_changed",
                )
            )
        )
        marker = session.scalar(
            select(Event).where(
                Event.task_id == task_id,
                Event.type == "operator_update_committed",
            )
        )
        assert created_event is not None
        assert new_link is not None
        assert evidence_event is not None
        assert len(changes) == 2
        assert [change.transition_ordinal for change in changes] == [1, 2]
        assert len(confidence_events) == 2
        assert marker is not None

        accepted_at = new_link.accepted_at
        assert accepted_at is not None
        assert new_link.created_at == accepted_at
        assert new_link.team_revision == 1
        assert new_link.epoch_id == context.epoch_id
        assert created_hypothesis.created_at == accepted_at
        assert created_hypothesis.last_touched_at == accepted_at
        assert created_event.created_at == accepted_at
        assert created_event.payload["team_revision"] == 1
        assert created_event.payload["epoch_id"] == str(context.epoch_id)
        assert created_event.payload["epoch_ordinal"] == 1
        assert created_event.payload["accepted_at"] == _timestamp(accepted_at)
        assert evidence_event.created_at == accepted_at
        assert evidence_event.payload["team_revision"] == 1
        assert evidence_event.payload["epoch_id"] == str(context.epoch_id)
        assert evidence_event.payload["accepted_at"] == _timestamp(accepted_at)
        assert marker.created_at == accepted_at
        confidence_events_by_change = {
            UUID(event.payload["confidence_change_id"]): event
            for event in confidence_events
        }
        assert set(confidence_events_by_change) == {
            change.id for change in changes
        }
        for change in changes:
            event = confidence_events_by_change[change.id]
            assert change.team_revision == 1
            assert change.epoch_id == context.epoch_id
            assert change.accepted_at == accepted_at
            assert change.created_at == accepted_at
            assert event.created_at == accepted_at
            assert event.payload["team_revision"] == 1
            assert event.payload["epoch_id"] == str(context.epoch_id)
            assert event.payload["accepted_at"] == _timestamp(accepted_at)

    replay = service.commit(task_id, 1, operator_id)
    assert replay.status == "committed"
    with session_factory() as session:
        assert session.scalar(
            select(Team.world_memory_revision).where(Team.id == context.team_id)
        ) == 1
        assert session.scalar(
            select(func.count(ConfidenceChange.id)).where(
                ConfidenceChange.created_by_task_id == task_id
            )
        ) == 2
        assert session.scalar(
            select(func.count(Event.id)).where(
                Event.task_id == task_id,
                Event.type == "operator_update_committed",
            )
        ) == 1


def test_world_memory_rejected_and_rolled_back_paths_do_not_allocate_revision(
    session_factory: sessionmaker[Session],
    snapshot_store: SnapshotStore,
    decay_writer_context: DecayWriterContext,
) -> None:
    context = decay_writer_context
    rejected_task_id, rejected_operator_id = _make_operator_task(
        session_factory,
        context,
        [
            ConfidenceChangeProposal(
                kind="confidence_change",
                key="rw5-noop-confidence",
                hypothesis_id=context.hypothesis_id,
                evidence_link_id=context.evidence_link_ids[0],
                to_confidence="low",
            )
        ],
    )
    rejected = WorldMemoryCommitService(session_factory, snapshot_store).commit(
        rejected_task_id, 1, rejected_operator_id
    )
    assert rejected.status == "rejected"

    rollback_hypothesis_id = uuid4()
    rollback_task_id, rollback_operator_id = _make_operator_task(
        session_factory,
        context,
        [
            HypothesisCreateProposal(
                kind="hypothesis_create",
                key="rw5-rollback-hypothesis",
                hypothesis_id=rollback_hypothesis_id,
                statement="This row must roll back with the Team revision.",
            )
        ],
    )
    class _RollbackRequested(Exception):
        pass

    with pytest.raises(_RollbackRequested):
        with session_factory.begin() as session:
            locked_task = CanonicalLockCoordinator(session).lock_task(
                rollback_task_id
            )
            WorldMemoryCommitService(
                session_factory, snapshot_store
            ).commit(
                rollback_task_id,
                1,
                rollback_operator_id,
                session=session,
                locked_task=locked_task,
            )
            raise _RollbackRequested()

    with session_factory() as session:
        assert session.scalar(
            select(Team.world_memory_revision).where(Team.id == context.team_id)
        ) == 0
        assert session.get(Hypothesis, rollback_hypothesis_id) is None
        assert session.scalar(
            select(func.count(ConfidenceChange.id)).where(
                ConfidenceChange.created_by_task_id.in_(
                    (rejected_task_id, rollback_task_id)
                )
            )
        ) == 0


def test_update_thread_commit_model_and_in_session_routes_stamp_active_epoch(
    session_factory: sessionmaker[Session],
    snapshot_store: SnapshotStore,
    decay_writer_context: DecayWriterContext,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    context = decay_writer_context
    envelopes: dict[UUID, ModelUpdateThreadEnvelope] = {}
    commit_contexts: dict[UUID, Any] = {}

    def prepare_task() -> tuple[UUID, ModelUpdateThreadEnvelope, object]:
        task_id = uuid4()
        proposal = HypothesisCreateProposal(
            kind="hypothesis_create",
            key=f"rw5-model-create-{task_id}",
            hypothesis_id=uuid4(),
            statement="Model-worker hypothesis committed under the active epoch.",
        )
        envelope = ModelUpdateThreadEnvelope(
            task_id=task_id,
            team_id=context.team_id,
            thread_id=context.thread_id,
            attempt=1,
            policy_version=1,
            request_event_id=uuid4(),
            receipt_event_id=uuid4(),
            proposal_event_id=uuid4(),
            charge_id=uuid4(),
            context_event_id=uuid4(),
            context_snapshot_ref="snap://rw5/model-context",
            context_content_hash="sha256:" + "a" * 64,
            proposal_fingerprint="sha256:" + "b" * 64,
            proposals=(proposal,),
        )
        commit_context = world_memory_module._ProposalCommitContext(
            thread_id=context.thread_id,
            proposals=(proposal,),
            request_fingerprint=envelope.proposal_fingerprint,
            model_envelope=envelope,
        )
        with session_factory.begin() as session:
            session.add(
                Task(
                    id=task_id,
                    team_id=context.team_id,
                    task_type="update_thread",
                    status="running",
                    attempt_count=1,
                    policy_version=1,
                    objective_id=None,
                    plan_id=None,
                    plan_action_id=None,
                    allowed_writes=["EvidenceLink", "Hypothesis", "ConfidenceChange"],
                    budget={"max_tool_calls": 0, "max_cost_usd": 0.0},
                    completed_at=None,
                    max_attempts=3,
                )
            )
        envelopes[task_id] = envelope
        commit_contexts[task_id] = commit_context
        return task_id, envelope, commit_context

    task_id_one, _, _ = prepare_task()
    task_id_two, envelope_two, _ = prepare_task()

    monkeypatch.setattr(
        world_memory_module,
        "load_model_update_thread_envelope",
        lambda _session, task, _attempt, _store: envelopes[task.id],
    )
    monkeypatch.setattr(
        world_memory_module,
        "validate_model_update_thread_envelope",
        lambda _session, task, _attempt, _envelope, _store: commit_contexts[
            task.id
        ],
    )
    monkeypatch.setattr(
        WorldMemoryCommitService,
        "_existing_model_result",
        lambda *_args, **_kwargs: None,
    )

    service = WorldMemoryCommitService(session_factory, snapshot_store)
    first = service.commit_model(task_id_one, 1)
    assert first.status == "committed"

    with session_factory.begin() as session:
        locked_task = CanonicalLockCoordinator(session).lock_task(task_id_two)
        second = service.commit_model_in_session(
            session, locked_task, 1, envelope_two
        )
    assert second.status == "committed"

    monkeypatch.setattr(
        update_thread_module,
        "validate_update_thread_task_request",
        lambda _session, _task: None,
    )
    monkeypatch.setattr(
        update_thread_module,
        "load_pinned_policy",
        lambda _session, _team_id, _version: None,
    )
    monkeypatch.setattr(
        world_memory_module,
        "validate_model_update_thread_marker",
        lambda _session, _task, _envelope, _marker, _store: first,
    )
    with session_factory.begin() as session:
        replay_task = session.get(Task, task_id_one)
        assert replay_task is not None
        replay_observation = service.resume_update_thread_in_session(
            session,
            replay_task,
            1,
            recovery_at=datetime.now(timezone.utc),
        )
    assert replay_observation is not None
    assert replay_observation.result_category == "success_update_thread_committed"

    with session_factory() as session:
        assert session.scalar(
            select(Team.world_memory_revision).where(Team.id == context.team_id)
        ) == 2
        created_events = list(
            session.scalars(
                select(Event)
                .where(
                    Event.task_id.in_((task_id_one, task_id_two)),
                    Event.type == "hypothesis_created",
                )
                .order_by(Event.created_at)
            )
        )
        assert len(created_events) == 2
        for event in created_events:
            assert event.payload["team_revision"] in (1, 2)
            assert event.payload["epoch_id"] == str(context.epoch_id)
            assert event.payload["epoch_ordinal"] == 1
            created = session.get(
                Hypothesis, UUID(event.payload["hypothesis_id"])
            )
            assert created is not None
            assert event.created_at == created.created_at
            assert event.payload["accepted_at"] == _timestamp(created.created_at)


def test_resolve_thread_commit_uses_database_clock_with_active_epoch(
    session_factory: sessionmaker[Session],
    snapshot_store: SnapshotStore,
    decay_writer_context: DecayWriterContext,
) -> None:
    context = decay_writer_context
    request = ResolveThreadRequest(
        thread_id=context.thread_id,
        idempotency_key=uuid4(),
        reason="Close the thread under the database clock.",
    )
    operator_id = canonical_operator_identity(
        "https://host.example/identity",
        "operator-rw5-resolve",
    )
    task_id = task_id_for_request(context.team_id, request.idempotency_key)
    request_payload = build_request_event_payload(
        task_id=task_id,
        team_id=context.team_id,
        policy_version=1,
        operator_id=operator_id,
        request=request,
    )
    now = datetime.now(timezone.utc)
    with session_factory.begin() as session:
        session.add(
            Task(
                id=task_id,
                team_id=context.team_id,
                task_type="operator_update",
                status="running",
                attempt_count=1,
                policy_version=1,
                objective_id=None,
                plan_id=None,
                plan_action_id=None,
                allowed_writes=[],
                budget={"max_tool_calls": 0, "max_cost_usd": 0.0},
                completed_at=None,
                max_attempts=3,
            )
        )
        session.flush()
        session.add(
            Event(
                id=uuid4(),
                task_id=task_id,
                type="operator_update_requested",
                payload=request_payload,
                created_at=now,
            )
        )

    service = WorldMemoryCommitService(session_factory, snapshot_store)
    result = service.commit(task_id, 1, operator_id)
    assert result.status == "committed"
    assert result.resolution is not None
    with session_factory() as session:
        resolved = session.scalar(
            select(Event).where(
                Event.task_id == task_id,
                Event.type == "thread_resolved",
            )
        )
        marker = session.scalar(
            select(Event).where(
                Event.task_id == task_id,
                Event.type == "operator_update_committed",
            )
        )
        revision = session.scalar(
            select(Team.world_memory_revision).where(Team.id == context.team_id)
        )
        assert resolved is not None and marker is not None
        assert resolved.created_at.tzinfo is not None
        assert resolved.created_at == marker.created_at
        assert resolved.payload["to_status"] == "resolved"
        assert revision == 1

    service.commit(task_id, 1, operator_id)
    with session_factory() as session:
        assert session.scalar(
            select(Team.world_memory_revision).where(Team.id == context.team_id)
        ) == 1
        assert session.scalar(
            select(func.count(Event.id)).where(
                Event.task_id == task_id,
                Event.type == "thread_resolved",
            )
        ) == 1


def test_watch_test_app_can_write_epoch_tracked_history_with_narrow_grants(
    session_factory: sessionmaker[Session],
    application_session_factory: sessionmaker[Session],
    snapshot_store: SnapshotStore,
    decay_writer_context: DecayWriterContext,
) -> None:
    context = decay_writer_context
    task_id, operator_id = _make_operator_task(
        session_factory, context, _writer_proposals(context)
    )
    result = WorldMemoryCommitService(
        application_session_factory, snapshot_store
    ).commit(task_id, 1, operator_id)
    assert result.status == "committed"

    with pytest.raises(DBAPIError):
        with application_session_factory.begin() as session:
            session.execute(
                text(
                    "UPDATE public.decay_epochs SET origin_at = origin_at "
                    "WHERE id = :id"
                ),
                {"id": context.epoch_id},
            )
    with pytest.raises(DBAPIError):
        with application_session_factory.begin() as session:
            session.execute(
                text("DELETE FROM public.decay_epoch_baselines WHERE team_id = :id"),
                {"id": context.team_id},
            )
    with pytest.raises(DBAPIError):
        with application_session_factory.begin() as session:
            session.execute(
                text("DELETE FROM public.decay_events WHERE team_id = :id"),
                {"id": context.team_id},
            )
    with pytest.raises(DBAPIError):
        with application_session_factory.begin() as session:
            session.execute(
                text(
                    "UPDATE public.confidence_changes SET to_confidence = 'low' "
                    "WHERE created_by_task_id = :id"
                ),
                {"id": task_id},
            )
