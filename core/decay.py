"""RW-5 decay epoch lifecycle, database clock, and history reconstruction."""

from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Iterator, Literal, TypeGuard
from uuid import UUID, uuid4

from sqlalchemy import func, select, text
from sqlalchemy.orm import Session

from core.database_locking import CanonicalLockCoordinator, LockAcquisitionError
from core.decay_identity import (
    DECAY_ALGORITHM_VERSION,
    DecayManifestEntry,
    format_decay_timestamp,
    is_canonical_decay_timestamp,
)
from core.models import (
    ConfidenceChange,
    DecayEpoch,
    DecayEpochBaseline,
    DecayEvent,
    Event,
    EvidenceLink,
    Hypothesis,
    Team,
    TeamPolicy,
)
from core.policy import DecayPolicy, InvalidPolicyError, decay_policy

ConfidenceBand = Literal["low", "moderate", "high"]


class DecayError(RuntimeError):
    """Base error for RW-5 decay lifecycle and reconstruction failures."""


class DecayEpochProtocolError(DecayError):
    """The caller transaction or database protocol is invalid."""


class DecayEpochIneligibleError(DecayError):
    """The Team or policy cannot participate in decay lifecycle operations."""


class DecayEpochConflictError(DecayError):
    """An epoch identity or requested transition conflicts with persisted state."""


class DecayEpochBaselineError(DecayError):
    """An epoch cannot be created with a complete immutable baseline."""


class DecayClockRegressedError(DecayError):
    """The database clock is behind the active epoch high-water mark."""


class DecayAnchorUnavailableError(DecayError):
    """No valid immutable elapsed-time anchor can be resolved."""


class DecayManifestIncompleteError(DecayError):
    """Confidence or evidence history cannot be reconstructed completely."""


@dataclass(frozen=True)
class DecayEpochResult:
    team_id: UUID
    epoch_id: UUID
    epoch_ordinal: int
    replayed: bool


@dataclass(frozen=True)
class ReconstructedHypothesisHistory:
    entry: DecayManifestEntry
    baseline: DecayEpochBaseline | None


_TEST_CLOCK_OVERRIDE: ContextVar[datetime | None] = ContextVar(
    "watch_rw5_test_decay_clock_override", default=None
)


@contextmanager
def override_decay_clock_for_test(value: datetime) -> Iterator[None]:
    """TEST ONLY: inject one aware UTC instant into the database clock seam.

    Production callers must never pass timestamps to decay operations. Tests
    replace the clock source through this ContextVar, preserving the exact
    monotonicity checks used by production code.
    """
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("decay_test_clock_must_be_timezone_aware")
    token = _TEST_CLOCK_OVERRIDE.set(value.astimezone(timezone.utc))
    try:
        yield
    finally:
        _TEST_CLOCK_OVERRIDE.reset(token)


def _database_clock_timestamp(session: Session) -> datetime:
    """Return PostgreSQL clock_timestamp normalized to aware UTC."""
    override = _TEST_CLOCK_OVERRIDE.get()
    if override is not None:
        return override
    value = session.scalar(select(func.clock_timestamp()))
    if not isinstance(value, datetime):
        raise DecayEpochProtocolError("decay_database_clock_unavailable")
    if value.tzinfo is None or value.utcoffset() is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def _require_active_read_committed_transaction(session: Session) -> None:
    if not session.in_transaction():
        raise DecayEpochProtocolError("decay_requires_active_transaction")
    isolation: str = session.execute(
        text("SHOW transaction_isolation")
    ).scalar_one()
    if isolation != "read committed":
        raise DecayEpochProtocolError("decay_requires_read_committed")


def _operator_context(
    principal: object, *, team_id: UUID, action: str
) -> str:
    from core.operator_application import (
        InvalidOperatorPrincipal,
        OperatorGrant,
        OperatorNotAuthorized,
        TrustedOperatorPrincipal,
    )
    from core.operator_approval import (
        OperatorApprovalValidationError,
        canonical_operator_identity,
    )

    if not isinstance(principal, TrustedOperatorPrincipal):
        raise InvalidOperatorPrincipal("trusted_operator_principal_required")
    if not isinstance(principal.grants, frozenset) or any(
        not isinstance(grant, OperatorGrant) for grant in principal.grants
    ):
        raise InvalidOperatorPrincipal("invalid_operator_grants")
    try:
        operator_id = canonical_operator_identity(principal.issuer, principal.subject)
    except OperatorApprovalValidationError as error:
        raise InvalidOperatorPrincipal(error.reason) from error
    if len(operator_id) > 128:
        raise InvalidOperatorPrincipal("operator_identity_too_long")
    matching_action = [
        grant for grant in principal.grants if grant.action == action
    ]
    if len(matching_action) != 1:
        raise OperatorNotAuthorized("operator_not_authorized_for_team_action")
    if not isinstance(matching_action[0].team_id, UUID):
        raise InvalidOperatorPrincipal("invalid_operator_grant_team")
    if matching_action[0].team_id != team_id:
        raise OperatorNotAuthorized("operator_not_authorized_for_team_action")
    return operator_id


