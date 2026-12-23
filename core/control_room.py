"""Session-bound Task creation authority for supported application workflows."""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Literal
from uuid import UUID, uuid4

from pydantic import ValidationError
from sqlalchemy import func, select, text
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, sessionmaker

from core.database_locking import CanonicalLockCoordinator, LockAcquisitionError
from core.decay import (
    DecayClockRegressedError,
    DecayEpochIneligibleError,
    DecayManifestIncompleteError,
    _database_clock_timestamp,
    _latest_team_policy,
    _operator_context,
    reconstruct_hypothesis_history_and_anchor,
)
from core.decay_identity import (
    DECAY_ALGORITHM_VERSION,
    DECAY_ALLOWED_WRITES,
    DECAY_LIMIT_PROFILE_VERSION,
    DECAY_MANIFEST_SCHEMA_VERSION,
    DECAY_MAX_HISTORY_ROWS,
    DECAY_MAX_HYPOTHESES,
    DECAY_MAX_TRANSACTION_DURATION_MS,
    DECAY_REQUEST_EVENT_TYPE,
    DECAY_TASK_TYPE,
    DecayIdentityError,
    DecayManifestEnvelope,
    ManualDecayTaskRequest,
    ScheduleSlotDecayTaskRequest,
    build_decay_envelope_integrity_hash,
    build_decay_semantic_request_fingerprint,
    canonical_decay_task_id,
    decay_request_identity,
    parse_decay_manifest_bytes,
    semantic_manifest_hash,
    serialize_decay_manifest,
)
from core.decay_identity import (
    build_request_event_payload as build_decay_request_event_payload,
)
from core.decay_identity import (
    parse_request_event_payload as parse_decay_request_event_payload,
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
)
from core.operator_approval import (
    OperatorApprovalValidationError,
    canonical_operator_identity,
)
from core.snapshot_store import SnapshotIntegrityError, SnapshotStore
from core.triage_creation import (
    TriageSignalMatchingPins,
    TriageSignalTaskConflict,
    TriageSignalTaskCorrupt,
    TriageSignalTaskIneligible,
    TriageSignalTaskProtocolError,
    TriageSignalTaskRequest,
    TriageSignalTaskResult,
    TriageSignalTaskValidationError,
    build_request_event_payload,
    build_request_fingerprint,
    is_canonical_as_of,
    is_canonical_uuid,
    is_sha256,
    matching_pins_hash,
    matching_pins_payload,
    request_event_payload_keys,
    request_event_type,
    require_matching_pins,
)
from core.triage_identity import (
    TRIAGE_IDENTITY_VERSION,
    TRIAGE_TASK_TYPE,
    canonical_triage_task_id,
)


def _create_task(
    session: Session,
    *,
    task_id: UUID,
    team_id: UUID,
    task_type: str,
    policy_version: int,
    allowed_writes: list[str],
    budget: dict[str, Any],
    max_attempts: int,
    objective_id: UUID | None = None,
    plan_id: UUID | None = None,
    plan_action_id: UUID | None = None,
    request_event_type: str | None = None,
    request_event_payload: dict[str, Any] | None = None,
    flush: bool = True,
) -> Task:
    if (request_event_type is None) != (request_event_payload is None):
        raise ValueError("request_event_type_and_payload_must_be_provided_together")

    task = Task(
        id=task_id,
        team_id=team_id,
        task_type=task_type,
        status="pending",
        attempt_count=0,
        policy_version=policy_version,
        objective_id=objective_id,
        plan_id=plan_id,
        plan_action_id=plan_action_id,
        allowed_writes=list(allowed_writes),
        budget=dict(budget),
        completed_at=None,
        max_attempts=max_attempts,
    )
    session.add(task)
    if flush:
        session.flush()
    if request_event_type is not None and request_event_payload is not None:
        session.add(
            Event(
                id=uuid4(),
                task_id=task_id,
                type=request_event_type,
                payload=request_event_payload,
                created_at=datetime.now(timezone.utc),
            )
        )
        session.flush()
    return task


def create_update_thread_task(
    session: Session,
    *,
    task_id: UUID,
    team_id: UUID,
    policy_version: int,
    event_payload: dict[str, Any],
    budget: dict[str, Any] | None = None,
) -> UUID | None:
    from core.update_thread import (
        ALLOWED_WRITES,
        MAX_ATTEMPTS,
        REQUEST_EVENT_TYPE,
        TASK_BUDGET,
        TASK_TYPE,
        _valid_update_thread_budget,
    )

    if budget is None:
        task_budget = dict(TASK_BUDGET)
    else:
        if not _valid_update_thread_budget(budget):
            raise ValueError("update_thread_task_budget_invalid")
        task_budget = dict(budget)

    inserted_id = session.scalar(
        pg_insert(Task)
        .values(
            id=task_id,
            team_id=team_id,
            task_type=TASK_TYPE,
            status="pending",
            attempt_count=0,
            policy_version=policy_version,
            objective_id=None,
            plan_id=None,
            plan_action_id=None,
            allowed_writes=list(ALLOWED_WRITES),
            budget=task_budget,
            completed_at=None,
            max_attempts=MAX_ATTEMPTS,
        )
        .on_conflict_do_nothing(index_elements=[Task.id])
        .returning(Task.id)
    )
    if inserted_id is not None:
        session.add(
            Event(
                id=uuid4(),
                task_id=task_id,
                type=REQUEST_EVENT_TYPE,
                payload=event_payload,
                created_at=datetime.now(timezone.utc),
            )
        )
        session.flush()
    return inserted_id


def create_approve_learning_change_task(
    session: Session,
    *,
    task_id: UUID,
    team_id: UUID,
    policy_version: int,
    event_payload: dict[str, Any],
) -> UUID | None:
    inserted_id = session.scalar(
        pg_insert(Task)
        .values(
            id=task_id,
            team_id=team_id,
            task_type="approve_learning_change",
            status="pending",
            attempt_count=0,
            policy_version=policy_version,
            objective_id=None,
            plan_id=None,
            plan_action_id=None,
            allowed_writes=["LearningChange", "KnowledgeItem"],
            budget={"max_tool_calls": 0, "max_cost_usd": 0.0},
            completed_at=None,
            max_attempts=3,
        )
        .on_conflict_do_nothing(index_elements=[Task.id])
        .returning(Task.id)
    )
    if inserted_id is not None:
        session.add(
            Event(
                id=uuid4(),
                task_id=task_id,
                type="operator_task_requested",
                payload=event_payload,
                created_at=datetime.now(timezone.utc),
            )
        )
        session.flush()
    return inserted_id


