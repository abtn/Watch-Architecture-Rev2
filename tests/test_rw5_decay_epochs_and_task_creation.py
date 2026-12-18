"""PostgreSQL contract proofs for RW-5 decay epochs and Task creation."""

from __future__ import annotations

import hashlib
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from uuid import UUID, uuid4

import pytest
from sqlalchemy import func, select, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session, sessionmaker

from core.control_room import (
    DecayTaskConflictError,
    DecayTaskCorruptError,
    DecayTaskCreationResult,
    create_apply_decay_task,
    create_apply_decay_task_with_retry,
)
from core.decay import (
    DecayAnchorUnavailableError,
    DecayClockRegressedError,
    DecayEpochBaselineError,
    DecayEpochProtocolError,
    DecayManifestIncompleteError,
    bootstrap_decay_epoch,
    override_decay_clock_for_test,
    rebase_decay_epoch_clock,
    reconstruct_hypothesis_history_and_anchor,
    transition_decay_epoch,
)
from core.decay_identity import (
    DECAY_MAX_HISTORY_ROWS,
    DECAY_TASK_NAMESPACE,
    DecayManifestEntry,
    DecayManifestEnvelope,
    ManualDecayTaskRequest,
    ScheduleSlotDecayTaskRequest,
    build_decay_envelope_integrity_hash,
    build_decay_semantic_request_fingerprint,
    build_request_event_payload,
    canonical_decay_task_id,
    parse_request_event_payload,
    semantic_manifest_hash,
    serialize_decay_manifest,
)
from core.models import (
    ConfidenceChange,
    DecayEpoch,
    DecayEpochBaseline,
    DecayEvent,
    Event,
    EvidenceLink,
    Hypothesis,
    Signal,
    Task,
    Team,
    TeamPolicy,
    Thread,
)
from core.operator_application import (
    OperatorGrant,
    OperatorNotAuthorized,
    TrustedOperatorPrincipal,
)
from core.operator_approval import canonical_operator_identity
from core.snapshot_store import SnapshotStore

pytestmark = pytest.mark.isolated_db


@dataclass(frozen=True)
class DecayContext:
    team_id: UUID
    policy_id: UUID
    thread_id: UUID
    source_task_id: UUID
    signal_id: UUID
    hypothesis_ids: tuple[UUID, ...]
    now: datetime


def _principal(team_id: UUID, *actions: str) -> TrustedOperatorPrincipal:
    return TrustedOperatorPrincipal(
        issuer="https://host.example/identity",
        subject="rw5-decay-operator",
        grants=frozenset(
            OperatorGrant(team_id=team_id, action=action) for action in actions
        ),
    )


def _operator_id() -> str:
    return canonical_operator_identity(
        "https://host.example/identity", "rw5-decay-operator"
    )


def _seed_decay_team(
    session_factory: sessionmaker[Session],
    snapshot_store: SnapshotStore,
    *,
    hypothesis_count: int = 1,
    statuses: tuple[str, ...] | None = None,
    confidence: str = "low",
    include_created_events: bool = True,
) -> DecayContext:
    team_id, policy_id, thread_id, source_task_id, signal_id = (
        uuid4() for _ in range(5)
    )
    hypothesis_ids = tuple(uuid4() for _ in range(hypothesis_count))
    snapshot_ref, snapshot_hash = snapshot_store.put(b"RW-5 decay lifecycle fixture")
    now = datetime.now(timezone.utc)
    selected_statuses = statuses or tuple("active" for _ in hypothesis_ids)
    if len(selected_statuses) != hypothesis_count:
        raise ValueError("test_status_count_mismatch")

    with session_factory.begin() as session:
        session.add(
            Team(
                id=team_id,
                domain="rw5_decay_test",
                status="active",
                world_memory_revision=0,
            )
        )
        session.flush()
        session.add(
            TeamPolicy(
                id=policy_id,
                team_id=team_id,
                version=1,
                rules={"decay": {"decay_window_seconds": 3600}},
            )
        )
        session.flush()
        session.add(
            Thread(
                id=thread_id,
                team_id=team_id,
                domain="rw5_decay_test",
                title="RW-5 decay lifecycle fixture",
                status="active",
            )
        )
        session.add(
            Task(
                id=source_task_id,
                team_id=team_id,
                task_type="operator_update",
                status="done",
                attempt_count=1,
                policy_version=1,
                objective_id=None,
                plan_id=None,
                plan_action_id=None,
                allowed_writes=["Hypothesis", "EvidenceLink", "ConfidenceChange"],
                budget={"max_tool_calls": 0, "max_cost_usd": 0.0},
                completed_at=now,
                max_attempts=3,
            )
        )
        session.add(
            Signal(
                id=signal_id,
                domain="rw5_decay_test",
                source_type="fixture",
                origin_url=f"https://example.test/rw5-decay/{team_id}",
                fetched_at=now,
                content_hash=snapshot_hash,
                snapshot_ref=snapshot_ref,
            )
        )
        session.flush()
        for hypothesis_id, status in zip(
            hypothesis_ids, selected_statuses, strict=True
        ):
            session.add(
                Hypothesis(
                    id=hypothesis_id,
                    team_id=team_id,
                    thread_id=thread_id,
                    statement=f"RW-5 decay hypothesis {hypothesis_id}",
                    status=status,
                    confidence=confidence,
                    created_at=now,
                    last_touched_at=now,
                )
            )
        session.flush()
        if include_created_events:
            for hypothesis_id in hypothesis_ids:
                session.add(
                    Event(
                        id=uuid4(),
                        task_id=source_task_id,
                        type="hypothesis_created",
                        payload={
                            "task_id": str(source_task_id),
                            "team_id": str(team_id),
                            "hypothesis_id": str(hypothesis_id),
                            "thread_id": str(thread_id),
                            "confidence": "low",
                        },
                        created_at=now,
                    )
                )
    return DecayContext(
        team_id=team_id,
        policy_id=policy_id,
        thread_id=thread_id,
        source_task_id=source_task_id,
        signal_id=signal_id,
        hypothesis_ids=hypothesis_ids,
        now=now,
    )


def _bootstrap(
    session_factory: sessionmaker[Session],
    team_id: UUID,
    *,
    principal: TrustedOperatorPrincipal | None = None,
    algorithm_version: str = "decay_v1",
):
    actor = principal or _principal(team_id, "bootstrap_decay_epoch")
    with session_factory.begin() as session:
        return bootstrap_decay_epoch(
            session,
            principal=actor,
            team_id=team_id,
            algorithm_version=algorithm_version,
        )


def _active_epoch(session: Session, team_id: UUID) -> DecayEpoch:
    epoch = session.scalar(
        select(DecayEpoch).where(
            DecayEpoch.team_id == team_id,
            DecayEpoch.status == "active",
        )
    )
    assert epoch is not None
    return epoch