def _validate_algorithm_version(value: object) -> str:
    if not isinstance(value, str) or not value or value != value.strip():
        raise DecayEpochConflictError("decay_algorithm_version_invalid")
    if len(value) > 32:
        raise DecayEpochConflictError("decay_algorithm_version_too_long")
    return value


def _locked_team(
    coordinator: CanonicalLockCoordinator, team_id: UUID
) -> Team:
    try:
        return coordinator.lock_team(team_id)
    except LockAcquisitionError as error:
        raise DecayEpochIneligibleError("decay_team_not_found") from error


def _latest_team_policy(
    session: Session, team_id: UUID
) -> tuple[TeamPolicy, DecayPolicy]:
    policy = session.scalar(
        select(TeamPolicy)
        .where(TeamPolicy.team_id == team_id)
        .order_by(TeamPolicy.version.desc())
        .limit(1)
    )
    if policy is None:
        raise DecayEpochIneligibleError("decay_team_policy_missing")
    if (
        isinstance(policy.version, bool)
        or not isinstance(policy.version, int)
        or policy.version <= 0
        or isinstance(policy.schema_version, bool)
        or not isinstance(policy.schema_version, int)
        or policy.schema_version not in {1, 2}
    ):
        raise DecayEpochIneligibleError("decay_team_policy_version_invalid")
    try:
        parsed = decay_policy(policy.rules)
    except InvalidPolicyError as error:
        raise DecayEpochIneligibleError(str(error)) from error
    return policy, parsed


def _discover_lock_and_reload_hypotheses(
    session: Session,
    coordinator: CanonicalLockCoordinator,
    team_id: UUID,
) -> list[Hypothesis]:
    discovered = list(
        session.scalars(
            select(Hypothesis)
            .where(Hypothesis.team_id == team_id)
            .order_by(Hypothesis.id)
        )
    )
    thread_ids = sorted({item.thread_id for item in discovered}, key=str)
    hypothesis_ids = sorted((item.id for item in discovered), key=str)
    if thread_ids:
        coordinator.lock_threads(thread_ids)
    if hypothesis_ids:
        coordinator.lock_hypotheses(hypothesis_ids)
    return list(
        session.scalars(
            select(Hypothesis)
            .where(Hypothesis.team_id == team_id)
            .order_by(Hypothesis.id)
            .execution_options(populate_existing=True)
        )
    )


def _hypothesis_created_events(
    session: Session, hypothesis: Hypothesis, *, epoch_id: UUID | None = None
) -> list[Event]:
    statement = select(Event).where(
        Event.type == "hypothesis_created",
        Event.payload["hypothesis_id"].astext == str(hypothesis.id),
        Event.payload["team_id"].astext == str(hypothesis.team_id),
    )
    if epoch_id is not None:
        statement = statement.where(
            Event.payload["epoch_id"].astext == str(epoch_id)
        )
    return list(
        session.scalars(
            statement.order_by(Event.created_at, Event.id)
        )
    )


def _event_anchor_time(event: Event) -> datetime:
    payload = event.payload
    accepted_at = payload.get("accepted_at") if isinstance(payload, dict) else None
    if (
        not isinstance(accepted_at, str)
        or not is_canonical_decay_timestamp(accepted_at)
    ):
        raise DecayAnchorUnavailableError("decay_anchor_unavailable")
    try:
        parsed = datetime.fromisoformat(accepted_at.replace("Z", "+00:00"))
    except ValueError as error:
        raise DecayAnchorUnavailableError("decay_anchor_unavailable") from error
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise DecayAnchorUnavailableError("decay_anchor_unavailable")
    return parsed.astimezone(timezone.utc)


def _valid_band(value: object) -> TypeGuard[ConfidenceBand]:
    return value in {"low", "moderate", "high"}