def create_operator_update_task(
    session: Session,
    *,
    task_id: UUID,
    team_id: UUID,
    policy_version: int,
    event_payload: dict[str, Any],
    allowed_writes: list[str] | None = None,
) -> UUID | None:
    from core.world_memory import (
        ALLOWED_WRITES,
        MAX_ATTEMPTS,
        REQUEST_EVENT_TYPE,
        TASK_BUDGET,
        TASK_TYPE,
    )

    inserted_id = session.scalar(
        pg_insert(Task)
        .values(
            id=task_id,
            team_id=team_id,
            task_type=TASK_TYPE,
            status="pending",
            attempt_count=0,
            policy_version=policy_version,
            objective_id=None,
            plan_id=None,
            plan_action_id=None,
            allowed_writes=list(
                ALLOWED_WRITES if allowed_writes is None else allowed_writes
            ),
            budget=dict(TASK_BUDGET),
            completed_at=None,
            max_attempts=MAX_ATTEMPTS,
        )
        .on_conflict_do_nothing(index_elements=[Task.id])
        .returning(Task.id)
    )
    if inserted_id is not None:
        session.add(
            Event(
                id=uuid4(),
                task_id=task_id,
                type=REQUEST_EVENT_TYPE,
                payload=event_payload,
                created_at=datetime.now(timezone.utc),
            )
        )
        session.flush()
    return inserted_id



def insert_activate_team_task(
    session: Session,
    *,
    task_id: UUID,
    team_id: UUID,
    policy_version: int,
    request_event_id: UUID,
    event_payload: dict[str, object],
) -> UUID | None:
    """Insert one pending activation Task and its request Event atomically."""
    from core.team_activation import (
        ALLOWED_WRITES,
        MAX_ATTEMPTS,
        REQUEST_EVENT_TYPE,
        TASK_BUDGET,
        TASK_TYPE,
    )

    inserted_id = session.scalar(
        pg_insert(Task)
        .values(
            id=task_id,
            team_id=team_id,
            task_type=TASK_TYPE,
            status="pending",
            attempt_count=0,
            policy_version=policy_version,
            objective_id=None,
            plan_id=None,
            plan_action_id=None,
            allowed_writes=list(ALLOWED_WRITES),
            budget=dict(TASK_BUDGET),
            completed_at=None,
            max_attempts=MAX_ATTEMPTS,
        )
        .on_conflict_do_nothing(index_elements=[Task.id])
        .returning(Task.id)
    )
    if inserted_id is not None:
        session.add(
            Event(
                id=request_event_id,
                task_id=task_id,
                type=REQUEST_EVENT_TYPE,
                payload=event_payload,
                created_at=datetime.now(timezone.utc),
            )
        )
        session.flush()
    return inserted_id

def create_ingest_source_task(
    session: Session,
    *,
    team_id: UUID,
    objective_id: UUID,
    plan_id: UUID,
    plan_action_id: UUID,
    policy_version: int,
) -> Task:
    return _create_task(
        session,
        task_id=uuid4(),
        team_id=team_id,
        task_type="ingest_source",
        policy_version=policy_version,
        objective_id=objective_id,
        plan_id=plan_id,
        plan_action_id=plan_action_id,
        allowed_writes=["Signal"],
        budget={
            "max_tool_calls": 0,
            "max_cost_usd": 0.0,
            "deadline_seconds": 60,
        },
        max_attempts=3,
        flush=False,
    )


def create_assess_knowledge_quality_task(
    session: Session,
    *,
    task_id: UUID,
    team_id: UUID,
    policy_version: int,
    event_payload: dict[str, Any],
) -> Task:
    from core.knowledge_quality import (
        ALLOWED_WRITES,
        REQUEST_EVENT_TYPE,
        TASK_BUDGET,
        TASK_MAX_ATTEMPTS,
        TASK_TYPE,
    )

    return _create_task(
        session,
        task_id=task_id,
        team_id=team_id,
        task_type=TASK_TYPE,
        policy_version=policy_version,
        allowed_writes=ALLOWED_WRITES,
        budget=TASK_BUDGET,
        max_attempts=TASK_MAX_ATTEMPTS,
        request_event_type=REQUEST_EVENT_TYPE,
        request_event_payload=event_payload,
    )


def create_assess_knowledge_revalidation_task(
    session: Session,
    *,
    task_id: UUID,
    team_id: UUID,
    policy_version: int,
    event_payload: dict[str, Any],
) -> Task:
    from core.knowledge_revalidation import (
        ALLOWED_WRITES,
        REQUEST_EVENT_TYPE,
        TASK_BUDGET,
        TASK_MAX_ATTEMPTS,
        TASK_TYPE,
    )

    return _create_task(
        session,
        task_id=task_id,
        team_id=team_id,
        task_type=TASK_TYPE,
        policy_version=policy_version,
        allowed_writes=ALLOWED_WRITES,
        budget=TASK_BUDGET,
        max_attempts=TASK_MAX_ATTEMPTS,
        request_event_type=REQUEST_EVENT_TYPE,
        request_event_payload=event_payload,
    )


def create_assess_knowledge_lifecycle_task(
    session: Session,
    *,
    task_id: UUID,
    team_id: UUID,
    policy_version: int,
    event_payload: dict[str, Any],
) -> Task:
    from core.knowledge_lifecycle import (
        ALLOWED_WRITES,
        REQUEST_EVENT_TYPE,
        TASK_BUDGET,
        TASK_MAX_ATTEMPTS,
        TASK_TYPE,
    )

    return _create_task(
        session,
        task_id=task_id,
        team_id=team_id,
        task_type=TASK_TYPE,
        policy_version=policy_version,
        allowed_writes=ALLOWED_WRITES,
        budget=TASK_BUDGET,
        max_attempts=TASK_MAX_ATTEMPTS,
        request_event_type=REQUEST_EVENT_TYPE,
        request_event_payload=event_payload,
    )


def create_evaluate_outcome_task(
    session: Session,
    *,
    task_id: UUID,
    team_id: UUID,
    policy_version: int,
    event_payload: dict[str, Any],
) -> Task:
    from core.task_runtime import (
        _EVALUATION_ALLOWED_WRITES,
        _EVALUATION_MAX_ATTEMPTS,
        _EVALUATION_REQUEST_EVENT_TYPE,
        _EVALUATION_TASK_TYPE,
        _R6G_EVALUATION_BUDGET,
    )

    return _create_task(
        session,
        task_id=task_id,
        team_id=team_id,
        task_type=_EVALUATION_TASK_TYPE,
        policy_version=policy_version,
        allowed_writes=_EVALUATION_ALLOWED_WRITES,
        budget=_R6G_EVALUATION_BUDGET,
        max_attempts=_EVALUATION_MAX_ATTEMPTS,
        request_event_type=_EVALUATION_REQUEST_EVENT_TYPE,
        request_event_payload=event_payload,
    )