def _insert_epoch_evidence(
    session_factory: sessionmaker[Session], context: DecayContext
) -> UUID:
    link_id = uuid4()
    accepted_at = context.now + timedelta(seconds=2)
    with session_factory.begin() as session:
        epoch = _active_epoch(session, context.team_id)
        session.execute(
            text("UPDATE public.teams SET world_memory_revision = 1 WHERE id = :id"),
            {"id": context.team_id},
        )
        session.add(
            EvidenceLink(
                id=link_id,
                team_id=context.team_id,
                subject_kind="hypothesis",
                evaluation_id=None,
                hypothesis_id=context.hypothesis_ids[0],
                originating_task_id=context.source_task_id,
                source_kind="signal",
                outcome_id=None,
                signal_id=context.signal_id,
                snapshot_ref=None,
                snapshot_hash=None,
                stance="supports",
                quote_text=None,
                quote_start=None,
                quote_end=None,
                reference_key=f"rw5-current-epoch-{link_id}",
                created_at=accepted_at,
                team_revision=1,
                epoch_id=epoch.id,
                accepted_at=accepted_at,
            )
        )
    return link_id


def _create_schedule_task(
    session_factory: sessionmaker[Session],
    context: DecayContext,
    snapshot_store: SnapshotStore,
    *,
    slot: str = "nightly",
) -> DecayTaskCreationResult:
    request = ScheduleSlotDecayTaskRequest(
        team_id=context.team_id, schedule_slot=slot
    )
    with session_factory.begin() as session:
        return create_apply_decay_task(
            session,
            principal=_principal(context.team_id, "apply_decay"),
            request=request,
            snapshot_store=snapshot_store,
        )


def _task_and_request_event_counts(
    session_factory: sessionmaker[Session], task_id: UUID
) -> tuple[int, int]:
    with session_factory() as session:
        tasks = session.scalar(
            select(func.count()).select_from(Task).where(Task.id == task_id)
        )
        events = session.scalar(
            select(func.count())
            .select_from(Event)
            .where(
                Event.task_id == task_id,
                Event.type == "apply_decay_requested",
            )
        )
    return int(tasks or 0), int(events or 0)


def test_decay_task_identity_golden_vectors_and_kind_separation() -> None:
    team_id = UUID("00000000-0000-0000-0000-000000000001")
    schedule = ScheduleSlotDecayTaskRequest(
        team_id=team_id, schedule_slot="s"
    )
    manual = ManualDecayTaskRequest(
        team_id=team_id, idempotency_token="s"
    )
    assert DECAY_TASK_NAMESPACE == UUID(
        "6f3d9a8c-4c1b-4c5e-9f2a-1e8b4d7c3a90"
    )
    assert canonical_decay_task_id(schedule) == UUID(
        "f26dc808-bd47-56e6-bd09-9c2fb30ff08d"
    )
    assert canonical_decay_task_id(manual) == UUID(
        "0b983f62-75aa-5d55-9bdc-be518e606b90"
    )
    assert canonical_decay_task_id(schedule) != canonical_decay_task_id(manual)
    with pytest.raises(ValueError):
        ScheduleSlotDecayTaskRequest(team_id=team_id, schedule_slot=" s ")
    with pytest.raises(ValueError):
        ManualDecayTaskRequest(team_id=team_id, idempotency_token=" ")


def test_bootstrap_creates_only_active_hypothesis_baselines_and_replays(
    session_factory: sessionmaker[Session],
    snapshot_store: SnapshotStore,
) -> None:
    context = _seed_decay_team(
        session_factory,
        snapshot_store,
        hypothesis_count=3,
        statuses=("active", "superseded", "rejected"),
    )
    first = _bootstrap(session_factory, context.team_id)
    second = _bootstrap(session_factory, context.team_id)
    assert first.replayed is False
    assert second.replayed is True
    assert second.epoch_id == first.epoch_id
    with session_factory() as session:
        baselines = list(
            session.scalars(
                select(DecayEpochBaseline).where(
                    DecayEpochBaseline.epoch_id == first.epoch_id
                )
            )
        )
        events = list(
            session.scalars(
                select(DecayEvent).where(
                    DecayEvent.team_id == context.team_id,
                    DecayEvent.type == "decay_epoch_created",
                )
            )
        )
    assert [row.hypothesis_id for row in baselines] == [
        context.hypothesis_ids[0]
    ]
    assert len(events) == 1


def test_concurrent_bootstrap_is_idempotent(
    session_factory: sessionmaker[Session],
    snapshot_store: SnapshotStore,
) -> None:
    context = _seed_decay_team(session_factory, snapshot_store)

    def invoke():
        return _bootstrap(session_factory, context.team_id)

    with ThreadPoolExecutor(max_workers=2) as executor:
        results = list(executor.map(lambda _: invoke(), range(2)))
    assert {result.epoch_id for result in results}.__len__() == 1
    assert sorted(result.replayed for result in results) == [False, True]
    with session_factory() as session:
        assert session.scalar(
            select(func.count()).select_from(DecayEpoch).where(
                DecayEpoch.team_id == context.team_id
            )
        ) == 1


@pytest.mark.parametrize(
    "broken_confidence",
    ["moderate", "high"],
)
def test_bootstrap_baseline_failure_rolls_back_epoch_and_event(
    session_factory: sessionmaker[Session],
    snapshot_store: SnapshotStore,
    broken_confidence: str,
) -> None:
    context = _seed_decay_team(
        session_factory, snapshot_store, confidence=broken_confidence
    )
    with pytest.raises(DecayEpochBaselineError) as error:
        _bootstrap(session_factory, context.team_id)
    assert str(error.value) == "decay_epoch_baseline_incomplete"
    with session_factory() as session:
        assert session.scalar(
            select(func.count()).select_from(DecayEpoch).where(
                DecayEpoch.team_id == context.team_id
            )
        ) == 0
        assert session.scalar(
            select(func.count()).select_from(DecayEvent).where(
                DecayEvent.team_id == context.team_id
            )
        ) == 0