def _pre_epoch_confidence(
    session: Session, hypothesis: Hypothesis
) -> tuple[str, UUID | None]:
    """Reconcile all pre-genesis confidence changes in append order."""
    changes = list(
        session.scalars(
            select(ConfidenceChange)
            .where(
                ConfidenceChange.team_id == hypothesis.team_id,
                ConfidenceChange.hypothesis_id == hypothesis.id,
            )
            .order_by(ConfidenceChange.created_at, ConfidenceChange.id)
        )
    )
    created_events = _hypothesis_created_events(session, hypothesis)
    if len(created_events) > 1:
        raise DecayEpochBaselineError("decay_epoch_baseline_incomplete")

    if not changes and not created_events:
        if hypothesis.confidence != "low":
            raise DecayEpochBaselineError("decay_epoch_baseline_incomplete")
        return "low", None
    if not created_events:
        raise DecayEpochBaselineError("decay_epoch_baseline_incomplete")

    payload = created_events[0].payload
    if not isinstance(payload, dict):
        raise DecayEpochBaselineError("decay_epoch_baseline_incomplete")
    initial_band = payload.get("confidence")
    if not _valid_band(initial_band):
        raise DecayEpochBaselineError("decay_epoch_baseline_incomplete")
    current_band = initial_band
    ordinal_rows = [row.transition_ordinal for row in changes]
    has_ordinals = any(ordinal is not None for ordinal in ordinal_rows)
    enforce_ordinals = bool(changes) and all(
        isinstance(ordinal, int) and not isinstance(ordinal, bool)
        for ordinal in ordinal_rows
    )
    if has_ordinals and not enforce_ordinals:
        raise DecayEpochBaselineError("decay_epoch_baseline_incomplete")
    if enforce_ordinals:
        changes.sort(key=lambda row: row.transition_ordinal or 0)
    previous_ordinal = 0
    for row in changes:
        if (
            not _valid_band(row.from_confidence)
            or not _valid_band(row.to_confidence)
            or row.from_confidence != current_band
        ):
            raise DecayEpochBaselineError("decay_epoch_baseline_incomplete")
        if enforce_ordinals:
            if row.transition_ordinal != previous_ordinal + 1:
                raise DecayEpochBaselineError("decay_epoch_baseline_incomplete")
            previous_ordinal = row.transition_ordinal or previous_ordinal
        current_band = row.to_confidence
    if current_band != hypothesis.confidence:
        raise DecayEpochBaselineError("decay_epoch_baseline_incomplete")
    last_change_id = changes[-1].id if changes else None
    return current_band, last_change_id


def _latest_evidence_link(
    session: Session, hypothesis: Hypothesis, *, epoch_id: UUID | None = None,
    revision_watermark: int | None = None,
) -> EvidenceLink | None:
    statement = select(EvidenceLink).where(
        EvidenceLink.team_id == hypothesis.team_id,
        EvidenceLink.hypothesis_id == hypothesis.id,
        EvidenceLink.subject_kind == "hypothesis",
        EvidenceLink.stance.in_(("supports", "challenges")),
    )
    if epoch_id is not None:
        statement = statement.where(EvidenceLink.epoch_id == epoch_id)
    if revision_watermark is not None:
        statement = statement.where(
            EvidenceLink.team_revision <= revision_watermark
        )
    return session.scalar(
        statement.order_by(
            EvidenceLink.team_revision.desc(),
            EvidenceLink.accepted_at.desc().nullslast(),
            EvidenceLink.id.desc(),
        ).limit(1)
    )


def _latest_confidence_change(
    session: Session, hypothesis: Hypothesis
) -> ConfidenceChange | None:
    return session.scalar(
        select(ConfidenceChange)
        .where(
            ConfidenceChange.team_id == hypothesis.team_id,
            ConfidenceChange.hypothesis_id == hypothesis.id,
        )
        .order_by(
            ConfidenceChange.transition_ordinal.desc().nullslast(),
            ConfidenceChange.created_at.desc(),
            ConfidenceChange.id.desc(),
        )
        .limit(1)
    )