_TRIAGE_TASK_BUDGET = {
    "max_tool_calls": 0,
    "max_cost_usd": 0.0,
    "deadline_seconds": 60,
}
_TRIAGE_REQUESTED_EVENT_TYPE = request_event_type()


def _triage_operator_context(principal: object) -> tuple[UUID, str]:
    from core.operator_application import (
        InvalidOperatorPrincipal,
        OperatorGrant,
        OperatorNotAuthorized,
        TrustedOperatorPrincipal,
    )

    if not isinstance(principal, TrustedOperatorPrincipal):
        raise InvalidOperatorPrincipal("trusted_operator_principal_required")
    if not isinstance(principal.grants, frozenset) or any(
        not isinstance(grant, OperatorGrant) for grant in principal.grants
    ):
        raise InvalidOperatorPrincipal("invalid_operator_grants")
    try:
        principal_identity = canonical_operator_identity(
            principal.issuer, principal.subject
        )
    except OperatorApprovalValidationError as error:
        raise InvalidOperatorPrincipal(error.reason) from error
    if len(principal_identity) > 255:
        raise InvalidOperatorPrincipal("operator_identity_too_long")

    triage_grants = [
        grant for grant in principal.grants if grant.action == TRIAGE_TASK_TYPE
    ]
    if len(triage_grants) != 1:
        raise OperatorNotAuthorized("triage_signal_grant_count_invalid")
    team_id = triage_grants[0].team_id
    if not isinstance(team_id, UUID):
        raise InvalidOperatorPrincipal("invalid_triage_signal_grant_team")
    return team_id, principal_identity


def _triage_team_policy(
    session: Session, team_id: UUID, signal: Signal
) -> TeamPolicy:
    policy = session.scalar(
        select(TeamPolicy)
        .where(TeamPolicy.team_id == team_id)
        .order_by(TeamPolicy.version.desc())
        .limit(1)
    )
    if policy is None:
        raise TriageSignalTaskIneligible("triage_team_policy_missing")
    if (
        isinstance(policy.version, bool)
        or not isinstance(policy.version, int)
        or policy.version <= 0
        or isinstance(policy.schema_version, bool)
        or not isinstance(policy.schema_version, int)
        or policy.schema_version not in {1, 2}
    ):
        raise TriageSignalTaskCorrupt("triage_team_policy_version_invalid")
    if not isinstance(policy.rules, dict):
        raise TriageSignalTaskCorrupt("triage_team_policy_rules_malformed")
    sources = policy.rules.get("sources")
    if not isinstance(sources, list) or not sources:
        raise TriageSignalTaskCorrupt("triage_team_policy_sources_malformed")

    allowed = False
    for source in sources:
        if not isinstance(source, dict):
            raise TriageSignalTaskCorrupt(
                "triage_team_policy_source_entry_malformed"
            )
        origin_url = source.get("origin_url")
        source_type = source.get("source_type")
        if (
            not isinstance(origin_url, str)
            or not origin_url
            or not isinstance(source_type, str)
            or not source_type
        ):
            raise TriageSignalTaskCorrupt(
                "triage_team_policy_source_entry_malformed"
            )
        if (
            origin_url == signal.origin_url
            and source_type == signal.source_type
        ):
            allowed = True
    if not allowed:
        raise TriageSignalTaskIneligible(
            "triage_signal_source_not_in_greatest_team_policy"
        )
    return policy


def _validate_triage_signal(team: Team, signal: Signal) -> None:
    if not isinstance(team.domain, str) or not team.domain.strip():
        raise TriageSignalTaskIneligible("triage_team_domain_missing")
    if signal.domain != team.domain:
        raise TriageSignalTaskIneligible("triage_signal_team_domain_mismatch")
    if (
        not isinstance(signal.origin_url, str)
        or not signal.origin_url
        or not isinstance(signal.source_type, str)
        or not signal.source_type
        or not isinstance(signal.snapshot_ref, str)
        or not signal.snapshot_ref
        or not is_sha256(signal.content_hash)
    ):
        raise TriageSignalTaskCorrupt("triage_signal_snapshot_identity_invalid")


def _require_post_cutover_intake_witness(
    session: Session, team_id: UUID, signal: Signal
) -> None:
    witness = session.scalar(
        select(Event.id)
        .join(Task, Event.task_id == Task.id)
        .where(
            Task.team_id == team_id,
            Task.task_type == "ingest_source",
            Event.type.in_(("signal_ingested", "fetch_no_change")),
            Event.intake_witness_version == 1,
            Event.payload["signal_id"].astext == str(signal.id),
            Event.payload["snapshot_ref"].astext == signal.snapshot_ref,
        )
        .limit(1)
    )
    if witness is None:
        raise TriageSignalTaskIneligible(
            "triage_signal_post_cutover_intake_witness_missing"
        )


def _validate_triage_task_envelope(
    task: Task, *, task_id: UUID, team_id: UUID, signal_id: UUID
) -> None:
    budget = task.budget
    valid_budget = (
        isinstance(budget, dict)
        and budget.get("max_tool_calls") == 0
        and type(budget.get("max_tool_calls")) is int
        and budget.get("max_cost_usd") == 0.0
        and type(budget.get("max_cost_usd")) is float
        and budget.get("deadline_seconds") == 60
        and type(budget.get("deadline_seconds")) is int
        and set(budget) == {
            "max_tool_calls",
            "max_cost_usd",
            "deadline_seconds",
        }
    )
    if (
        task.id != task_id
        or task.team_id != team_id
        or task.signal_id != signal_id
        or task.identity_version != TRIAGE_IDENTITY_VERSION
        or task.task_type != TRIAGE_TASK_TYPE
        or task.allowed_writes != []
        or not valid_budget
        or task.max_attempts != 3
        or type(task.max_attempts) is not int
        or task.objective_id is not None
        or task.plan_id is not None
        or task.plan_action_id is not None
    ):
        raise TriageSignalTaskCorrupt("triage_task_envelope_mismatch")
    if canonical_triage_task_id(task.team_id, task.signal_id) != task.id:
        raise TriageSignalTaskCorrupt("triage_task_canonical_identity_mismatch")
    if (
        isinstance(task.policy_version, bool)
        or not isinstance(task.policy_version, int)
        or task.policy_version <= 0
    ):
        raise TriageSignalTaskCorrupt("triage_task_policy_version_invalid")