def test_bootstrap_rejects_a_broken_immutable_confidence_chain(
    session_factory: sessionmaker[Session],
    snapshot_store: SnapshotStore,
) -> None:
    context = _seed_decay_team(session_factory, snapshot_store)
    with session_factory.begin() as session:
        session.add(
            EvidenceLink(
                id=uuid4(),
                team_id=context.team_id,
                subject_kind="hypothesis",
                evaluation_id=None,
                hypothesis_id=context.hypothesis_ids[0],
                originating_task_id=context.source_task_id,
                source_kind="signal",
                outcome_id=None,
                signal_id=context.signal_id,
                snapshot_ref=None,
                snapshot_hash=None,
                stance="supports",
                quote_text=None,
                quote_start=None,
                quote_end=None,
                reference_key="rw5-broken-bootstrap-chain",
                created_at=context.now + timedelta(seconds=1),
            )
        )
        session.flush()
        link = session.scalar(
            select(EvidenceLink).where(
                EvidenceLink.reference_key == "rw5-broken-bootstrap-chain"
            )
        )
        assert link is not None
        session.add(
            ConfidenceChange(
                id=uuid4(),
                team_id=context.team_id,
                hypothesis_id=context.hypothesis_ids[0],
                from_confidence="moderate",
                to_confidence="high",
                cause_kind="evidence",
                evidence_link_id=link.id,
                created_by_task_id=context.source_task_id,
                idempotency_key="rw5-broken-bootstrap-chain",
                created_at=context.now + timedelta(seconds=2),
            )
        )
    with pytest.raises(DecayEpochBaselineError):
        _bootstrap(session_factory, context.team_id)
    with session_factory() as session:
        assert session.scalar(
            select(func.count()).select_from(DecayEpoch).where(
                DecayEpoch.team_id == context.team_id
            )
        ) == 0


def test_policy_and_algorithm_successor_epochs_replay_and_rebaseline(
    session_factory: sessionmaker[Session],
    snapshot_store: SnapshotStore,
) -> None:
    context = _seed_decay_team(session_factory, snapshot_store)
    genesis = _bootstrap(session_factory, context.team_id)
    with session_factory.begin() as session:
        session.add(
            TeamPolicy(
                id=uuid4(),
                team_id=context.team_id,
                version=2,
                rules={"decay": {"decay_window_seconds": 7200}},
            )
        )
    policy_principal = _principal(context.team_id, "transition_decay_epoch")
    with session_factory.begin() as session:
        policy_epoch = transition_decay_epoch(
            session,
            principal=policy_principal,
            team_id=context.team_id,
            transition_kind="policy_change",
        )
    with session_factory.begin() as session:
        policy_replay = transition_decay_epoch(
            session,
            principal=policy_principal,
            team_id=context.team_id,
            transition_kind="policy_change",
        )
    assert policy_epoch.epoch_ordinal == genesis.epoch_ordinal + 1
    assert policy_replay.replayed is True
    algorithm_principal = _principal(context.team_id, "transition_decay_epoch")
    with session_factory.begin() as session:
        algorithm_epoch = transition_decay_epoch(
            session,
            principal=algorithm_principal,
            team_id=context.team_id,
            transition_kind="algorithm_change",
            algorithm_version="decay_v2",
        )
    with session_factory.begin() as session:
        algorithm_replay = transition_decay_epoch(
            session,
            principal=algorithm_principal,
            team_id=context.team_id,
            transition_kind="algorithm_change",
            algorithm_version="decay_v2",
        )
    assert algorithm_epoch.epoch_ordinal == policy_epoch.epoch_ordinal + 1
    assert algorithm_replay.replayed is True
    with session_factory() as session:
        active = _active_epoch(session, context.team_id)
        baseline = session.scalar(
            select(DecayEpochBaseline).where(
                DecayEpochBaseline.epoch_id == active.id,
                DecayEpochBaseline.hypothesis_id == context.hypothesis_ids[0],
            )
        )
    assert baseline is not None
    assert baseline.anchor_kind == "epoch_baseline"
    assert baseline.anchor_id == baseline.id


@pytest.mark.parametrize(
    "transition_kind", ["policy_change", "algorithm_change"]
)
def test_prior_epoch_evidence_is_not_an_anchor_in_successor_epoch(
    session_factory: sessionmaker[Session],
    snapshot_store: SnapshotStore,
    transition_kind: str,
) -> None:
    context = _seed_decay_team(session_factory, snapshot_store)
    legacy_link_id = uuid4()
    with session_factory.begin() as session:
        session.add(
            EvidenceLink(
                id=legacy_link_id,
                team_id=context.team_id,
                subject_kind="hypothesis",
                evaluation_id=None,
                hypothesis_id=context.hypothesis_ids[0],
                originating_task_id=context.source_task_id,
                source_kind="signal",
                outcome_id=None,
                signal_id=context.signal_id,
                snapshot_ref=None,
                snapshot_hash=None,
                stance="supports",
                quote_text=None,
                quote_start=None,
                quote_end=None,
                reference_key=f"rw5-legacy-{legacy_link_id}",
                created_at=context.now,
            )
        )
    _bootstrap(session_factory, context.team_id)
    prior_link_id = _insert_epoch_evidence(session_factory, context)
    with session_factory() as session:
        team = session.get(Team, context.team_id)
        hypothesis = session.get(Hypothesis, context.hypothesis_ids[0])
        epoch = _active_epoch(session, context.team_id)
        assert team is not None and hypothesis is not None
        current_anchor = reconstruct_hypothesis_history_and_anchor(
            session,
            team=team,
            epoch=epoch,
            hypothesis=hypothesis,
            revision_watermark=team.world_memory_revision,
        )
    assert current_anchor.entry.anchor_kind == "evidence_link"
    assert current_anchor.entry.anchor_id == prior_link_id

    if transition_kind == "policy_change":
        with session_factory.begin() as session:
            session.add(
                TeamPolicy(
                    id=uuid4(),
                    team_id=context.team_id,
                    version=2,
                    rules={"decay": {"decay_window_seconds": 7200}},
                )
            )
    with session_factory.begin() as session:
        result = transition_decay_epoch(
            session,
            principal=_principal(context.team_id, "transition_decay_epoch"),
            team_id=context.team_id,
            transition_kind=transition_kind,
            algorithm_version=(
                "decay_v2" if transition_kind == "algorithm_change" else "decay_v1"
            ),
        )
    with session_factory() as session:
        team = session.get(Team, context.team_id)
        hypothesis = session.get(Hypothesis, context.hypothesis_ids[0])
        epoch = _active_epoch(session, context.team_id)
        assert team is not None and hypothesis is not None
        reconstructed = reconstruct_hypothesis_history_and_anchor(
            session,
            team=team,
            epoch=epoch,
            hypothesis=hypothesis,
            revision_watermark=team.world_memory_revision,
        )
    assert reconstructed.entry.anchor_kind == "epoch_baseline"
    assert reconstructed.entry.anchor_id == reconstructed.entry.baseline_id
    assert reconstructed.entry.anchor_id is not None
    assert reconstructed.entry.anchor_id not in {legacy_link_id, prior_link_id}
    assert reconstructed.entry.last_eligible_evidence_link_id is None
    assert result.epoch_id == epoch.id