def reconstruct_hypothesis_history_and_anchor(
    session: Session,
    *,
    team: Team,
    epoch: DecayEpoch,
    hypothesis: Hypothesis,
    revision_watermark: int,
) -> ReconstructedHypothesisHistory:
    """Resolve §4.3 anchor precedence and replay the active-epoch band chain.

    Anchor availability is deliberately checked before confidence replay so a
    missing/corrupt anchor is reported as decay_anchor_unavailable even when
    the corresponding confidence chain is also incomplete.
    """
    if hypothesis.team_id != team.id or hypothesis.status != "active":
        raise DecayManifestIncompleteError("decay_manifest_incomplete")

    evidence = _latest_evidence_link(
        session,
        hypothesis,
        epoch_id=epoch.id,
        revision_watermark=revision_watermark,
    )
    baseline = session.scalar(
        select(DecayEpochBaseline).where(
            DecayEpochBaseline.epoch_id == epoch.id,
            DecayEpochBaseline.hypothesis_id == hypothesis.id,
            DecayEpochBaseline.team_id == team.id,
        )
    )
    created_events = _hypothesis_created_events(
        session, hypothesis, epoch_id=epoch.id
    )

    anchor_kind: Literal[
        "evidence_link", "hypothesis_created_event", "epoch_baseline"
    ]
    anchor_id: UUID
    anchor_at: datetime
    if evidence is not None:
        if (
            evidence.team_revision <= 0
            or evidence.epoch_id != epoch.id
            or evidence.accepted_at is None
            or evidence.stance not in {"supports", "challenges"}
        ):
            raise DecayAnchorUnavailableError("decay_anchor_unavailable")
        anchor_kind = "evidence_link"
        anchor_id = evidence.id
        anchor_at = evidence.accepted_at
    elif baseline is not None:
        if (
            baseline.team_id != team.id
            or baseline.epoch_id != epoch.id
            or baseline.hypothesis_id != hypothesis.id
            or baseline.anchor_kind != "epoch_baseline"
            or baseline.anchor_id != baseline.id
            or baseline.baseline_at is None
            or baseline.baseline_team_revision > revision_watermark
            or not _valid_band(baseline.baseline_confidence)
        ):
            raise DecayAnchorUnavailableError("decay_anchor_unavailable")
        anchor_kind = "epoch_baseline"
        anchor_id = baseline.id
        anchor_at = baseline.baseline_at
    else:
        if len(created_events) != 1:
            raise DecayAnchorUnavailableError("decay_anchor_unavailable")
        created_event = created_events[0]
        payload = created_event.payload
        if (
            not isinstance(payload, dict)
            or payload.get("hypothesis_id") != str(hypothesis.id)
            or payload.get("team_id") != str(team.id)
            or payload.get("epoch_id") != str(epoch.id)
            or payload.get("thread_id") != str(hypothesis.thread_id)
            or payload.get("confidence") != "low"
        ):
            raise DecayAnchorUnavailableError("decay_anchor_unavailable")
        anchor_kind = "hypothesis_created_event"
        anchor_id = created_event.id
        anchor_at = _event_anchor_time(created_event)

    if anchor_at.tzinfo is None or anchor_at.utcoffset() is None:
        raise DecayAnchorUnavailableError("decay_anchor_unavailable")

    if baseline is None:
        if len(created_events) != 1:
            raise DecayManifestIncompleteError("decay_manifest_incomplete")
        created_payload = created_events[0].payload
        if not isinstance(created_payload, dict):
            raise DecayManifestIncompleteError("decay_manifest_incomplete")
        created_team_revision = created_payload.get("team_revision")
        origin_is_valid = (
            created_payload.get("hypothesis_id") == str(hypothesis.id)
            and created_payload.get("team_id") == str(team.id)
            and created_payload.get("thread_id") == str(hypothesis.thread_id)
            and created_payload.get("epoch_id") == str(epoch.id)
            and created_payload.get("epoch_ordinal") == epoch.epoch_ordinal
            and created_payload.get("confidence") == "low"
            and isinstance(created_team_revision, int)
            and not isinstance(created_team_revision, bool)
            and 0 < created_team_revision <= revision_watermark
        )
        if not origin_is_valid:
            if anchor_kind == "hypothesis_created_event":
                raise DecayAnchorUnavailableError("decay_anchor_unavailable")
            raise DecayManifestIncompleteError("decay_manifest_incomplete")
        try:
            origin_at = _event_anchor_time(created_events[0])
        except DecayAnchorUnavailableError:
            if anchor_kind == "hypothesis_created_event":
                raise
            raise DecayManifestIncompleteError(
                "decay_manifest_incomplete"
            ) from None
        if (
            anchor_kind == "hypothesis_created_event"
            and origin_at != anchor_at
        ):
            raise DecayAnchorUnavailableError("decay_anchor_unavailable")

    if baseline is not None:
        if not _valid_band(baseline.baseline_confidence):
            raise DecayManifestIncompleteError("decay_manifest_incomplete")
        current_band: ConfidenceBand = baseline.baseline_confidence
        previous_ordinal = 0
        last_change_id = baseline.last_included_confidence_change_id
        if last_change_id is not None:
            previous_change = session.get(ConfidenceChange, last_change_id)
            if (
                previous_change is None
                or previous_change.team_id != team.id
                or previous_change.hypothesis_id != hypothesis.id
                or previous_change.to_confidence != baseline.baseline_confidence
                or previous_change.team_revision > baseline.baseline_team_revision
            ):
                raise DecayManifestIncompleteError("decay_manifest_incomplete")
            # Legacy pre-genesis rows had no ordinal. New epoch-tracked rows
            # continue their sequence at one after that legacy history.
            previous_ordinal = previous_change.transition_ordinal or 0
    else:
        current_band = "low"
        previous_ordinal = 0
        last_change_id = None

    changes = list(
        session.scalars(
            select(ConfidenceChange)
            .where(
                ConfidenceChange.team_id == team.id,
                ConfidenceChange.hypothesis_id == hypothesis.id,
                ConfidenceChange.epoch_id == epoch.id,
                ConfidenceChange.team_revision <= revision_watermark,
            )
            .order_by(
                ConfidenceChange.transition_ordinal,
                ConfidenceChange.team_revision,
                ConfidenceChange.id,
            )
        )
    )
    for change in changes:
        if (
            change.transition_ordinal is None
            or change.team_revision <= 0
            or change.accepted_at is None
            or change.transition_ordinal != previous_ordinal + 1
            or change.from_confidence != current_band
            or not _valid_band(change.to_confidence)
        ):
            raise DecayManifestIncompleteError("decay_manifest_incomplete")
        current_band = change.to_confidence
        previous_ordinal = change.transition_ordinal
        last_change_id = change.id

    if current_band != hypothesis.confidence:
        raise DecayManifestIncompleteError("decay_manifest_incomplete")

    latest_confidence = _latest_confidence_change(session, hypothesis)
    if (
        latest_confidence is not None
        and latest_confidence.team_revision > revision_watermark
    ):
        latest_confidence_id = last_change_id
    else:
        latest_confidence_id = (
            latest_confidence.id if latest_confidence is not None else last_change_id
        )
    entry = DecayManifestEntry(
        hypothesis_id=hypothesis.id,
        thread_id=hypothesis.thread_id,
        baseline_id=baseline.id if baseline is not None else None,
        anchor_kind=anchor_kind,
        anchor_id=anchor_id,
        anchor_at=format_decay_timestamp(anchor_at),
        last_eligible_evidence_link_id=evidence.id if evidence is not None else None,
        last_confidence_change_id=latest_confidence_id,
        last_transition_ordinal=previous_ordinal or None,
        reconstructed_confidence=current_band,
    )
    return ReconstructedHypothesisHistory(entry=entry, baseline=baseline)