def _validate_stored_triage_principal(value: object) -> str:
    if not isinstance(value, str) or not value or len(value) > 255:
        raise TriageSignalTaskCorrupt(
            "triage_request_principal_invalid"
        )
    try:
        decoded = json.loads(value)
    except (json.JSONDecodeError, TypeError) as error:
        raise TriageSignalTaskCorrupt(
            "triage_request_principal_invalid"
        ) from error
    if (
        not isinstance(decoded, dict)
        or set(decoded) != {"iss", "sub"}
        or not isinstance(decoded.get("iss"), str)
        or not isinstance(decoded.get("sub"), str)
    ):
        raise TriageSignalTaskCorrupt(
            "triage_request_principal_invalid"
        )
    try:
        canonical = canonical_operator_identity(
            decoded["iss"], decoded["sub"]
        )
    except OperatorApprovalValidationError as error:
        raise TriageSignalTaskCorrupt(
            "triage_request_principal_invalid"
        ) from error
    if canonical != value or len(canonical) > 255:
        raise TriageSignalTaskCorrupt(
            "triage_request_principal_not_canonical"
        )
    return canonical


def _validate_triage_request_event(
    session: Session,
    *,
    task: Task,
    team: Team,
    signal: Signal,
    current_policy: TeamPolicy,
    current_pins: TriageSignalMatchingPins,
) -> TriageSignalTaskResult:
    events = list(
        session.scalars(
            select(Event).where(
                Event.task_id == task.id,
                Event.type == _TRIAGE_REQUESTED_EVENT_TYPE,
            )
        )
    )
    if len(events) != 1 or not isinstance(events[0].payload, dict):
        raise TriageSignalTaskCorrupt(
            "triage_request_event_count_or_shape_invalid"
        )

    payload = events[0].payload
    if set(payload) != request_event_payload_keys():
        raise TriageSignalTaskCorrupt("triage_request_event_keys_invalid")
    if type(payload.get("schema_version")) is not int or payload["schema_version"] != 1:
        raise TriageSignalTaskCorrupt("triage_request_event_schema_version_invalid")

    for field, expected in (
        ("task_id", task.id),
        ("team_id", team.id),
        ("signal_id", signal.id),
    ):
        if not is_canonical_uuid(payload.get(field)) or payload[field] != str(expected):
            raise TriageSignalTaskCorrupt(
                f"triage_request_event_{field}_mismatch"
            )
    snapshot_ref = payload.get("signal_snapshot_ref")
    content_hash = payload.get("signal_content_hash")
    if not isinstance(snapshot_ref, str) or not snapshot_ref:
        raise TriageSignalTaskCorrupt(
            "triage_request_event_snapshot_ref_invalid"
        )
    if not isinstance(content_hash, str) or not is_sha256(content_hash):
        raise TriageSignalTaskCorrupt(
            "triage_request_event_content_hash_invalid"
        )
    if not is_canonical_as_of(payload.get("as_of")):
        raise TriageSignalTaskCorrupt("triage_request_event_as_of_invalid")
    watermark = payload.get("team_revision_watermark")
    if (
        isinstance(watermark, bool)
        or not isinstance(watermark, int)
        or watermark < 0
    ):
        raise TriageSignalTaskCorrupt(
            "triage_request_event_watermark_invalid"
        )
    policy_version = payload.get("policy_version")
    if (
        isinstance(policy_version, bool)
        or not isinstance(policy_version, int)
        or policy_version <= 0
        or policy_version != task.policy_version
    ):
        raise TriageSignalTaskCorrupt(
            "triage_request_event_policy_version_invalid"
        )

    try:
        stored_pins = TriageSignalMatchingPins.model_validate(
            payload.get("matching_pins")
        )
    except (ValidationError, TypeError, ValueError) as error:
        raise TriageSignalTaskCorrupt(
            "triage_request_event_matching_pins_invalid"
        ) from error
    expected_pins = matching_pins_payload(stored_pins)
    if payload["matching_pins"] != expected_pins:
        raise TriageSignalTaskCorrupt(
            "triage_request_event_matching_pins_not_canonical"
        )
    for field in (
        "matcher_id",
        "matcher_version",
        "embedding_space_key",
        "chunking_version",
    ):
        if payload.get(field) != expected_pins[field]:
            raise TriageSignalTaskCorrupt(
                f"triage_request_event_{field}_mismatch"
            )
    stored_pins_hash = payload.get("matching_pins_hash")
    if (
        not is_sha256(stored_pins_hash)
        or stored_pins_hash != matching_pins_hash(stored_pins)
    ):
        raise TriageSignalTaskCorrupt(
            "triage_request_event_matching_pins_hash_mismatch"
        )
    requester = _validate_stored_triage_principal(
        payload.get("requested_by_principal")
    )
    expected_fingerprint = build_request_fingerprint(
        task_id=task.id,
        team_id=team.id,
        signal_id=signal.id,
        signal_snapshot_ref=snapshot_ref,
        signal_content_hash=content_hash,
        policy_version=policy_version,
        matching_pins=stored_pins,
    )
    if (
        not is_sha256(payload.get("request_fingerprint"))
        or payload["request_fingerprint"] != expected_fingerprint
    ):
        raise TriageSignalTaskCorrupt(
            "triage_request_event_fingerprint_mismatch"
        )

    if (
        snapshot_ref != signal.snapshot_ref
        or content_hash != signal.content_hash
    ):
        raise TriageSignalTaskConflict(
            "triage_signal_snapshot_or_hash_changed"
        )
    if current_policy.version != task.policy_version:
        raise TriageSignalTaskConflict("triage_policy_version_changed")
    if expected_pins != matching_pins_payload(current_pins):
        raise TriageSignalTaskConflict("triage_matching_pins_changed")

    as_of_text = payload["as_of"]
    if not isinstance(as_of_text, str):
        raise TriageSignalTaskCorrupt("triage_request_event_as_of_invalid")
    return TriageSignalTaskResult(
        outcome="replayed",
        task_id=task.id,
        team_id=team.id,
        policy_version=task.policy_version,
        as_of=as_of_text,
        team_revision_watermark=watermark,
        requested_by_principal=requester,
    )


