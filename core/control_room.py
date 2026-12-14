"""Session-bound Task creation authority for supported application workflows."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import Any
from uuid import UUID, uuid4

from pydantic import ValidationError
from sqlalchemy import func, select, text
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session

from core.database_locking import CanonicalLockCoordinator, LockAcquisitionError
from core.models import Event, Signal, Task, Team, TeamPolicy
from core.operator_approval import (
    OperatorApprovalValidationError,
    canonical_operator_identity,
)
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
) -> UUID | None:
    from core.update_thread import (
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