def _provenance_for_baseline(
    session: Session, hypothesis: Hypothesis
) -> tuple[UUID | None, UUID | None]:
    evidence = _latest_evidence_link(session, hypothesis)
    change = _latest_confidence_change(session, hypothesis)
    return (
        evidence.id if evidence is not None else None,
        change.id if change is not None else None,
    )


def _create_epoch_baselines(
    session: Session,
    *,
    team: Team,
    epoch_id: UUID,
    hypotheses: list[Hypothesis],
    baseline_at: datetime,
    baseline_team_revision: int,
    confidence_by_hypothesis: dict[UUID, str],
) -> None:
    for hypothesis in hypotheses:
        if hypothesis.status != "active":
            continue
        evidence_id, confidence_change_id = _provenance_for_baseline(
            session, hypothesis
        )
        baseline_id = uuid4()
        session.add(
            DecayEpochBaseline(
                id=baseline_id,
                team_id=team.id,
                epoch_id=epoch_id,
                hypothesis_id=hypothesis.id,
                baseline_confidence=confidence_by_hypothesis[hypothesis.id],
                baseline_team_revision=baseline_team_revision,
                baseline_at=baseline_at,
                anchor_kind="epoch_baseline",
                anchor_id=baseline_id,
                last_included_evidence_link_id=evidence_id,
                last_included_confidence_change_id=confidence_change_id,
                created_at=baseline_at,
            )
        )


def _epoch_created_event(
    *,
    team: Team,
    epoch: DecayEpoch,
    operator_id: str,
    created_at: datetime,
) -> DecayEvent:
    return DecayEvent(
        id=uuid4(),
        team_id=team.id,
        epoch_id=epoch.id,
        type="decay_epoch_created",
        payload={
            "schema_version": 1,
            "team_id": str(team.id),
            "epoch_id": str(epoch.id),
            "epoch_ordinal": epoch.epoch_ordinal,
            "predecessor_epoch_id": (
                str(epoch.predecessor_epoch_id)
                if epoch.predecessor_epoch_id is not None else None
            ),
            "transition_kind": epoch.transition_kind,
            "transition_key": epoch.transition_key,
            "policy_version": epoch.policy_version,
            "algorithm_version": epoch.algorithm_version,
            "baseline_team_revision": epoch.baseline_team_revision,
            "origin_at": format_decay_timestamp(epoch.origin_at),
            "operator_id": operator_id,
        },
        created_at=created_at,
    )