def create_triage_signal_task(
    session: Session,
    *,
    principal: object,
    request: TriageSignalTaskRequest,
    matching_pins: TriageSignalMatchingPins | None = None,
) -> TriageSignalTaskResult:
    """Create or replay a canonical triage Task in the caller-owned transaction."""
    if not session.in_transaction():
        raise TriageSignalTaskProtocolError(
            "triage_creator_requires_active_transaction"
        )
    isolation: str = session.execute(
        text("SHOW transaction_isolation")
    ).scalar_one()
    if isolation != "read committed":
        raise TriageSignalTaskProtocolError(
            "triage_creator_requires_read_committed"
        )
    if not isinstance(request, TriageSignalTaskRequest):
        raise TriageSignalTaskValidationError(
            "typed_triage_signal_request_required"
        )

    team_id, requested_by_principal = _triage_operator_context(principal)
    pins = require_matching_pins(matching_pins)

    task_id = canonical_triage_task_id(team_id, request.signal_id)

    # This non-locking ID probe selects the canonical lock path only. It is
    # deliberately after isolation and authorization to avoid existence leaks.
    existing_id = session.scalar(
        select(Task.id).where(Task.id == task_id)
    )
    coordinator = CanonicalLockCoordinator(session)
    if existing_id is not None:
        try:
            task = coordinator.lock_task(task_id)
            team = coordinator.lock_team(team_id)
        except LockAcquisitionError as error:
            if str(error) == "team_not_found":
                raise TriageSignalTaskIneligible(
                    "triage_team_missing"
                ) from error
            raise TriageSignalTaskProtocolError(
                "triage_replay_task_disappeared"
            ) from error
        if team.status != "active":
            raise TriageSignalTaskIneligible("triage_team_not_active")
        _validate_triage_task_envelope(
            task,
            task_id=task_id,
            team_id=team_id,
            signal_id=request.signal_id,
        )
        signal = session.scalar(
            select(Signal).where(Signal.id == request.signal_id)
        )
        if signal is None:
            raise TriageSignalTaskCorrupt("triage_signal_missing_on_replay")
        _validate_triage_signal(team, signal)
        current_policy = _triage_team_policy(session, team_id, signal)
        replay_result = _validate_triage_request_event(
            session,
            task=task,
            team=team,
            signal=signal,
            current_policy=current_policy,
            current_pins=pins,
        )
        _require_post_cutover_intake_witness(session, team_id, signal)
        return replay_result

    try:
        team = coordinator.lock_team(team_id)
    except LockAcquisitionError as error:
        raise TriageSignalTaskIneligible("triage_team_missing") from error
    # Recheck both accepted identity keys after the Team lock. Never lock or
    # disclose this winner in the Team-first transaction.
    by_id = session.scalar(
        select(Task)
        .where(Task.id == task_id)
        .execution_options(populate_existing=True)
    )
    by_pair = session.scalar(
        select(Task)
        .where(
            Task.team_id == team_id,
            Task.signal_id == request.signal_id,
            Task.identity_version == TRIAGE_IDENTITY_VERSION,
        )
        .execution_options(populate_existing=True)
    )
    winner = by_id or by_pair
    if winner is not None:
        if (
            winner.id != task_id
            or winner.team_id != team_id
            or winner.signal_id != request.signal_id
            or winner.identity_version != TRIAGE_IDENTITY_VERSION
            or (by_id is not None and by_pair is not None and by_id.id != by_pair.id)
        ):
            raise TriageSignalTaskCorrupt(
                "triage_protected_recheck_identity_mismatch"
            )
        return TriageSignalTaskResult(
            outcome="retry_required",
            task_id=None,
            team_id=team_id,
        )

    if team.status != "active":
        raise TriageSignalTaskIneligible("triage_team_not_active")
    if not isinstance(team.domain, str) or not team.domain.strip():
        raise TriageSignalTaskIneligible("triage_team_domain_missing")
    signal = session.scalar(
        select(Signal).where(Signal.id == request.signal_id)
    )
    if signal is None:
        raise TriageSignalTaskIneligible("triage_signal_not_found")
    _validate_triage_signal(team, signal)
    policy = _triage_team_policy(session, team_id, signal)
    _require_post_cutover_intake_witness(session, team_id, signal)

    as_of = session.scalar(select(func.clock_timestamp()))
    if not isinstance(as_of, datetime):
        raise TriageSignalTaskProtocolError(
            "triage_database_clock_timestamp_unavailable"
        )
    if (
        isinstance(team.world_memory_revision, bool)
        or not isinstance(team.world_memory_revision, int)
        or team.world_memory_revision < 0
    ):
        raise TriageSignalTaskCorrupt(
            "triage_team_revision_watermark_invalid"
        )
    watermark = team.world_memory_revision
    payload = build_request_event_payload(
        task_id=task_id,
        team_id=team_id,
        signal_id=request.signal_id,
        signal_snapshot_ref=signal.snapshot_ref,
        signal_content_hash=signal.content_hash,
        as_of=as_of,
        team_revision_watermark=watermark,
        policy_version=policy.version,
        requested_by_principal=requested_by_principal,
        matching_pins=pins,
    )

    inserted_id = session.scalar(
        pg_insert(Task)
        .values(
            id=task_id,
            team_id=team_id,
            task_type=TRIAGE_TASK_TYPE,
            signal_id=request.signal_id,
            identity_version=TRIAGE_IDENTITY_VERSION,
            status="pending",
            attempt_count=0,
            policy_version=policy.version,
            objective_id=None,
            plan_id=None,
            plan_action_id=None,
            allowed_writes=[],
            budget=dict(_TRIAGE_TASK_BUDGET),
            completed_at=None,
            max_attempts=3,
        )
        .on_conflict_do_nothing(index_elements=[Task.id])
        .returning(Task.id)
    )
    if inserted_id is None:
        raise TriageSignalTaskProtocolError(
            "triage_task_primary_key_conflict_after_protected_recheck"
        )
    session.add(
        Event(
            id=uuid4(),
            task_id=task_id,
            type=_TRIAGE_REQUESTED_EVENT_TYPE,
            payload=payload,
            created_at=as_of,
        )
    )
    session.flush()
    as_of_text = payload["as_of"]
    if not isinstance(as_of_text, str):
        raise TriageSignalTaskProtocolError("triage_created_as_of_invalid")
    return TriageSignalTaskResult(
        outcome="created",
        task_id=task_id,
        team_id=team_id,
        policy_version=policy.version,
        as_of=as_of_text,
        team_revision_watermark=watermark,
        requested_by_principal=requested_by_principal,
    )


_DECAY_TASK_BUDGET = {
    "max_tool_calls": 0,
    "max_cost_usd": 0.0,
    "deadline_seconds": 5,
}
_DECAY_MAX_ATTEMPTS = 3


class DecayTaskCreationError(RuntimeError):
    """Base error for rejecting or failing an apply_decay Task request."""


class DecayTaskValidationError(DecayTaskCreationError):
    """The request type or pinned execution profile is invalid."""


class DecayTaskIneligibleError(DecayTaskCreationError):
    """The Team, epoch, or decay policy is not eligible for task creation."""


class DecayTaskConflictError(DecayTaskCreationError):
    """A canonical decay Task identity is already bound to different semantics."""


class DecayTaskCorruptError(DecayTaskCreationError):
    """The stored apply_decay Task, request Event, or manifest is inconsistent."""