def test_hypothesis_created_event_is_used_when_no_baseline_or_current_evidence_exists(
    session_factory: sessionmaker[Session],
    snapshot_store: SnapshotStore,
) -> None:
    context = _seed_decay_team(session_factory, snapshot_store)
    bootstrap = _bootstrap(session_factory, context.team_id)
    new_hypothesis_id = uuid4()
    event_id = uuid4()
    accepted_at = context.now + timedelta(seconds=5)
    with session_factory.begin() as session:
        session.execute(
            text("UPDATE public.teams SET world_memory_revision = 1 WHERE id = :id"),
            {"id": context.team_id},
        )
        session.add(
            Hypothesis(
                id=new_hypothesis_id,
                team_id=context.team_id,
                thread_id=context.thread_id,
                statement="Created after the genesis baseline.",
                status="active",
                confidence="low",
                created_at=accepted_at,
                last_touched_at=accepted_at,
            )
        )
        session.flush()
        session.add(
            Event(
                id=event_id,
                task_id=context.source_task_id,
                type="hypothesis_created",
                payload={
                    "task_id": str(context.source_task_id),
                    "team_id": str(context.team_id),
                    "hypothesis_id": str(new_hypothesis_id),
                    "thread_id": str(context.thread_id),
                    "confidence": "low",
                    "team_revision": 1,
                    "epoch_id": str(bootstrap.epoch_id),
                    "epoch_ordinal": 1,
                    "accepted_at": accepted_at.isoformat(
                        timespec="microseconds"
                    ).replace("+00:00", "Z"),
                },
                created_at=accepted_at,
            )
        )
    with session_factory() as session:
        team = session.get(Team, context.team_id)
        hypothesis = session.get(Hypothesis, new_hypothesis_id)
        epoch = _active_epoch(session, context.team_id)
        assert team is not None and hypothesis is not None
        event_anchor = reconstruct_hypothesis_history_and_anchor(
            session,
            team=team,
            epoch=epoch,
            hypothesis=hypothesis,
            revision_watermark=team.world_memory_revision,
        )
    assert event_anchor.entry.anchor_kind == "hypothesis_created_event"
    assert event_anchor.entry.anchor_id == event_id

    evidence_id = uuid4()
    evidence_at = accepted_at + timedelta(seconds=1)
    with session_factory.begin() as session:
        session.execute(
            text("UPDATE public.teams SET world_memory_revision = 2 WHERE id = :id"),
            {"id": context.team_id},
        )
        session.add(
            EvidenceLink(
                id=evidence_id,
                team_id=context.team_id,
                subject_kind="hypothesis",
                evaluation_id=None,
                hypothesis_id=new_hypothesis_id,
                originating_task_id=context.source_task_id,
                source_kind="signal",
                outcome_id=None,
                signal_id=context.signal_id,
                snapshot_ref=None,
                snapshot_hash=None,
                stance="challenges",
                quote_text=None,
                quote_start=None,
                quote_end=None,
                reference_key=f"rw5-event-anchor-evidence-{evidence_id}",
                created_at=evidence_at,
                team_revision=2,
                epoch_id=bootstrap.epoch_id,
                accepted_at=evidence_at,
            )
        )
    with session_factory() as session:
        team = session.get(Team, context.team_id)
        hypothesis = session.get(Hypothesis, new_hypothesis_id)
        epoch = _active_epoch(session, context.team_id)
        assert team is not None and hypothesis is not None
        evidence_anchor = reconstruct_hypothesis_history_and_anchor(
            session,
            team=team,
            epoch=epoch,
            hypothesis=hypothesis,
            revision_watermark=team.world_memory_revision,
        )
    assert evidence_anchor.entry.anchor_kind == "evidence_link"
    assert evidence_anchor.entry.anchor_id == evidence_id


def test_clock_rebase_increments_generation_and_records_immutable_event(
    session_factory: sessionmaker[Session],
    snapshot_store: SnapshotStore,
) -> None:
    context = _seed_decay_team(session_factory, snapshot_store)
    _bootstrap(session_factory, context.team_id)
    with session_factory() as session:
        before = _active_epoch(session, context.team_id)
        previous_clock = before.last_clock_at
        previous_generation = before.clock_rebase_generation
    rebased_at = context.now - timedelta(days=1)
    with override_decay_clock_for_test(rebased_at):
        with session_factory.begin() as session:
            result = rebase_decay_epoch_clock(
                session,
                principal=_principal(context.team_id, "rebase_decay_epoch_clock"),
                team_id=context.team_id,
                reason="NTP source corrected after a backward database clock step",
            )
    with session_factory() as session:
        after = _active_epoch(session, context.team_id)
        event = session.scalar(
            select(DecayEvent).where(
                DecayEvent.team_id == context.team_id,
                DecayEvent.type == "decay_epoch_clock_rebased",
            )
        )
    assert after.last_clock_at == rebased_at
    assert after.clock_rebase_generation == previous_generation + 1
    assert event is not None
    assert event.payload["previous_last_clock_at"].startswith(
        previous_clock.astimezone(timezone.utc).strftime("%Y-%m-%dT")
    )
    assert event.payload["new_generation"] == previous_generation + 1
    assert event.payload["reason"].startswith("NTP source corrected")
    assert result.epoch_id == after.id


def test_clock_rebase_requires_grant_and_nonempty_reason(
    session_factory: sessionmaker[Session],
    snapshot_store: SnapshotStore,
) -> None:
    context = _seed_decay_team(session_factory, snapshot_store)
    _bootstrap(session_factory, context.team_id)
    with pytest.raises(OperatorNotAuthorized):
        with session_factory.begin() as session:
            rebase_decay_epoch_clock(
                session,
                principal=_principal(context.team_id, "apply_decay"),
                team_id=context.team_id,
                reason="required reason",
            )
    with pytest.raises(DecayEpochProtocolError):
        with session_factory.begin() as session:
            rebase_decay_epoch_clock(
                session,
                principal=_principal(
                    context.team_id, "rebase_decay_epoch_clock"
                ),
                team_id=context.team_id,
                reason="  ",
            )


def test_bootstrap_requires_team_action_grant(
    session_factory: sessionmaker[Session],
    snapshot_store: SnapshotStore,
) -> None:
    context = _seed_decay_team(session_factory, snapshot_store)
    with pytest.raises(OperatorNotAuthorized):
        with session_factory.begin() as session:
            bootstrap_decay_epoch(
                session,
                principal=_principal(context.team_id, "apply_decay"),
                team_id=context.team_id,
            )