def bootstrap_decay_epoch(
    session: Session,
    *,
    principal: object,
    team_id: UUID,
    algorithm_version: str = DECAY_ALGORITHM_VERSION,
) -> DecayEpochResult:
    """Create the one genesis epoch and its complete active-Hypothesis baseline."""
    _require_active_read_committed_transaction(session)
    operator_id = _operator_context(
        principal, team_id=team_id, action="bootstrap_decay_epoch"
    )
    algorithm = _validate_algorithm_version(algorithm_version)
    coordinator = CanonicalLockCoordinator(session)
    team = _locked_team(coordinator, team_id)
    if team.status != "active":
        raise DecayEpochIneligibleError("decay_team_not_active")

    hypotheses = _discover_lock_and_reload_hypotheses(
        session, coordinator, team_id
    )
    genesis = session.scalar(
        select(DecayEpoch).where(
            DecayEpoch.team_id == team_id,
            DecayEpoch.transition_kind == "genesis",
        )
    )
    if genesis is not None:
        if genesis.algorithm_version != algorithm:
            raise DecayEpochConflictError("decay_genesis_algorithm_conflict")
        active_ids = {
            item.id
            for item in hypotheses
            if item.status == "active" and item.created_at <= genesis.origin_at
        }
        baseline_rows = list(
            session.scalars(
                select(DecayEpochBaseline).where(
                    DecayEpochBaseline.epoch_id == genesis.id,
                    DecayEpochBaseline.team_id == team_id,
                )
            )
        )
        baseline_ids = {row.hypothesis_id for row in baseline_rows}
        hypothesis_by_id = {item.id: item for item in hypotheses}
        if (
            not active_ids.issubset(baseline_ids)
            or any(
                row.hypothesis_id not in hypothesis_by_id
                or row.baseline_team_revision != genesis.baseline_team_revision
                or row.baseline_at != genesis.origin_at
                or row.anchor_kind != "epoch_baseline"
                or row.anchor_id != row.id
                for row in baseline_rows
            )
        ):
            raise DecayEpochBaselineError("decay_epoch_baseline_incomplete")
        active = session.scalar(
            select(DecayEpoch).where(
                DecayEpoch.team_id == team_id, DecayEpoch.status == "active"
            )
        )
        if active is None:
            raise DecayEpochConflictError("decay_active_epoch_missing")
        return DecayEpochResult(
            team_id=team_id,
            epoch_id=genesis.id,
            epoch_ordinal=genesis.epoch_ordinal,
            replayed=True,
        )

    if session.scalar(
        select(DecayEpoch.id).where(
            DecayEpoch.team_id == team_id, DecayEpoch.status == "active"
        )
    ) is not None:
        raise DecayEpochConflictError("decay_genesis_active_epoch_inconsistent")

    policy, _ = _latest_team_policy(session, team_id)
    if not isinstance(team.world_memory_revision, int) or isinstance(
        team.world_memory_revision, bool
    ) or team.world_memory_revision < 0:
        raise DecayEpochBaselineError("decay_epoch_baseline_incomplete")

    confidence_by_hypothesis: dict[UUID, str] = {}
    for hypothesis in hypotheses:
        if hypothesis.status not in {"active", "superseded", "rejected"}:
            raise DecayEpochBaselineError("decay_epoch_baseline_incomplete")
        if hypothesis.status == "active":
            confidence, _ = _pre_epoch_confidence(session, hypothesis)
            confidence_by_hypothesis[hypothesis.id] = confidence

    origin_at = _database_clock_timestamp(session)
    epoch_id = uuid4()
    epoch = DecayEpoch(
        id=epoch_id,
        team_id=team.id,
        epoch_ordinal=1,
        predecessor_epoch_id=None,
        transition_kind="genesis",
        transition_key=f"genesis:{algorithm}",
        policy_version=policy.version,
        algorithm_version=algorithm,
        baseline_team_revision=team.world_memory_revision,
        origin_at=origin_at,
        last_clock_at=origin_at,
        clock_rebase_generation=0,
        status="active",
        created_by_actor=operator_id,
        created_at=origin_at,
    )
    session.add(epoch)
    session.flush()
    _create_epoch_baselines(
        session,
        team=team,
        epoch_id=epoch.id,
        hypotheses=hypotheses,
        baseline_at=origin_at,
        baseline_team_revision=team.world_memory_revision,
        confidence_by_hypothesis=confidence_by_hypothesis,
    )
    session.add(
        _epoch_created_event(
            team=team, epoch=epoch, operator_id=operator_id, created_at=origin_at
        )
    )
    session.flush()
    return DecayEpochResult(
        team_id=team.id,
        epoch_id=epoch.id,
        epoch_ordinal=epoch.epoch_ordinal,
        replayed=False,
    )