class DecayTaskProtocolError(DecayTaskCreationError):
    """The caller transaction or task-creation concurrency protocol failed."""


class DecayTaskRetryExhaustedError(DecayTaskCreationError):
    """The bounded apply_decay Task creation retry budget was exhausted."""


@dataclass(frozen=True)
class DecayTaskCreationResult:
    outcome: Literal["created", "replayed", "retry_required", "rejected"]
    task_id: UUID | None
    team_id: UUID
    envelope: DecayManifestEnvelope | None = None
    rejection_reason: str | None = None
    rejection_event_id: UUID | None = None


class _DecayTaskRetryRequired(Exception):
    """Force rollback and retry after a protected Team-first winner probe."""


def _decay_task_operator_context(principal: object, team_id: UUID) -> str:
    return _operator_context(principal, team_id=team_id, action=DECAY_TASK_TYPE)


def _validate_decay_task_request(
    request: object,
) -> ScheduleSlotDecayTaskRequest | ManualDecayTaskRequest:
    if not isinstance(
        request, (ScheduleSlotDecayTaskRequest, ManualDecayTaskRequest)
    ):
        raise DecayTaskValidationError("typed_decay_task_request_required")
    return request


def _valid_decay_task_budget(value: object) -> bool:
    return (
        isinstance(value, dict)
        and set(value)
        == {"max_tool_calls", "max_cost_usd", "deadline_seconds"}
        and type(value.get("max_tool_calls")) is int
        and value.get("max_tool_calls") == 0
        and type(value.get("max_cost_usd")) is float
        and value.get("max_cost_usd") == 0.0
        and type(value.get("deadline_seconds")) is int
        and value.get("deadline_seconds") == 5
    )


def _validate_decay_task_envelope(
    task: Task,
    *,
    task_id: UUID,
    team_id: UUID,
    envelope: DecayManifestEnvelope | None = None,
) -> None:
    if (
        task.id != task_id
        or task.team_id != team_id
        or task.task_type != DECAY_TASK_TYPE
        or task.signal_id is not None
        or task.identity_version is not None
        or task.objective_id is not None
        or task.plan_id is not None
        or task.plan_action_id is not None
        or task.allowed_writes != list(DECAY_ALLOWED_WRITES)
        or not _valid_decay_task_budget(task.budget)
        or task.max_attempts != _DECAY_MAX_ATTEMPTS
        or type(task.max_attempts) is not int
        or isinstance(task.attempt_count, bool)
        or not isinstance(task.attempt_count, int)
        or task.attempt_count < 0
        or task.attempt_count > task.max_attempts
        or task.status not in {"pending", "running", "done", "failed", "stopped"}
        or isinstance(task.policy_version, bool)
        or not isinstance(task.policy_version, int)
        or task.policy_version <= 0
    ):
        raise DecayTaskCorruptError("decay_task_envelope_mismatch")
    if envelope is not None and (
        envelope.task_id != task.id
        or envelope.team_id != task.team_id
        or envelope.policy_version != task.policy_version
    ):
        raise DecayTaskCorruptError("decay_task_manifest_task_mismatch")
    if (
        envelope is not None
        and canonical_decay_task_id_from_envelope(envelope) != task.id
    ):
        raise DecayTaskCorruptError("decay_task_canonical_identity_mismatch")


def canonical_decay_task_id_from_envelope(
    envelope: DecayManifestEnvelope,
) -> UUID:
    from core.decay_identity import (
        ManualDecayTaskRequest as _ManualRequest,
    )
    from core.decay_identity import (
        ScheduleSlotDecayTaskRequest as _ScheduleRequest,
    )

    if envelope.identity_kind == "schedule_slot":
        return canonical_decay_task_id(
            _ScheduleRequest(
                team_id=envelope.team_id,
                schedule_slot=envelope.identity_key,
                algorithm_version=envelope.algorithm_version,
                limit_profile_version=envelope.limit_profile_version,
            )
        )
    return canonical_decay_task_id(
        _ManualRequest(
            team_id=envelope.team_id,
            idempotency_token=envelope.identity_key,
            algorithm_version=envelope.algorithm_version,
            limit_profile_version=envelope.limit_profile_version,
        )
    )


def _validate_decay_task_replay(
    session: Session,
    *,
    task: Task,
    team: Team,
    request: ScheduleSlotDecayTaskRequest | ManualDecayTaskRequest,
    snapshot_store: SnapshotStore,
) -> DecayTaskCreationResult:
    events = list(
        session.scalars(
            select(Event).where(
                Event.task_id == task.id,
                Event.type == DECAY_REQUEST_EVENT_TYPE,
            )
        )
    )
    if len(events) != 1 or not isinstance(events[0].payload, dict):
        raise DecayTaskCorruptError("decay_request_event_count_invalid")
    try:
        payload = parse_decay_request_event_payload(events[0].payload)
        content = snapshot_store.read(payload.manifest_snapshot_ref)
        actual_hash = "sha256:" + hashlib.sha256(content).hexdigest()
        if (
            actual_hash != payload.manifest_content_hash
            or payload.manifest_snapshot_ref
            != "snap://sha256/" + actual_hash.removeprefix("sha256:")
        ):
            raise DecayTaskCorruptError("decay_manifest_content_hash_mismatch")
        envelope = parse_decay_manifest_bytes(content)
        actual_integrity_hash = (
            "sha256:" + hashlib.sha256(content).hexdigest()
        )
        if payload.envelope_integrity_hash != actual_integrity_hash:
            raise DecayTaskCorruptError("decay_envelope_integrity_hash_mismatch")
        if (
            payload.envelope_integrity_hash
            != build_decay_envelope_integrity_hash(envelope)
            or payload.semantic_request_fingerprint
            != build_decay_semantic_request_fingerprint(envelope)
            or payload.semantic_manifest_hash != envelope.semantic_manifest_hash
            or semantic_manifest_hash(envelope.entries)
            != envelope.semantic_manifest_hash
        ):
            raise DecayTaskCorruptError("decay_manifest_fingerprint_mismatch")
        expected_payload = build_decay_request_event_payload(
            envelope=envelope,
            manifest_snapshot_ref=payload.manifest_snapshot_ref,
            manifest_content_hash=payload.manifest_content_hash,
            requested_by_principal=payload.requested_by_principal,
        )
        if events[0].payload != expected_payload:
            raise DecayTaskCorruptError("decay_request_event_payload_mismatch")
    except SnapshotIntegrityError as error:
        raise DecayTaskCorruptError(str(error)) from error
    except DecayIdentityError as error:
        raise DecayTaskCorruptError(str(error)) from error
    except (ValueError, TypeError, KeyError) as error:
        raise DecayTaskCorruptError("decay_manifest_replay_invalid") from error

    _validate_decay_task_envelope(
        task, task_id=task.id, team_id=team.id, envelope=envelope
    )
    identity_kind, identity_key = decay_request_identity(request)
    if (
        task.id != canonical_decay_task_id(request)
        or envelope.identity_kind != identity_kind
        or envelope.identity_key != identity_key
        or envelope.team_id != request.team_id
    ):
        raise DecayTaskConflictError("decay_task_identity_conflict")
    if (
        envelope.algorithm_version != request.algorithm_version
        or envelope.limit_profile_version != request.limit_profile_version
    ):
        raise DecayTaskConflictError("decay_task_execution_profile_conflict")

    return DecayTaskCreationResult(
        outcome="replayed",
        task_id=task.id,
        team_id=team.id,
        envelope=envelope,
    )