def test_backward_database_clock_fails_until_epoch_clock_is_rebased(
    session_factory: sessionmaker[Session],
    snapshot_store: SnapshotStore,
) -> None:
    context = _seed_decay_team(session_factory, snapshot_store)
    bootstrap_at = context.now + timedelta(days=5)
    with override_decay_clock_for_test(bootstrap_at):
        _bootstrap(session_factory, context.team_id)
    request = ScheduleSlotDecayTaskRequest(
        team_id=context.team_id, schedule_slot="clock-regression"
    )
    with override_decay_clock_for_test(context.now):
        with pytest.raises(DecayClockRegressedError) as error:
            with session_factory.begin() as session:
                create_apply_decay_task(
                    session,
                    principal=_principal(context.team_id, "apply_decay"),
                    request=request,
                    snapshot_store=snapshot_store,
                )
    assert str(error.value) == "decay_clock_before_high_water"
    with override_decay_clock_for_test(context.now):
        with session_factory.begin() as session:
            rebase_decay_epoch_clock(
                session,
                principal=_principal(context.team_id, "rebase_decay_epoch_clock"),
                team_id=context.team_id,
                reason="Database clock moved behind the epoch high-water mark",
            )
        with session_factory.begin() as session:
            result = create_apply_decay_task(
                session,
                principal=_principal(context.team_id, "apply_decay"),
                request=request,
                snapshot_store=snapshot_store,
            )
    assert result.outcome == "created"


def test_apply_decay_task_creation_replay_ignores_current_operational_state(
    session_factory: sessionmaker[Session],
    snapshot_store: SnapshotStore,
) -> None:
    context = _seed_decay_team(session_factory, snapshot_store)
    _bootstrap(session_factory, context.team_id)
    created = _create_schedule_task(session_factory, context, snapshot_store)
    assert created.outcome == "created"
    assert created.task_id is not None
    assert created.envelope is not None
    original_envelope = created.envelope

    with override_decay_clock_for_test(context.now + timedelta(days=1)):
        with session_factory.begin() as session:
            rebase_decay_epoch_clock(
                session,
                principal=_principal(context.team_id, "rebase_decay_epoch_clock"),
                team_id=context.team_id,
                reason="Operational clock metadata advanced after request",
            )
    with session_factory.begin() as session:
        session.add(
            TeamPolicy(
                id=uuid4(),
                team_id=context.team_id,
                version=2,
                rules={"decay": {"decay_window_seconds": 7200}},
            )
        )
        session.execute(
            text("UPDATE public.teams SET world_memory_revision = 9 WHERE id = :id"),
            {"id": context.team_id},
        )
    request = ScheduleSlotDecayTaskRequest(
        team_id=context.team_id, schedule_slot="nightly"
    )
    with session_factory.begin() as session:
        replay = create_apply_decay_task(
            session,
            principal=_principal(context.team_id, "apply_decay"),
            request=request,
            snapshot_store=snapshot_store,
        )
    assert replay.outcome == "replayed"
    assert replay.task_id == created.task_id
    assert replay.envelope == original_envelope
    assert (
        replay.envelope.observed_last_clock_at
        == original_envelope.observed_last_clock_at
    )
    assert (
        replay.envelope.clock_rebase_generation
        == original_envelope.clock_rebase_generation
    )
    assert _task_and_request_event_counts(session_factory, created.task_id) == (1, 1)


def test_apply_decay_replay_conflicts_on_changed_execution_semantics(
    session_factory: sessionmaker[Session],
    snapshot_store: SnapshotStore,
) -> None:
    context = _seed_decay_team(session_factory, snapshot_store)
    _bootstrap(session_factory, context.team_id)
    created = _create_schedule_task(session_factory, context, snapshot_store)
    assert created.task_id is not None
    changed_request = ScheduleSlotDecayTaskRequest(
        team_id=context.team_id,
        schedule_slot="nightly",
        algorithm_version="decay_v2",
    )
    with pytest.raises(DecayTaskConflictError):
        with session_factory.begin() as session:
            create_apply_decay_task(
                session,
                principal=_principal(context.team_id, "apply_decay"),
                request=changed_request,
                snapshot_store=snapshot_store,
            )


def test_apply_decay_replay_rejects_corrupt_snapshot_bytes(
    session_factory: sessionmaker[Session],
    snapshot_store: SnapshotStore,
) -> None:
    context = _seed_decay_team(session_factory, snapshot_store)
    _bootstrap(session_factory, context.team_id)
    created = _create_schedule_task(session_factory, context, snapshot_store)
    assert created.envelope is not None and created.task_id is not None
    with session_factory() as session:
        event = session.scalar(
            select(Event).where(
                Event.task_id == created.task_id,
                Event.type == "apply_decay_requested",
            )
        )
        assert event is not None
        reference = event.payload["manifest_snapshot_ref"]
    digest = reference.removeprefix("snap://sha256/")
    snapshot_path: Path = snapshot_store._path_for_digest(digest)
    snapshot_path.write_bytes(b"corrupted manifest bytes")
    with pytest.raises(DecayTaskCorruptError):
        with session_factory.begin() as session:
            create_apply_decay_task(
                session,
                principal=_principal(context.team_id, "apply_decay"),
                request=ScheduleSlotDecayTaskRequest(
                    team_id=context.team_id, schedule_slot="nightly"
                ),
                snapshot_store=snapshot_store,
            )


def test_anchor_unavailable_precedes_manifest_incomplete(
    session_factory: sessionmaker[Session],
    snapshot_store: SnapshotStore,
) -> None:
    context = _seed_decay_team(
        session_factory,
        snapshot_store,
        confidence="high",
        include_created_events=False,
    )
    with session_factory.begin() as session:
        session.add(
            DecayEpoch(
                id=uuid4(),
                team_id=context.team_id,
                epoch_ordinal=1,
                predecessor_epoch_id=None,
                transition_kind="genesis",
                transition_key="test-unanchored-genesis",
                policy_version=1,
                algorithm_version="decay_v1",
                baseline_team_revision=0,
                origin_at=context.now,
                last_clock_at=context.now,
                clock_rebase_generation=0,
                status="active",
                created_by_actor=_operator_id(),
                created_at=context.now,
            )
        )
    request = ScheduleSlotDecayTaskRequest(
        team_id=context.team_id, schedule_slot="unanchored"
    )
    with pytest.raises(DecayAnchorUnavailableError) as error:
        with session_factory.begin() as session:
            create_apply_decay_task(
                session,
                principal=_principal(context.team_id, "apply_decay"),
                request=request,
                snapshot_store=snapshot_store,
            )
    assert str(error.value) == "decay_anchor_unavailable"
    task_id = canonical_decay_task_id(request)
    assert _task_and_request_event_counts(session_factory, task_id) == (0, 0)