def transition_decay_epoch(
    session: Session,
    *,
    principal: object,
    team_id: UUID,
    transition_kind: Literal["policy_change", "algorithm_change"],
    algorithm_version: str = DECAY_ALGORITHM_VERSION,
) -> DecayEpochResult:
    """Supersede the active epoch and create a complete successor baseline."""
    _require_active_read_committed_transaction(session)
    if transition_kind not in {"policy_change", "algorithm_change"}:
        raise DecayEpochConflictError("decay_transition_kind_invalid")
    operator_id = _operator_context(
        principal, team_id=team_id, action="transition_decay_epoch"
    )
    algorithm = _validate_algorithm_version(algorithm_version)
    coordinator = CanonicalLockCoordinator(session)
    team = _locked_team(coordinator, team_id)
    if team.status != "active":
        raise DecayEpochIneligibleError("decay_team_not_active")

    old_epoch = session.scalar(
        select(DecayEpoch).where(
            DecayEpoch.team_id == team_id, DecayEpoch.status == "active"
        )
    )
    if old_epoch is None:
        raise DecayEpochIneligibleError("decay_active_epoch_missing")
    latest_policy, latest_decay_policy = _latest_team_policy(session, team_id)

    # A request repeated after its commit sees the just-created successor as
    # active. Return it without generating a second transition.
    predecessor = (
        session.get(DecayEpoch, old_epoch.predecessor_epoch_id)
        if old_epoch.predecessor_epoch_id is not None
        else None
    )
    predecessor_policy = (
        session.scalar(
            select(TeamPolicy).where(
                TeamPolicy.team_id == team_id,
                TeamPolicy.version == predecessor.policy_version,
            )
        )
        if predecessor is not None
        else None
    )
    if predecessor is not None:
        predecessor_policy_changed = (
            predecessor_policy is not None
            and latest_policy.rules != predecessor_policy.rules
        )
        replay_matches = (
            transition_kind == "policy_change"
            and old_epoch.transition_kind == "policy_change"
            and old_epoch.policy_version == latest_policy.version
            and old_epoch.algorithm_version == predecessor.algorithm_version
            and (
                old_epoch.policy_version > predecessor.policy_version
                or predecessor_policy_changed
            )
        ) or (
            transition_kind == "algorithm_change"
            and old_epoch.transition_kind == "algorithm_change"
            and old_epoch.algorithm_version == algorithm
            and old_epoch.policy_version == latest_policy.version
        )
        if replay_matches:
            return DecayEpochResult(
                team_id=team_id,
                epoch_id=old_epoch.id,
                epoch_ordinal=old_epoch.epoch_ordinal,
                replayed=True,
            )

    old_policy = session.scalar(
        select(TeamPolicy).where(
            TeamPolicy.team_id == team_id,
            TeamPolicy.version == old_epoch.policy_version,
        )
    )
    if old_policy is None:
        raise DecayEpochBaselineError("decay_epoch_baseline_incomplete")
    try:
        old_decay_policy = decay_policy(old_policy.rules)
    except InvalidPolicyError as error:
        raise DecayEpochBaselineError("decay_epoch_baseline_incomplete") from error

    if transition_kind == "policy_change":
        if (
            latest_policy.version <= old_epoch.policy_version
            and latest_policy.rules == old_policy.rules
            and latest_decay_policy == old_decay_policy
        ):
            raise DecayEpochConflictError("decay_policy_transition_not_changed")
        next_policy_version = latest_policy.version
        next_algorithm_version = old_epoch.algorithm_version
    else:
        if algorithm == old_epoch.algorithm_version:
            raise DecayEpochConflictError("decay_algorithm_transition_not_changed")
        next_policy_version = latest_policy.version
        next_algorithm_version = algorithm

    hypotheses = _discover_lock_and_reload_hypotheses(
        session, coordinator, team_id
    )
    now = _database_clock_timestamp(session)
    if now < old_epoch.last_clock_at:
        raise DecayClockRegressedError("decay_clock_before_high_water")

    active_hypotheses = [item for item in hypotheses if item.status == "active"]
    confidence_by_hypothesis: dict[UUID, str] = {}
    for hypothesis in hypotheses:
        if hypothesis.status not in {"active", "superseded", "rejected"}:
            raise DecayEpochBaselineError("decay_epoch_baseline_incomplete")
        if hypothesis.status == "active":
            try:
                reconstructed = reconstruct_hypothesis_history_and_anchor(
                    session,
                    team=team,
                    epoch=old_epoch,
                    hypothesis=hypothesis,
                    revision_watermark=team.world_memory_revision,
                )
            except (DecayAnchorUnavailableError, DecayManifestIncompleteError) as error:
                raise DecayEpochBaselineError(
                    "decay_epoch_baseline_incomplete"
                ) from error
            confidence_by_hypothesis[hypothesis.id] = (
                reconstructed.entry.reconstructed_confidence
            )

    transition_key = (
        f"{old_epoch.id}:{transition_kind}:{next_policy_version}:"
        f"{next_algorithm_version}"
    )
    existing = session.scalar(
        select(DecayEpoch).where(
            DecayEpoch.team_id == team_id,
            DecayEpoch.predecessor_epoch_id == old_epoch.id,
            DecayEpoch.transition_kind == transition_kind,
            DecayEpoch.policy_version == next_policy_version,
            DecayEpoch.algorithm_version == next_algorithm_version,
        )
    )
    if existing is not None:
        if existing.status != "active":
            raise DecayEpochConflictError("decay_transition_replay_not_active")
        return DecayEpochResult(
            team_id=team_id,
            epoch_id=existing.id,
            epoch_ordinal=existing.epoch_ordinal,
            replayed=True,
        )

    old_epoch.status = "superseded"
    session.flush()
    successor = DecayEpoch(
        id=uuid4(),
        team_id=team_id,
        epoch_ordinal=old_epoch.epoch_ordinal + 1,
        predecessor_epoch_id=old_epoch.id,
        transition_kind=transition_kind,
        transition_key=transition_key,
        policy_version=next_policy_version,
        algorithm_version=next_algorithm_version,
        baseline_team_revision=team.world_memory_revision,
        origin_at=now,
        last_clock_at=now,
        clock_rebase_generation=0,
        status="active",
        created_by_actor=operator_id,
        created_at=now,
    )
    session.add(successor)
    session.flush()
    _create_epoch_baselines(
        session,
        team=team,
        epoch_id=successor.id,
        hypotheses=active_hypotheses,
        baseline_at=now,
        baseline_team_revision=team.world_memory_revision,
        confidence_by_hypothesis=confidence_by_hypothesis,
    )
    session.add(
        _epoch_created_event(
            team=team, epoch=successor, operator_id=operator_id, created_at=now
        )
    )
    session.flush()
    return DecayEpochResult(
        team_id=team_id,
        epoch_id=successor.id,
        epoch_ordinal=successor.epoch_ordinal,
        replayed=False,
    )