def _count_decay_manifest_history(
    session: Session, *, team_id: UUID, epoch_id: UUID
) -> int:
    baseline_count = session.scalar(
        select(func.count()).select_from(DecayEpochBaseline).where(
            DecayEpochBaseline.team_id == team_id,
            DecayEpochBaseline.epoch_id == epoch_id,
        )
    )
    evidence_count = session.scalar(
        select(func.count()).select_from(EvidenceLink).where(
            EvidenceLink.team_id == team_id,
            EvidenceLink.epoch_id == epoch_id,
            EvidenceLink.subject_kind == "hypothesis",
        )
    )
    confidence_count = session.scalar(
        select(func.count()).select_from(ConfidenceChange).where(
            ConfidenceChange.team_id == team_id,
            ConfidenceChange.epoch_id == epoch_id,
        )
    )
    created_event_count = session.scalar(
        select(func.count()).select_from(Event).where(
            Event.type == "hypothesis_created",
            Event.payload["team_id"].astext == str(team_id),
            Event.payload["epoch_id"].astext == str(epoch_id),
        )
    )
    return sum(
        int(value or 0)
        for value in (
            baseline_count,
            evidence_count,
            confidence_count,
            created_event_count,
        )
    )


def _record_decay_task_rejection(
    session: Session,
    *,
    team: Team,
    epoch: DecayEpoch,
    as_of: datetime,
    revision_watermark: int,
    identity_kind: str,
    identity_key: str,
    requested_by_principal: str,
    active_hypothesis_count: int,
    history_row_count: int,
) -> DecayTaskCreationResult:
    event = DecayEvent(
        id=uuid4(),
        team_id=team.id,
        epoch_id=epoch.id,
        type="decay_task_rejected",
        payload={
            "schema_version": DECAY_MANIFEST_SCHEMA_VERSION,
            "team_id": str(team.id),
            "epoch_id": str(epoch.id),
            "epoch_ordinal": epoch.epoch_ordinal,
            "reason": "decay_manifest_overflow",
            "as_of": as_of.isoformat(timespec="microseconds").replace("+00:00", "Z"),
            "team_revision_watermark": revision_watermark,
            "identity_kind": identity_kind,
            "identity_key": identity_key,
            "requested_by_principal": requested_by_principal,
            "active_hypothesis_count": active_hypothesis_count,
            "history_row_count": history_row_count,
            "max_hypotheses": DECAY_MAX_HYPOTHESES,
            "max_history_rows": DECAY_MAX_HISTORY_ROWS,
        },
        created_at=as_of,
    )
    session.add(event)
    session.flush()
    return DecayTaskCreationResult(
        outcome="rejected",
        task_id=None,
        team_id=team.id,
        rejection_reason="decay_manifest_overflow",
        rejection_event_id=event.id,
    )