def test_confidence_reconstruction_mismatch_rejects_without_task_or_request_event(
    session_factory: sessionmaker[Session],
    snapshot_store: SnapshotStore,
) -> None:
    context = _seed_decay_team(session_factory, snapshot_store)
    _bootstrap(session_factory, context.team_id)
    with session_factory.begin() as session:
        session.execute(
            text("UPDATE public.hypotheses SET confidence = 'high' WHERE id = :id"),
            {"id": context.hypothesis_ids[0]},
        )
    request = ScheduleSlotDecayTaskRequest(
        team_id=context.team_id, schedule_slot="broken-confidence"
    )
    with pytest.raises(DecayManifestIncompleteError):
        with session_factory.begin() as session:
            create_apply_decay_task(
                session,
                principal=_principal(context.team_id, "apply_decay"),
                request=request,
                snapshot_store=snapshot_store,
            )
    assert _task_and_request_event_counts(
        session_factory, canonical_decay_task_id(request)
    ) == (0, 0)


def test_501_active_hypotheses_rejects_without_task_or_request_event(
    session_factory: sessionmaker[Session],
    snapshot_store: SnapshotStore,
) -> None:
    context = _seed_decay_team(
        session_factory,
        snapshot_store,
        hypothesis_count=501,
        include_created_events=False,
    )
    with session_factory.begin() as session:
        session.add(
            DecayEpoch(
                id=uuid4(),
                team_id=context.team_id,
                epoch_ordinal=1,
                predecessor_epoch_id=None,
                transition_kind="genesis",
                transition_key="test-overflow-genesis",
                policy_version=1,
                algorithm_version="decay_v1",
                baseline_team_revision=0,
                origin_at=context.now,
                last_clock_at=context.now,
                clock_rebase_generation=0,
                status="active",
                created_by_actor=_operator_id(),
                created_at=context.now,
            )
        )
    result = _create_schedule_task(session_factory, context, snapshot_store)
    assert result.outcome == "rejected"
    assert result.rejection_reason == "decay_manifest_overflow"
    assert result.task_id is None
    assert result.rejection_event_id is not None
    request = ScheduleSlotDecayTaskRequest(
        team_id=context.team_id, schedule_slot="nightly"
    )
    assert _task_and_request_event_counts(
        session_factory, canonical_decay_task_id(request)
    ) == (0, 0)
    with session_factory() as session:
        assert session.scalar(
            select(func.count()).select_from(DecayEvent).where(
                DecayEvent.team_id == context.team_id,
                DecayEvent.type == "decay_task_rejected",
            )
        ) == 1


def test_more_than_ten_thousand_history_rows_rejects_manifest(
    session_factory: sessionmaker[Session],
    snapshot_store: SnapshotStore,
) -> None:
    context = _seed_decay_team(
        session_factory, snapshot_store, include_created_events=False
    )
    now = context.now + timedelta(seconds=10)
    with session_factory.begin() as session:
        epoch = DecayEpoch(
            id=uuid4(),
            team_id=context.team_id,
            epoch_ordinal=1,
            predecessor_epoch_id=None,
            transition_kind="genesis",
            transition_key="test-history-overflow-genesis",
            policy_version=1,
            algorithm_version="decay_v1",
            baseline_team_revision=0,
            origin_at=context.now,
            last_clock_at=context.now,
            clock_rebase_generation=0,
            status="active",
            created_by_actor=_operator_id(),
            created_at=context.now,
        )
        session.add(epoch)
        session.flush()
        session.execute(
            text("UPDATE public.teams SET world_memory_revision = 1 WHERE id = :id"),
            {"id": context.team_id},
        )
        session.bulk_save_objects(
            [
                EvidenceLink(
                    id=uuid4(),
                    team_id=context.team_id,
                    subject_kind="hypothesis",
                    evaluation_id=None,
                    hypothesis_id=context.hypothesis_ids[0],
                    originating_task_id=context.source_task_id,
                    source_kind="signal",
                    outcome_id=None,
                    signal_id=context.signal_id,
                    snapshot_ref=None,
                    snapshot_hash=None,
                    stance="supports",
                    quote_text=None,
                    quote_start=None,
                    quote_end=None,
                    reference_key=f"rw5-overflow-{index}",
                    created_at=now,
                    team_revision=1,
                    epoch_id=epoch.id,
                    accepted_at=now,
                )
                for index in range(DECAY_MAX_HISTORY_ROWS + 1)
            ]
        )
    result = _create_schedule_task(session_factory, context, snapshot_store)
    assert result.outcome == "rejected"
    assert result.rejection_reason == "decay_manifest_overflow"
    request = ScheduleSlotDecayTaskRequest(
        team_id=context.team_id, schedule_slot="nightly"
    )
    assert _task_and_request_event_counts(
        session_factory, canonical_decay_task_id(request)
    ) == (0, 0)
    with session_factory() as session:
        assert session.scalar(
            select(func.count()).select_from(DecayEvent).where(
                DecayEvent.team_id == context.team_id,
                DecayEvent.type == "decay_task_rejected",
            )
        ) == 1


def test_concurrent_schedule_slot_creation_returns_same_task_and_manifest(
    session_factory: sessionmaker[Session],
    snapshot_store: SnapshotStore,
) -> None:
    context = _seed_decay_team(session_factory, snapshot_store)
    _bootstrap(session_factory, context.team_id)
    request = ScheduleSlotDecayTaskRequest(
        team_id=context.team_id, schedule_slot="concurrent-nightly"
    )
    principal = _principal(context.team_id, "apply_decay")

    def invoke():
        return create_apply_decay_task_with_retry(
            session_factory,
            principal=principal,
            request=request,
            snapshot_store=snapshot_store,
        )

    with ThreadPoolExecutor(max_workers=2) as executor:
        results = list(executor.map(lambda _: invoke(), range(2)))
    assert all(result.outcome in {"created", "replayed"} for result in results)
    assert results[0].task_id == results[1].task_id
    assert results[0].envelope == results[1].envelope
    assert _task_and_request_event_counts(
        session_factory, canonical_decay_task_id(request)
    ) == (1, 1)


def test_application_session_can_bootstrap_rebase_and_create_task(
    session_factory: sessionmaker[Session],
    application_session_factory: sessionmaker[Session],
    snapshot_store: SnapshotStore,
) -> None:
    context = _seed_decay_team(session_factory, snapshot_store)
    with application_session_factory.begin() as session:
        bootstrap = bootstrap_decay_epoch(
            session,
            principal=_principal(context.team_id, "bootstrap_decay_epoch"),
            team_id=context.team_id,
        )
    with application_session_factory.begin() as session:
        rebase = rebase_decay_epoch_clock(
            session,
            principal=_principal(context.team_id, "rebase_decay_epoch_clock"),
            team_id=context.team_id,
            reason="Application role clock rebase proof",
        )
    request = ScheduleSlotDecayTaskRequest(
        team_id=context.team_id, schedule_slot="application-role"
    )
    with application_session_factory.begin() as session:
        created = create_apply_decay_task(
            session,
            principal=_principal(context.team_id, "apply_decay"),
            request=request,
            snapshot_store=snapshot_store,
        )
    assert bootstrap.epoch_id == rebase.epoch_id
    assert created.outcome == "created"
    assert created.task_id == canonical_decay_task_id(request)