def rebase_decay_epoch_clock(
    session: Session,
    *,
    principal: object,
    team_id: UUID,
    reason: str,
) -> DecayEpochResult:
    """Explicitly rebase a regressed epoch clock with immutable operator evidence."""
    _require_active_read_committed_transaction(session)
    operator_id = _operator_context(
        principal, team_id=team_id, action="rebase_decay_epoch_clock"
    )
    if (
        not isinstance(reason, str)
        or not reason
        or reason != reason.strip()
        or len(reason) > 255
    ):
        raise DecayEpochProtocolError("decay_clock_rebase_reason_invalid")
    team = _locked_team(CanonicalLockCoordinator(session), team_id)
    if team.status != "active":
        raise DecayEpochIneligibleError("decay_team_not_active")
    epoch = session.scalar(
        select(DecayEpoch).where(
            DecayEpoch.team_id == team_id, DecayEpoch.status == "active"
        )
    )
    if epoch is None:
        raise DecayEpochIneligibleError("decay_active_epoch_missing")
    rebased_at = _database_clock_timestamp(session)
    previous_last_clock_at = epoch.last_clock_at
    previous_generation = epoch.clock_rebase_generation
    epoch.last_clock_at = rebased_at
    epoch.clock_rebase_generation += 1
    session.flush()
    event = DecayEvent(
        id=uuid4(),
        team_id=team.id,
        epoch_id=epoch.id,
        type="decay_epoch_clock_rebased",
        payload={
            "schema_version": 1,
            "team_id": str(team.id),
            "epoch_id": str(epoch.id),
            "epoch_ordinal": epoch.epoch_ordinal,
            "previous_last_clock_at": format_decay_timestamp(previous_last_clock_at),
            "new_last_clock_at": format_decay_timestamp(rebased_at),
            "previous_generation": previous_generation,
            "new_generation": epoch.clock_rebase_generation,
            "reason": reason,
            "operator_id": operator_id,
            "rebased_at": format_decay_timestamp(rebased_at),
        },
        created_at=rebased_at,
    )
    session.add(event)
    session.flush()
    return DecayEpochResult(
        team_id=team.id,
        epoch_id=epoch.id,
        epoch_ordinal=epoch.epoch_ordinal,
        replayed=False,
    )