def create_apply_decay_task(
    session: Session,
    *,
    principal: object,
    request: ScheduleSlotDecayTaskRequest | ManualDecayTaskRequest,
    snapshot_store: SnapshotStore,
) -> DecayTaskCreationResult:
    """Create or replay one immutable apply_decay Task in the caller transaction."""
    if not session.in_transaction():
        raise DecayTaskProtocolError("decay_creator_requires_active_transaction")
    isolation: str = session.execute(
        text("SHOW transaction_isolation")
    ).scalar_one()
    if isolation != "read committed":
        raise DecayTaskProtocolError("decay_creator_requires_read_committed")
    request = _validate_decay_task_request(request)
    requested_by_principal = _decay_task_operator_context(
        principal, request.team_id
    )
    identity_kind, identity_key = decay_request_identity(request)
    task_id = canonical_decay_task_id(request)

    # A non-locking existence probe is solely a deterministic lock-path choice.
    existing_id = session.scalar(select(Task.id).where(Task.id == task_id))
    coordinator = CanonicalLockCoordinator(session)
    if existing_id is not None:
        try:
            task = coordinator.lock_task(task_id)
            team = coordinator.lock_team(request.team_id)
        except LockAcquisitionError as error:
            raise DecayTaskProtocolError(
                "decay_replay_task_or_team_disappeared"
            ) from error
        _validate_decay_task_envelope(
            task, task_id=task_id, team_id=request.team_id
        )
        return _validate_decay_task_replay(
            session,
            task=task,
            team=team,
            request=request,
            snapshot_store=snapshot_store,
        )

    try:
        team = coordinator.lock_team(request.team_id)
    except LockAcquisitionError as error:
        raise DecayTaskIneligibleError("decay_team_not_found") from error

    # Team-first transactions never acquire a Task lock. A winner is retried
    # in a fresh transaction, whose first lock will then be the Task row.
    winner_id = session.scalar(
        select(Task.id)
        .where(Task.id == task_id)
        .execution_options(populate_existing=True)
    )
    if winner_id is not None:
        return DecayTaskCreationResult(
            outcome="retry_required", task_id=None, team_id=request.team_id
        )

    if team.status != "active":
        raise DecayTaskIneligibleError("decay_team_not_active")
    if (
        request.algorithm_version != DECAY_ALGORITHM_VERSION
        or request.limit_profile_version != DECAY_LIMIT_PROFILE_VERSION
    ):
        raise DecayTaskValidationError("decay_execution_profile_not_supported")

    active_epoch = session.scalar(
        select(DecayEpoch).where(
            DecayEpoch.team_id == team.id,
            DecayEpoch.status == "active",
        )
    )
    if active_epoch is None:
        raise DecayTaskIneligibleError("decay_active_epoch_missing")
    try:
        latest_policy, parsed_policy = _latest_team_policy(session, team.id)
    except DecayEpochIneligibleError as error:
        raise DecayTaskIneligibleError(str(error)) from error
    if latest_policy.version != active_epoch.policy_version:
        raise DecayTaskIneligibleError("decay_active_epoch_policy_is_stale")
    if active_epoch.algorithm_version != request.algorithm_version:
        raise DecayTaskIneligibleError("decay_active_epoch_algorithm_is_stale")
    if not isinstance(team.world_memory_revision, int) or isinstance(
        team.world_memory_revision, bool
    ) or team.world_memory_revision < 0:
        raise DecayTaskCorruptError("decay_team_revision_watermark_invalid")

    as_of = _database_clock_timestamp(session)
    if as_of < active_epoch.last_clock_at:
        raise DecayClockRegressedError("decay_clock_before_high_water")
    revision_watermark = team.world_memory_revision

    hypotheses = list(
        session.scalars(
            select(Hypothesis)
            .where(Hypothesis.team_id == team.id)
            .order_by(Hypothesis.id)
        )
    )
    if any(
        hypothesis.status not in {"active", "superseded", "rejected"}
        for hypothesis in hypotheses
    ):
        raise DecayManifestIncompleteError("decay_manifest_incomplete")
    active_hypotheses = sorted(
        (hypothesis for hypothesis in hypotheses if hypothesis.status == "active"),
        key=lambda hypothesis: str(hypothesis.id),
    )
    history_row_count = _count_decay_manifest_history(
        session, team_id=team.id, epoch_id=active_epoch.id
    )
    if (
        len(active_hypotheses) > DECAY_MAX_HYPOTHESES
        or history_row_count > DECAY_MAX_HISTORY_ROWS
    ):
        return _record_decay_task_rejection(
            session,
            team=team,
            epoch=active_epoch,
            as_of=as_of,
            revision_watermark=revision_watermark,
            identity_kind=identity_kind,
            identity_key=identity_key,
            requested_by_principal=requested_by_principal,
            active_hypothesis_count=len(active_hypotheses),
            history_row_count=history_row_count,
        )

    entries = []
    for hypothesis in active_hypotheses:
        reconstructed = reconstruct_hypothesis_history_and_anchor(
            session,
            team=team,
            epoch=active_epoch,
            hypothesis=hypothesis,
            revision_watermark=revision_watermark,
        )
        entries.append(reconstructed.entry)
    entries.sort(key=lambda entry: str(entry.hypothesis_id))

    envelope = DecayManifestEnvelope(
        schema_version=1,
        task_id=task_id,
        team_id=team.id,
        identity_kind=identity_kind,
        identity_key=identity_key,
        as_of=as_of.astimezone(timezone.utc).isoformat(
            timespec="microseconds"
        ).replace("+00:00", "Z"),
        team_revision_watermark=revision_watermark,
        epoch_id=active_epoch.id,
        epoch_ordinal=active_epoch.epoch_ordinal,
        policy_version=latest_policy.version,
        algorithm_version=request.algorithm_version,
        decay_window_seconds=parsed_policy.decay_window.total_seconds(),
        decay_action=parsed_policy.decay_action,
        limit_profile_version=request.limit_profile_version,
        max_hypotheses=DECAY_MAX_HYPOTHESES,
        max_history_rows=DECAY_MAX_HISTORY_ROWS,
        max_transaction_duration_ms=DECAY_MAX_TRANSACTION_DURATION_MS,
        entries=entries,
        semantic_manifest_hash=semantic_manifest_hash(entries),
        observed_last_clock_at=active_epoch.last_clock_at.astimezone(
            timezone.utc
        ).isoformat(timespec="microseconds").replace("+00:00", "Z"),
        clock_rebase_generation=active_epoch.clock_rebase_generation,
    )
    manifest_bytes = serialize_decay_manifest(envelope)
    manifest_snapshot_ref, manifest_content_hash = snapshot_store.put(
        manifest_bytes
    )
    event_payload = build_decay_request_event_payload(
        envelope=envelope,
        manifest_snapshot_ref=manifest_snapshot_ref,
        manifest_content_hash=manifest_content_hash,
        requested_by_principal=requested_by_principal,
    )

    inserted_id = session.scalar(
        pg_insert(Task)
        .values(
            id=task_id,
            team_id=team.id,
            task_type=DECAY_TASK_TYPE,
            signal_id=None,
            identity_version=None,
            status="pending",
            attempt_count=0,
            policy_version=latest_policy.version,
            objective_id=None,
            plan_id=None,
            plan_action_id=None,
            allowed_writes=list(DECAY_ALLOWED_WRITES),
            budget=dict(_DECAY_TASK_BUDGET),
            completed_at=None,
            max_attempts=_DECAY_MAX_ATTEMPTS,
        )
        .on_conflict_do_nothing(index_elements=[Task.id])
        .returning(Task.id)
    )
    if inserted_id is None:
        raise DecayTaskProtocolError(
            "decay_task_primary_key_conflict_after_protected_recheck"
        )
    session.add(
        Event(
            id=uuid4(),
            task_id=task_id,
            type=DECAY_REQUEST_EVENT_TYPE,
            payload=event_payload,
            created_at=as_of,
        )
    )
    session.flush()
    return DecayTaskCreationResult(
        outcome="created",
        task_id=task_id,
        team_id=team.id,
        envelope=envelope,
    )


def _is_task_primary_key_integrity_error(error: IntegrityError) -> bool:
    diagnostic = getattr(error.orig, "diag", None)
    constraint_name = getattr(diagnostic, "constraint_name", None)
    return constraint_name in {"tasks_pkey", "pk_tasks"}


def create_apply_decay_task_with_retry(
    session_factory: sessionmaker[Session],
    *,
    principal: object,
    request: ScheduleSlotDecayTaskRequest | ManualDecayTaskRequest,
    snapshot_store: SnapshotStore,
    max_attempts: int = 3,
) -> DecayTaskCreationResult:
    """Create/replay with bounded fresh READ COMMITTED transactions."""
    if (
        isinstance(max_attempts, bool)
        or not isinstance(max_attempts, int)
        or max_attempts < 1
        or max_attempts > 3
    ):
        raise DecayTaskValidationError("decay_creator_max_attempts_invalid")
    for attempt_index in range(max_attempts):
        try:
            with session_factory() as session:
                with session.begin():
                    session.connection(
                        execution_options={"isolation_level": "READ COMMITTED"}
                    )
                    result = create_apply_decay_task(
                        session,
                        principal=principal,
                        request=request,
                        snapshot_store=snapshot_store,
                    )
                    if result.outcome == "retry_required":
                        raise _DecayTaskRetryRequired()
                    return result
        except _DecayTaskRetryRequired:
            if attempt_index + 1 == max_attempts:
                break
        except IntegrityError as error:
            if not _is_task_primary_key_integrity_error(error):
                raise
            if attempt_index + 1 == max_attempts:
                break
    raise DecayTaskRetryExhaustedError("decay_creator_retry_exhausted")