def test_manifest_semantic_and_operational_hashes_are_separate() -> None:
    now = datetime(2026, 12, 18, 12, 0, tzinfo=timezone.utc)
    entry = DecayManifestEntry(
        hypothesis_id=UUID("00000000-0000-0000-0000-000000000010"),
        thread_id=UUID("00000000-0000-0000-0000-000000000020"),
        baseline_id=None,
        anchor_kind="hypothesis_created_event",
        anchor_id=UUID("00000000-0000-0000-0000-000000000030"),
        anchor_at=now.isoformat(timespec="microseconds").replace("+00:00", "Z"),
        last_eligible_evidence_link_id=None,
        last_confidence_change_id=None,
        last_transition_ordinal=None,
        reconstructed_confidence="low",
    )
    entries = [entry]
    team_id = UUID("00000000-0000-0000-0000-000000000050")
    task_id = canonical_decay_task_id(
        ScheduleSlotDecayTaskRequest(team_id=team_id, schedule_slot="s")
    )
    envelope = DecayManifestEnvelope(
        schema_version=1,
        task_id=task_id,
        team_id=team_id,
        identity_kind="schedule_slot",
        identity_key="s",
        as_of=now.isoformat(timespec="microseconds").replace("+00:00", "Z"),
        team_revision_watermark=0,
        epoch_id=UUID("00000000-0000-0000-0000-000000000060"),
        epoch_ordinal=1,
        policy_version=1,
        algorithm_version="decay_v1",
        decay_window_seconds=3600.0,
        decay_action="lower_one_band_per_window",
        limit_profile_version="decay_limits_v1",
        max_hypotheses=500,
        max_history_rows=DECAY_MAX_HISTORY_ROWS,
        max_transaction_duration_ms=5000,
        entries=entries,
        semantic_manifest_hash=semantic_manifest_hash(entries),
        observed_last_clock_at=now.isoformat(
            timespec="microseconds"
        ).replace("+00:00", "Z"),
        clock_rebase_generation=0,
    )
    changed_operational = envelope.model_copy(
        update={
            "observed_last_clock_at": (
                now + timedelta(days=1)
            ).isoformat(timespec="microseconds").replace("+00:00", "Z"),
            "clock_rebase_generation": 2,
        }
    )
    assert (
        build_decay_semantic_request_fingerprint(envelope)
        == build_decay_semantic_request_fingerprint(changed_operational)
    )
    assert (
        build_decay_envelope_integrity_hash(envelope)
        != build_decay_envelope_integrity_hash(changed_operational)
    )
    serialized = serialize_decay_manifest(envelope)
    manifest_content_hash = (
        "sha256:" + hashlib.sha256(serialized).hexdigest()
    )
    event_payload = build_request_event_payload(
        envelope=envelope,
        manifest_snapshot_ref=(
            "snap://sha256/" + manifest_content_hash.removeprefix("sha256:")
        ),
        manifest_content_hash=manifest_content_hash,
        requested_by_principal=_operator_id(),
    )
    assert parse_request_event_payload(event_payload).task_id == envelope.task_id


def test_bootstrap_rejects_unknown_status_defensively_before_writes(
    session_factory: sessionmaker[Session],
    snapshot_store: SnapshotStore,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import types

    import core.decay as decay_module

    context = _seed_decay_team(session_factory, snapshot_store)
    unknown = types.SimpleNamespace(
        id=uuid4(),
        status="quarantined",
    )
    monkeypatch.setattr(
        decay_module,
        "_discover_lock_and_reload_hypotheses",
        lambda *args, **kwargs: [unknown],
    )
    with pytest.raises(DecayEpochBaselineError) as error:
        _bootstrap(session_factory, context.team_id)
    assert str(error.value) == "decay_epoch_baseline_incomplete"
    with session_factory() as session:
        assert session.scalar(
            select(func.count()).select_from(DecayEpoch).where(
                DecayEpoch.team_id == context.team_id
            )
        ) == 0


def test_transition_and_apply_decay_require_exact_team_action_grants(
    session_factory: sessionmaker[Session],
    snapshot_store: SnapshotStore,
) -> None:
    context = _seed_decay_team(session_factory, snapshot_store)
    _bootstrap(session_factory, context.team_id)
    with pytest.raises(OperatorNotAuthorized):
        with session_factory.begin() as session:
            transition_decay_epoch(
                session,
                principal=_principal(context.team_id, "bootstrap_decay_epoch"),
                team_id=context.team_id,
                transition_kind="algorithm_change",
                algorithm_version="decay_v2",
            )
    request = ScheduleSlotDecayTaskRequest(
        team_id=context.team_id, schedule_slot="unauthorized"
    )
    with pytest.raises(OperatorNotAuthorized):
        with session_factory.begin() as session:
            create_apply_decay_task(
                session,
                principal=_principal(context.team_id, "transition_decay_epoch"),
                request=request,
                snapshot_store=snapshot_store,
            )
    assert _task_and_request_event_counts(
        session_factory, canonical_decay_task_id(request)
    ) == (0, 0)


def test_current_epoch_confidence_chain_reconstructs_exactly(
    session_factory: sessionmaker[Session],
    snapshot_store: SnapshotStore,
) -> None:
    context = _seed_decay_team(session_factory, snapshot_store)
    _bootstrap(session_factory, context.team_id)
    accepted_at = context.now + timedelta(seconds=10)
    evidence_id = uuid4()
    with session_factory.begin() as session:
        epoch = _active_epoch(session, context.team_id)
        team = session.get(Team, context.team_id)
        hypothesis = session.get(Hypothesis, context.hypothesis_ids[0])
        assert team is not None and hypothesis is not None
        session.execute(
            text("UPDATE public.teams SET world_memory_revision = 1 WHERE id = :id"),
            {"id": context.team_id},
        )
        link = EvidenceLink(
            id=evidence_id,
            team_id=context.team_id,
            subject_kind="hypothesis",
            evaluation_id=None,
            hypothesis_id=hypothesis.id,
            originating_task_id=context.source_task_id,
            source_kind="signal",
            outcome_id=None,
            signal_id=context.signal_id,
            snapshot_ref=None,
            snapshot_hash=None,
            stance="supports",
            quote_text=None,
            quote_start=None,
            quote_end=None,
            reference_key=f"rw5-reconstruct-{evidence_id}",
            created_at=accepted_at,
            team_revision=1,
            epoch_id=epoch.id,
            accepted_at=accepted_at,
        )
        session.add(link)
        session.flush()
        hypothesis.confidence = "moderate"
        session.add(
            ConfidenceChange(
                id=uuid4(),
                team_id=team.id,
                hypothesis_id=hypothesis.id,
                from_confidence="low",
                to_confidence="moderate",
                cause_kind="evidence",
                evidence_link_id=link.id,
                created_by_task_id=context.source_task_id,
                idempotency_key="rw5-valid-current-epoch-transition",
                created_at=accepted_at,
                team_revision=1,
                epoch_id=epoch.id,
                accepted_at=accepted_at,
                transition_ordinal=1,
            )
        )
    with session_factory() as session:
        team = session.get(Team, context.team_id)
        hypothesis = session.get(Hypothesis, context.hypothesis_ids[0])
        epoch = _active_epoch(session, context.team_id)
        assert team is not None and hypothesis is not None
        result = reconstruct_hypothesis_history_and_anchor(
            session,
            team=team,
            epoch=epoch,
            hypothesis=hypothesis,
            revision_watermark=team.world_memory_revision,
        )
    assert result.entry.anchor_kind == "evidence_link"
    assert result.entry.anchor_id == evidence_id
    assert result.entry.reconstructed_confidence == "moderate"
    assert result.entry.last_transition_ordinal == 1


def test_manual_decay_task_request_creates_its_own_canonical_task(
    session_factory: sessionmaker[Session],
    snapshot_store: SnapshotStore,
) -> None:
    context = _seed_decay_team(session_factory, snapshot_store)
    _bootstrap(session_factory, context.team_id)
    request = ManualDecayTaskRequest(
        team_id=context.team_id,
        idempotency_token="operator-manual-request-01",
    )
    with session_factory.begin() as session:
        first = create_apply_decay_task(
            session,
            principal=_principal(context.team_id, "apply_decay"),
            request=request,
            snapshot_store=snapshot_store,
        )
    with session_factory.begin() as session:
        replay = create_apply_decay_task(
            session,
            principal=_principal(context.team_id, "apply_decay"),
            request=request,
            snapshot_store=snapshot_store,
        )
    assert first.outcome == "created"
    assert replay.outcome == "replayed"
    assert first.task_id == replay.task_id == canonical_decay_task_id(request)
    assert first.envelope == replay.envelope


def test_replay_fails_closed_when_event_hash_is_tampered(
    session_factory: sessionmaker[Session],
    snapshot_store: SnapshotStore,
) -> None:
    context = _seed_decay_team(session_factory, snapshot_store)
    _bootstrap(session_factory, context.team_id)
    created = _create_schedule_task(session_factory, context, snapshot_store)
    assert created.task_id is not None
    with session_factory.begin() as session:
        event = session.scalar(
            select(Event).where(
                Event.task_id == created.task_id,
                Event.type == "apply_decay_requested",
            )
        )
        assert event is not None
        payload = dict(event.payload)
        payload["manifest_content_hash"] = "sha256:" + "0" * 64
        event.payload = payload
    with pytest.raises(DecayTaskCorruptError):
        with session_factory.begin() as session:
            create_apply_decay_task(
                session,
                principal=_principal(context.team_id, "apply_decay"),
                request=ScheduleSlotDecayTaskRequest(
                    team_id=context.team_id, schedule_slot="nightly"
                ),
                snapshot_store=snapshot_store,
            )


def test_clock_rebase_decay_event_is_immutable(
    session_factory: sessionmaker[Session],
    snapshot_store: SnapshotStore,
) -> None:
    context = _seed_decay_team(session_factory, snapshot_store)
    _bootstrap(session_factory, context.team_id)
    with session_factory.begin() as session:
        rebase_decay_epoch_clock(
            session,
            principal=_principal(context.team_id, "rebase_decay_epoch_clock"),
            team_id=context.team_id,
            reason="Immutable rebase event proof",
        )
    with pytest.raises(DBAPIError):
        with session_factory.begin() as session:
            session.execute(
                text(
                    "UPDATE public.decay_events SET payload = payload "
                    "WHERE team_id = :team_id "
                    "AND type = 'decay_epoch_clock_rebased'"
                ),
                {"team_id": context.team_id},
            )


def test_evidence_anchor_still_requires_hypothesis_created_confidence_origin(
    session_factory: sessionmaker[Session],
    snapshot_store: SnapshotStore,
) -> None:
    context = _seed_decay_team(session_factory, snapshot_store)
    _bootstrap(session_factory, context.team_id)
    hypothesis_id = uuid4()
    evidence_id = uuid4()
    accepted_at = context.now + timedelta(seconds=5)
    with session_factory.begin() as session:
        epoch = _active_epoch(session, context.team_id)
        session.execute(
            text("UPDATE public.teams SET world_memory_revision = 1 WHERE id = :id"),
            {"id": context.team_id},
        )
        session.add(
            Hypothesis(
                id=hypothesis_id,
                team_id=context.team_id,
                thread_id=context.thread_id,
                statement="Evidence exists but the creation event is missing.",
                status="active",
                confidence="low",
                created_at=accepted_at,
                last_touched_at=accepted_at,
            )
        )
        session.flush()
        session.add(
            EvidenceLink(
                id=evidence_id,
                team_id=context.team_id,
                subject_kind="hypothesis",
                evaluation_id=None,
                hypothesis_id=hypothesis_id,
                originating_task_id=context.source_task_id,
                source_kind="signal",
                outcome_id=None,
                signal_id=context.signal_id,
                snapshot_ref=None,
                snapshot_hash=None,
                stance="supports",
                quote_text=None,
                quote_start=None,
                quote_end=None,
                reference_key=f"rw5-missing-created-event-{evidence_id}",
                created_at=accepted_at,
                team_revision=1,
                epoch_id=epoch.id,
                accepted_at=accepted_at,
            )
        )
    with session_factory() as session:
        team = session.get(Team, context.team_id)
        hypothesis = session.get(Hypothesis, hypothesis_id)
        epoch = _active_epoch(session, context.team_id)
        assert team is not None and hypothesis is not None
        with pytest.raises(DecayManifestIncompleteError) as error:
            reconstruct_hypothesis_history_and_anchor(
                session,
                team=team,
                epoch=epoch,
                hypothesis=hypothesis,
                revision_watermark=team.world_memory_revision,
            )
    assert str(error.value) == "decay_manifest_incomplete"
