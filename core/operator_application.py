"""Host-invoked application boundary for manual Operator Tasks.

The host authenticates and authorizes the human. This module accepts the
resulting typed principal context; it does not authenticate request data.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from datetime import datetime
from typing import TYPE_CHECKING, Literal
from uuid import UUID, uuid5

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from core.control_room import (
    create_approve_learning_change_task,
    create_operator_update_task,
    create_update_thread_task,
)
from core.control_room import (
    create_triage_signal_task as _create_triage_signal_task,
)
from core.database_locking import (
    CanonicalLockCoordinator,
    LockAcquisitionError,
    RowLockMode,
    scalar_with_lock,
)
from core.knowledge_approval import (
    KnowledgeApprovalBindingError,
    build_approval_binding,
)
from core.models import Event, LearningChange, Signal, Task, Team, TeamPolicy, Thread
from core.operator_approval import (
    _STALE_OPERATOR_APPROVAL_REASONS,
    OperatorApprovalValidationError,
    build_request_fingerprint,
    canonical_operator_identity,
    is_supported_learning_change,
    parse_request_event_payload,
    validate_decision_reason,
)
from core.snapshot_store import SnapshotStore
from core.triage_creation import (
    TriageSignalMatchingPins,
    TriageSignalTaskRequest,
    TriageSignalTaskResult,
    TriageSignalTaskRetryExhausted,
    TriageSignalTaskValidationError,
)

if TYPE_CHECKING:
    from core.update_thread import UpdateThreadTaskRequest, UpdateThreadTaskResult
    from core.world_memory import OperatorUpdateRequest, ResolveThreadRequest

_APPROVAL_ACTION = "approve_learning_change"
_APPROVAL_TASK_TYPE = "approve_learning_change"
_REQUEST_EVENT_TYPE = "operator_task_requested"
_ALLOWED_WRITES = ["LearningChange", "KnowledgeItem"]
_TASK_BUDGET = {"max_tool_calls": 0, "max_cost_usd": 0.0}
_TASK_MAX_ATTEMPTS = 3
# Fixed namespace: the same host request key maps to the same Task after restart.
_TASK_ID_NAMESPACE = UUID("a0ad72d4-3d4c-4a32-8d1e-61c4b36d0ec2")


class OperatorApplicationError(ValueError):
    """The host-invoked Operator Task request is invalid or unauthorized."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


class InvalidOperatorPrincipal(OperatorApplicationError):
    """The host did not supply a valid typed Operator principal."""


class OperatorNotAuthorized(OperatorApplicationError):
    """The host principal lacks the exact Team/action grant."""


class LearningChangeNotApprovable(OperatorApplicationError):
    """The LearningChange is not an eligible B4 create/revise proposal."""


class OperatorTaskRequestConflict(OperatorApplicationError):
    """An idempotency key was reused for a different approval request."""


class OperatorTaskRequestCorrupt(OperatorApplicationError):
    """The deterministic Task or its request Event is inconsistent."""


@dataclass(frozen=True)
class OperatorGrant:
    """One Team-scoped action already authorized by the host application."""

    team_id: UUID
    action: str


@dataclass(frozen=True)
class TrustedOperatorPrincipal:
    """Stable host-authenticated identity plus host-authorized action grants.

    This value is an in-process contract, not a credential. Only the trusted
    host composition root may construct/pass it to this adapter.
    """

    issuer: str
    subject: str
    grants: frozenset[OperatorGrant]


@dataclass(frozen=True)
class LearningChangeDecisionRequest:
    """A human decision request; actor identity is deliberately not a field."""

    learning_change_id: UUID
    decision: Literal["accept", "reject"]
    idempotency_key: UUID
    rejection_reason: str | None = None


@dataclass(frozen=True)
class OperatorTaskRequestResult:
    """The durable approval Task created or resolved by one host request."""

    task_id: UUID
    team_id: UUID
    status: str
    replayed: bool


@dataclass(frozen=True)
class OperatorUpdateResult:
    task_id: UUID
    team_id: UUID
    thread_id: UUID
    task_status: str
    attempt_count: int
    committed_count: int
    rejected_count: int
    operator_id: str
    outcome_id: UUID
    replayed: bool = False
    operation: Literal["operator_update", "resolve_thread"] = "operator_update"
    from_status: Literal["active", "dormant"] | None = None
    to_status: Literal["resolved"] | None = None
    reason: str | None = None
    resolved_event_id: UUID | None = None


@dataclass(frozen=True)
class OperatorDecisionResult:
    """The canonical LearningChange decision and its finalized ordinary Task."""

    task_id: UUID
    team_id: UUID
    attempt_count: int
    learning_change_id: UUID
    decision: Literal["accept", "reject"]
    learning_change_status: Literal["accepted", "rejected"]
    task_status: Literal["done"]
    operator_id: str
    knowledge_item_id: UUID | None
    committed_at: datetime
    outcome_id: UUID
    replayed: bool = False


class _TriageSignalRetryRequired(Exception):
    """Internal sentinel that forces full transaction rollback before retry."""



class OperatorApplicationAdapter:
    """Run trusted Operator decisions through the ordinary Task lifecycle.

    Request creation is available without a SnapshotStore for host-side
    idempotent Task setup. The synchronous `decide_learning_change` path
    requires the configured SnapshotStore and composes TaskRuntime admission,
    canonical decision commit, and TaskRuntime terminal finalization.
    """

    def __init__(
        self,
        session_factory: sessionmaker[Session],
        snapshot_store: SnapshotStore | None = None,
    ) -> None:
        self._session_factory = session_factory
        self._snapshot_store = snapshot_store

    def create_triage_signal_task(
        self,
        principal: TrustedOperatorPrincipal,
        request: TriageSignalTaskRequest,
        *,
        matching_pins: TriageSignalMatchingPins | None = None,
    ) -> TriageSignalTaskResult:
        """Create/replay triage in at most three fresh READ COMMITTED transactions.

        Only the protected post-Team-lock recheck result is retried. The
        Control Room function itself never owns transaction lifetime.
        """
        if not isinstance(request, TriageSignalTaskRequest):
            raise TriageSignalTaskValidationError(
                "typed_triage_signal_request_required"
            )

        for attempt_index in range(3):
            try:
                with self._session_factory() as session:
                    with session.begin():
                        session.connection(
                            execution_options={"isolation_level": "READ COMMITTED"}
                        )
                        result = _create_triage_signal_task(
                            session,
                            principal=principal,
                            request=request,
                            matching_pins=matching_pins,
                        )
                        if result.outcome == "retry_required":
                            raise _TriageSignalRetryRequired()
                        return result
            except _TriageSignalRetryRequired:
                if attempt_index == 2:
                    raise TriageSignalTaskRetryExhausted(
                        "triage_creator_retry_exhausted"
                    ) from None

        raise TriageSignalTaskRetryExhausted(
            "triage_creator_retry_exhausted"
        )

    def create_update_thread_task(
        self,
        principal: TrustedOperatorPrincipal,
        request: UpdateThreadTaskRequest,
    ) -> UpdateThreadTaskResult:
        """Create or replay one host-authorized update_thread Task.

        Creation is deliberately separate from TaskRuntime admission and worker
        execution. The caller supplies no Team or model/provider configuration.
        """
        from core.update_thread import (
            REQUEST_EVENT_TYPE,
            TASK_BUDGET,
            UpdateThreadTaskError,
            UpdateThreadTaskRequest,
            UpdateThreadTaskResult,
            _valid_update_thread_budget,
            build_request_event_payload,
            load_pinned_policy,
            task_id_for_request,
            validate_update_thread_policy,
            validate_update_thread_task_request,
        )

        if not isinstance(request, UpdateThreadTaskRequest):
            raise OperatorApplicationError("typed_update_thread_request_required")
        if (
            not isinstance(request.thread_id, UUID)
            or not isinstance(request.idempotency_key, UUID)
            or (
                request.signal_id is not None
                and not isinstance(request.signal_id, UUID)
            )
        ):
            raise OperatorApplicationError("invalid_update_thread_request")
        if request.budget is not None and not _valid_update_thread_budget(
            request.budget
        ):
            raise OperatorApplicationError("invalid_update_thread_budget")
        expected_budget = (
            dict(TASK_BUDGET) if request.budget is None else dict(request.budget)
        )
        operator_id = _canonical_operator_identity(principal)

        with self._session_factory.begin() as session:
            # Resolve only the parent key before locking; do not preload Thread
            # ORM state that could remain stale after the subsequent lock wait.
            team_id = session.scalar(
                select(Thread.team_id).where(Thread.id == request.thread_id)
            )
            if team_id is None:
                raise OperatorApplicationError("update_thread_target_not_found")
            _require_team_grant(
                principal, team_id, action="request_update_thread"
            )

            # Lock order is Team -> Thread -> TeamPolicy/Task/Event.
            team = scalar_with_lock(
                session,
                select(Team).where(Team.id == team_id),
                model=Team,
                lock_mode=RowLockMode.NO_KEY_UPDATE,
                test_lock_sql=(
                    "SELECT * FROM watch_test_locks.lock_team_mode(:id, :lock_mode)"
                ),
                params={
                    "id": team_id,
                    "lock_mode": RowLockMode.NO_KEY_UPDATE.value,
                },
            )
            if team is None or team.status != "active":
                raise OperatorApplicationError("update_thread_team_not_active")

            thread = scalar_with_lock(
                session,
                select(Thread).where(
                    Thread.id == request.thread_id, Thread.team_id == team_id
                ),
                model=Thread,
                lock_mode=RowLockMode.NO_KEY_UPDATE,
                test_lock_sql=(
                    "SELECT * FROM watch_test_locks.lock_thread_mode("
                    ":id, :team_id, :lock_mode)"
                ),
                params={
                    "id": request.thread_id,
                    "team_id": team_id,
                    "lock_mode": RowLockMode.NO_KEY_UPDATE.value,
                },
            )
            if thread is None or thread.status == "resolved":
                raise OperatorApplicationError(
                    "update_thread_target_not_available"
                )
            if request.signal_id is not None:
                signal = session.get(Signal, request.signal_id)
                if signal is None or signal.domain != team.domain:
                    raise OperatorApplicationError(
                        "update_thread_signal_not_available"
                    )

            task_id = task_id_for_request(team_id, request.idempotency_key)
            existing = session.get(Task, task_id)
            if existing is not None:
                try:
                    envelope = validate_update_thread_task_request(
                        session, existing
                    )
                    load_pinned_policy(
                        session, team_id, existing.policy_version
                    )
                except UpdateThreadTaskError as error:
                    raise OperatorTaskRequestCorrupt(error.reason) from error
                expected_payload = build_request_event_payload(
                    task_id=task_id,
                    team_id=team_id,
                    thread_id=request.thread_id,
                    policy_version=existing.policy_version,
                    requested_by_operator_id=operator_id,
                    idempotency_key=request.idempotency_key,
                    signal_id=request.signal_id,
                )
                stored_event = session.scalar(
                    select(Event).where(
                        Event.task_id == task_id,
                        Event.type == REQUEST_EVENT_TYPE,
                    )
                )
                if (
                    envelope.requested_by_operator_id != operator_id
                    or envelope.thread_id != request.thread_id
                    or envelope.signal_id != request.signal_id
                    or existing.budget != expected_budget
                    or stored_event is None
                    or stored_event.payload != expected_payload
                ):
                    raise OperatorTaskRequestConflict(
                        "update_thread_idempotency_key_reused"
                    )
                return UpdateThreadTaskResult(
                    task_id=task_id,
                    team_id=team_id,
                    status=existing.status,
                    replayed=True,
                )

            policy = scalar_with_lock(
                session,
                select(TeamPolicy)
                .where(TeamPolicy.team_id == team_id)
                .order_by(TeamPolicy.version.desc())
                .limit(1),
                model=TeamPolicy,
                lock_mode=RowLockMode.SHARE,
                test_lock_sql=(
                    "SELECT * FROM watch_test_locks.lock_team_policy("
                    ":team_id, :version, true)"
                ),
                params={"team_id": team_id, "version": 0},
                runtime_lock_sql=(
                    "SELECT * FROM watch_runtime_locks.lock_team_policy("
                    ":team_id, :version, true)"
                ),
            )
            if policy is None:
                raise OperatorApplicationError("team_policy_missing")
            try:
                validate_update_thread_policy(policy, team_id)
            except UpdateThreadTaskError as error:
                raise OperatorApplicationError(error.reason) from error

            event_payload = build_request_event_payload(
                task_id=task_id,
                team_id=team_id,
                thread_id=request.thread_id,
                policy_version=policy.version,
                requested_by_operator_id=operator_id,
                idempotency_key=request.idempotency_key,
                signal_id=request.signal_id,
            )
            inserted_id = create_update_thread_task(
                session,
                task_id=task_id,
                team_id=team_id,
                policy_version=policy.version,
                event_payload=event_payload,
                budget=request.budget,
            )
            if inserted_id is None:
                existing = session.get(Task, task_id)
                if existing is None:
                    raise OperatorTaskRequestCorrupt(
                        "update_thread_task_insert_conflict_unresolved"
                    )
                try:
                    envelope = validate_update_thread_task_request(
                        session, existing
                    )
                    load_pinned_policy(session, team_id, existing.policy_version)
                except UpdateThreadTaskError as error:
                    raise OperatorTaskRequestCorrupt(error.reason) from error
                expected_payload = build_request_event_payload(
                    task_id=task_id,
                    team_id=team_id,
                    thread_id=request.thread_id,
                    policy_version=existing.policy_version,
                    requested_by_operator_id=operator_id,
                    idempotency_key=request.idempotency_key,
                    signal_id=request.signal_id,
                )
                stored_event = session.scalar(
                    select(Event).where(
                        Event.task_id == task_id,
                        Event.type == REQUEST_EVENT_TYPE,
                    )
                )
                if (
                    envelope.thread_id != request.thread_id
                    or envelope.requested_by_operator_id != operator_id
                    or envelope.signal_id != request.signal_id
                    or existing.budget != expected_budget
                    or stored_event is None
                    or stored_event.payload != expected_payload
                ):
                    raise OperatorTaskRequestConflict(
                        "update_thread_idempotency_key_reused"
                    )
                return UpdateThreadTaskResult(
                    task_id=task_id,
                    team_id=team_id,
                    status=existing.status,
                    replayed=True,
                )

            return UpdateThreadTaskResult(
                task_id=task_id,
                team_id=team_id,
                status="pending",
                replayed=False,
            )

    def propose_retirement(
        self,
        principal: TrustedOperatorPrincipal,
        *,
        task_id: UUID,
        evaluation_ids: tuple[UUID, ...],
        target_knowledge_item_id: UUID,
        operator_rationale: dict[str, object],
    ):
        """Create a retirement proposal using host-authenticated Operator context."""
        if self._snapshot_store is None:
            raise OperatorApplicationError("retirement_snapshot_store_required")
        _canonical_operator_identity(principal)
        from core.experience_distiller import ExperienceDistiller

        return ExperienceDistiller(
            self._session_factory, self._snapshot_store, provider=None
        ).propose_retirement(
            task_id,
            evaluation_ids,
            target_knowledge_item_id,
            operator_rationale,
            principal,
        )

    def propose_supersede(
        self,
        principal: TrustedOperatorPrincipal,
        *,
        task_id: UUID,
        evaluation_ids: tuple[UUID, ...],
        target_knowledge_item_id: UUID,
        successor_knowledge_item_id: UUID,
        operator_rationale: dict[str, object],
    ):
        """Create a supersede proposal from trusted host Operator context."""
        if self._snapshot_store is None:
            raise OperatorApplicationError("supersede_snapshot_store_required")
        _canonical_operator_identity(principal)
        from core.experience_distiller import ExperienceDistiller

        return ExperienceDistiller(
            self._session_factory, self._snapshot_store, provider=None
        ).propose_supersede(
            task_id, evaluation_ids, target_knowledge_item_id,
            successor_knowledge_item_id, operator_rationale, principal,
        )

    def request_learning_change_decision(
        self,
        principal: TrustedOperatorPrincipal,
        request: LearningChangeDecisionRequest,
    ) -> OperatorTaskRequestResult:
        """Create one immutable, assessment-bound approval request or replay it."""
        canonical_operator_id = _canonical_operator_identity(principal)
        rejection_reason = _validate_request(request)

        with self._session_factory.begin() as session:
            learning_change = session.scalar(
                select(LearningChange)
                .where(LearningChange.id == request.learning_change_id)
                .with_for_update(read=True)
            )
            if learning_change is None:
                raise LearningChangeNotApprovable("learning_change_not_found")

            # B4.3 enables revalidate and B5.2 enables retire through this
            # trusted approval path. Supersede uses this same trusted approval path.
            if not is_supported_learning_change(
                target_kind=learning_change.target_kind,
                operation=learning_change.operation,
                target_id=learning_change.target_id,
            ):
                raise LearningChangeNotApprovable(
                    "only_knowledge_item_create_revise_revalidate_retire_or_"
                    "supersede_is_supported"
                )

            team_id = learning_change.team_id
            _require_team_grant(principal, team_id)
            task_id = _approval_task_id(team_id, request.idempotency_key)
            idempotency_key_hash = _sha256(str(request.idempotency_key))

            existing_task = session.scalar(
                select(Task).where(Task.id == task_id)
            )
            if existing_task is not None:
                try:
                    approval_binding = build_approval_binding(
                        session,
                        learning_change,
                        operator_id=canonical_operator_id,
                        approval_policy_version=existing_task.policy_version,
                        require_assessment=request.decision == "accept",
                        snapshot_store=self._snapshot_store,
                        session_factory=self._session_factory,
                        require_current=existing_task.status not in {"done", "failed"},
                    )
                except KnowledgeApprovalBindingError as error:
                    if (
                        str(error) not in _STALE_OPERATOR_APPROVAL_REASONS
                        or existing_task.status != "failed"
                    ):
                        raise OperatorTaskRequestConflict(
                            "idempotency_key_reused_with_different_request"
                        ) from error
                    request_events = list(
                        session.scalars(
                            select(Event).where(
                                Event.task_id == existing_task.id,
                                Event.type == _REQUEST_EVENT_TYPE,
                            )
                        )
                    )
                    if (
                        len(request_events) != 1
                        or not isinstance(request_events[0].payload, dict)
                    ):
                        raise OperatorTaskRequestCorrupt(
                            "approval_request_event_count_invalid"
                        )
                    try:
                        stored_request = parse_request_event_payload(
                            request_events[0].payload,
                            team_id=team_id,
                            policy_version=existing_task.policy_version,
                        )
                    except OperatorApprovalValidationError as parse_error:
                        raise OperatorTaskRequestCorrupt(
                            parse_error.reason
                        ) from parse_error
                    if stored_request.approval_binding is None:
                        raise OperatorTaskRequestCorrupt(
                            "approval_request_binding_missing"
                        )
                    return _verify_existing_request(
                        session=session,
                        task=existing_task,
                        team_id=team_id,
                        request=request,
                        rejection_reason=rejection_reason,
                        operator_id=canonical_operator_id,
                        idempotency_key_hash=idempotency_key_hash,
                        approval_binding=stored_request.approval_binding,
                        quality_assessment_id=stored_request.quality_assessment_id,
                        quality_assessment_hash=stored_request.quality_assessment_hash,
                    )
                quality_assessment_id = (
                    UUID(approval_binding["assessment_id"])
                    if approval_binding["assessment_type"] == "knowledge_quality"
                    else None
                )
                quality_assessment_hash = (
                    approval_binding["assessment_payload_hash"]
                    if approval_binding["assessment_type"] == "knowledge_quality"
                    else None
                )
                return _verify_existing_request(
                    session=session,
                    task=existing_task,
                    team_id=team_id,
                    request=request,
                    rejection_reason=rejection_reason,
                    operator_id=canonical_operator_id,
                    idempotency_key_hash=idempotency_key_hash,
                    approval_binding=approval_binding,
                    quality_assessment_id=quality_assessment_id,
                    quality_assessment_hash=quality_assessment_hash,
                )

            if learning_change.status != "proposed":
                raise LearningChangeNotApprovable(
                    "learning_change_not_proposed"
                )

            team = session.scalar(
                select(Team).where(Team.id == team_id).with_for_update()
            )
            if team is None:
                raise OperatorApplicationError("team_not_found")
            if team.status != "active":
                raise OperatorApplicationError("team_not_active")

            # TeamPolicy has immutable versioned rows and no active-version
            # pointer; the latest version is the current policy pin.
            policy = scalar_with_lock(
                session,
                select(TeamPolicy)
                .where(TeamPolicy.team_id == team_id)
                .order_by(TeamPolicy.version.desc())
                .limit(1),
                model=TeamPolicy,
                lock_mode=RowLockMode.SHARE,
                test_lock_sql=(
                    "SELECT * FROM watch_test_locks.lock_team_policy("
                    ":team_id, :version, true)"
                ),
                params={"team_id": team_id, "version": 0},
                runtime_lock_sql=(
                    "SELECT * FROM watch_runtime_locks.lock_team_policy("
                    ":team_id, :version, true)"
                ),
            )
            if policy is None:
                raise OperatorApplicationError("team_policy_missing")

            try:
                approval_binding = build_approval_binding(
                    session,
                    learning_change,
                    operator_id=canonical_operator_id,
                    approval_policy_version=policy.version,
                    require_assessment=request.decision == "accept",
                    snapshot_store=self._snapshot_store,
                    session_factory=self._session_factory,
                )
            except KnowledgeApprovalBindingError as error:
                raise LearningChangeNotApprovable(str(error)) from error

            quality_assessment_id = (
                UUID(approval_binding["assessment_id"])
                if approval_binding["assessment_type"] == "knowledge_quality"
                else None
            )
            quality_assessment_hash = (
                approval_binding["assessment_payload_hash"]
                if approval_binding["assessment_type"] == "knowledge_quality"
                else None
            )
            request_fingerprint = _request_fingerprint(
                team_id=team_id,
                learning_change_id=learning_change.id,
                decision=request.decision,
                rejection_reason=rejection_reason,
                operator_id=canonical_operator_id,
                quality_assessment_id=quality_assessment_id,
                quality_assessment_hash=quality_assessment_hash,
                approval_binding=approval_binding,
            )

            event_payload = _request_event_payload(
                learning_change_id=learning_change.id,
                decision=request.decision,
                rejection_reason=rejection_reason,
                operator_id=canonical_operator_id,
                idempotency_key_hash=idempotency_key_hash,
                request_fingerprint=request_fingerprint,
                policy_version=policy.version,
                quality_assessment_id=quality_assessment_id,
                quality_assessment_hash=quality_assessment_hash,
                approval_binding=approval_binding,
            )

            inserted_task_id = create_approve_learning_change_task(
                session,
                task_id=task_id,
                team_id=team_id,
                policy_version=policy.version,
                event_payload=event_payload,
            )

            if inserted_task_id is None:
                concurrent_task = session.scalar(
                    select(Task).where(Task.id == task_id)
                )
                if concurrent_task is None:
                    raise OperatorTaskRequestCorrupt(
                        "task_missing_after_idempotency_conflict"
                    )
                try:
                    concurrent_binding = build_approval_binding(
                        session,
                        learning_change,
                        operator_id=canonical_operator_id,
                        approval_policy_version=concurrent_task.policy_version,
                        require_assessment=request.decision == "accept",
                        snapshot_store=self._snapshot_store,
                        session_factory=self._session_factory,
                        require_current=(
                            concurrent_task.status not in {"done", "failed"}
                        ),
                    )
                except KnowledgeApprovalBindingError as error:
                    raise LearningChangeNotApprovable(str(error)) from error
                concurrent_quality_id = (
                    UUID(concurrent_binding["assessment_id"])
                    if concurrent_binding["assessment_type"] == "knowledge_quality"
                    else None
                )
                concurrent_quality_hash = (
                    concurrent_binding["assessment_payload_hash"]
                    if concurrent_binding["assessment_type"] == "knowledge_quality"
                    else None
                )
                return _verify_existing_request(
                    session=session,
                    task=concurrent_task,
                    team_id=team_id,
                    request=request,
                    rejection_reason=rejection_reason,
                    operator_id=canonical_operator_id,
                    idempotency_key_hash=idempotency_key_hash,
                    approval_binding=concurrent_binding,
                    quality_assessment_id=concurrent_quality_id,
                    quality_assessment_hash=concurrent_quality_hash,
                )

            return OperatorTaskRequestResult(
                task_id=task_id,
                team_id=team_id,
                status="pending",
                replayed=False,
            )

    def operator_update(
        self,
        principal: TrustedOperatorPrincipal,
        request: OperatorUpdateRequest | ResolveThreadRequest,
    ) -> OperatorUpdateResult:
        """Commit one proposal set or one typed Thread resolution.

        Both operations use the ordinary Task lifecycle.
        """
        from core.task_runtime import (
            TaskNotEligible,
            TaskRuntime,
            TerminalObservation,
        )
        from core.world_memory import (
            REQUEST_EVENT_TYPE,
            TASK_TYPE,
            OperatorUpdateRequest,
            ResolveThreadRequest,
            WorldMemoryCommitService,
            build_request_event_payload,
            committed_operator_update_observation,
            task_id_for_request,
            validate_operator_update_task_request,
        )

        if self._snapshot_store is None:
            raise OperatorApplicationError(
                "snapshot_store_required_for_operator_update"
            )
        if not isinstance(request, (OperatorUpdateRequest, ResolveThreadRequest)):
            raise OperatorApplicationError("typed_operator_update_request_required")
        is_resolution = isinstance(request, ResolveThreadRequest)
        operation: Literal["operator_update", "resolve_thread"] = (
            "resolve_thread" if is_resolution else "operator_update"
        )
        operator_id = _canonical_operator_identity(principal)

        with self._session_factory.begin() as session:
            # Resolve only the parent key before acquiring locks. The locked
            # Thread query below is the authoritative refreshed read.
            team_id = session.scalar(
                select(Thread.team_id).where(Thread.id == request.thread_id)
            )
            if team_id is None:
                raise OperatorApplicationError("operator_update_thread_not_found")
            coordinator = CanonicalLockCoordinator(session)
            try:
                team = coordinator.lock_team(team_id)
            except LockAcquisitionError as error:
                if str(error) == "team_not_found":
                    raise OperatorApplicationError(
                        "operator_update_team_not_found"
                    ) from error
                raise

            task_id = task_id_for_request(team_id, request.idempotency_key)
            existing = session.get(Task, task_id)
            try:
                (thread,) = coordinator.lock_threads([request.thread_id])
            except LockAcquisitionError as error:
                if str(error) == "thread_not_found_or_team_mismatch":
                    raise OperatorApplicationError(
                        "operator_update_thread_not_available"
                    ) from error
                raise
            if thread.team_id != team_id:
                raise OperatorApplicationError("operator_update_thread_not_available")
            _require_team_grant(
                principal,
                thread.team_id,
                action="resolve_thread" if is_resolution else TASK_TYPE,
            )
            if existing is None and (
                team.status != "active" or thread.status == "resolved"
            ):
                raise OperatorApplicationError("operator_update_target_not_available")

            if existing is not None:
                policy_version = existing.policy_version
            else:
                if team.status != "active":
                    raise OperatorApplicationError("operator_update_team_not_active")
                policy = scalar_with_lock(
                    session,
                    select(TeamPolicy)
                    .where(TeamPolicy.team_id == team_id)
                    .order_by(TeamPolicy.version.desc())
                    .limit(1),
                    model=TeamPolicy,
                    lock_mode=RowLockMode.SHARE,
                    test_lock_sql=(
                        "SELECT * FROM watch_test_locks.lock_team_policy("
                        ":team_id, :version, true)"
                    ),
                    params={"team_id": team_id, "version": 0},
                    runtime_lock_sql=(
                        "SELECT * FROM watch_runtime_locks.lock_team_policy("
                        ":team_id, :version, true)"
                    ),
                )
                if policy is None:
                    raise OperatorApplicationError("team_policy_missing")
                policy_version = policy.version
            event_payload = build_request_event_payload(
                task_id=task_id,
                team_id=team_id,
                policy_version=policy_version,
                operator_id=operator_id,
                request=request,
            )
            if existing is not None:
                try:
                    stored = validate_operator_update_task_request(session, existing)
                except ValueError as error:
                    raise OperatorTaskRequestCorrupt(str(error)) from error
                request_events = list(
                    session.scalars(
                        select(Event).where(
                            Event.task_id == task_id,
                            Event.type == REQUEST_EVENT_TYPE,
                        )
                    )
                )
                if (
                    stored.operator_id != operator_id
                    or stored.request_fingerprint
                    != event_payload["request_fingerprint"]
                    or len(request_events) != 1
                    or request_events[0].payload != event_payload
                ):
                    raise OperatorTaskRequestConflict(
                        "idempotency_key_reused_with_different_operator_update"
                    )
            else:
                inserted_id = create_operator_update_task(
                    session,
                    task_id=task_id,
                    team_id=team_id,
                    policy_version=policy_version,
                    event_payload=event_payload,
                    allowed_writes=[] if is_resolution else None,
                )
                if inserted_id is None:
                    # Read unlocked on conflict so we never invert
                    # admit()'s Task -> Team order.
                    existing = session.get(Task, task_id)
                    if existing is None:
                        raise OperatorTaskRequestCorrupt(
                            "operator_update_task_insert_conflict_unresolved"
                        )
                    try:
                        stored = validate_operator_update_task_request(
                            session, existing
                        )
                    except ValueError as error:
                        raise OperatorTaskRequestCorrupt(str(error)) from error
                    expected_payload = build_request_event_payload(
                        task_id=task_id,
                        team_id=team_id,
                        policy_version=existing.policy_version,
                        operator_id=operator_id,
                        request=request,
                    )
                    request_events = list(
                        session.scalars(
                            select(Event).where(
                                Event.task_id == task_id,
                                Event.type == REQUEST_EVENT_TYPE,
                            )
                        )
                    )
                    if (
                        stored.operator_id != operator_id
                        or stored.request_fingerprint
                        != expected_payload["request_fingerprint"]
                        or len(request_events) != 1
                        or request_events[0].payload != expected_payload
                    ):
                        raise OperatorTaskRequestConflict(
                            "idempotency_key_reused_with_different_operator_update"
                        )
        runtime = TaskRuntime(self._session_factory, self._snapshot_store)
        with self._session_factory() as session:
            task = session.get(Task, task_id)
            if task is None:
                raise OperatorTaskRequestCorrupt("operator_update_task_disappeared")
            task_status = task.status
            attempt = task.attempt_count

        commit_result = None
        if task_status == "pending":
            try:
                admission = runtime.admit(task_id)
                attempt = admission.attempt_count
                task_status = "running"
            except TaskNotEligible as error:
                if str(error) != "task_not_pending":
                    raise
                with self._session_factory() as session:
                    task = session.get(Task, task_id)
                    if task is None or task.status not in {"running", "done", "failed"}:
                        raise OperatorApplicationError(
                            "operator_update_admission_race_lost"
                        ) from error
                    task_status = task.status
                    attempt = task.attempt_count

        if task_status == "running":
            commit_result = WorldMemoryCommitService(
                self._session_factory, self._snapshot_store
            ).commit(task_id, attempt, operator_id)
            if (
                is_resolution
                and commit_result.status == "committed"
                and commit_result.resolution is None
            ):
                raise OperatorTaskRequestCorrupt(
                    "operator_update_resolution_result_missing"
                )
            observation = TerminalObservation(
                task_id=task_id,
                attempt=attempt,
                result_category=(
                    "success_operator_update_committed"
                    if commit_result.status == "committed"
                    else "terminal_failure"
                ),
                observed_at=commit_result.committed_at,
                failure_reason=(
                    None
                    if commit_result.status == "committed"
                    else commit_result.failure_reason
                ),
                resolution=commit_result.resolution,
            )
        else:
            with self._session_factory.begin() as session:
                try:
                    task = CanonicalLockCoordinator(session).lock_task(task_id)
                except LockAcquisitionError as error:
                    if str(error) == "task_not_found":
                        raise OperatorTaskRequestCorrupt(
                            "operator_update_task_disappeared"
                        ) from error
                    raise
                recovered_observation = (
                    committed_operator_update_observation(session, task)
                )
            if recovered_observation is None:
                raise OperatorApplicationError("operator_update_task_not_replayable")
            if (
                not is_resolution
                and recovered_observation.resolution is not None
            ):
                raise OperatorTaskRequestCorrupt(
                    "operator_update_replay_operation_mismatch"
                )
            observation = recovered_observation

        finalization = runtime.finalize(observation)
        with self._session_factory() as session:
            marker = session.scalar(
                select(Event).where(
                    Event.task_id == task_id,
                    Event.type.in_(
                        ("operator_update_committed", "operator_update_rejected")
                    ),
                )
            )
            if marker is None or not isinstance(marker.payload, dict):
                raise OperatorTaskRequestCorrupt(
                    "operator_update_result_marker_missing"
                )
            if is_resolution:
                committed_count = 0
                rejected_count = 0
            else:
                committed_count = len(
                    marker.payload.get("committed_proposal_keys", [])
                )
                rejected_count = len(
                    marker.payload.get("rejected_proposal_keys", [])
                )

        resolution = observation.resolution
        return OperatorUpdateResult(
            task_id=task_id,
            team_id=team_id,
            thread_id=request.thread_id,
            task_status=finalization.status,
            attempt_count=finalization.attempt_count,
            committed_count=committed_count,
            rejected_count=rejected_count,
            operator_id=operator_id,
            outcome_id=finalization.outcome_id,
            # Replay tracks canonical commit ownership, not request/finalize replay.
            replayed=(
                commit_result.replayed
                if commit_result is not None
                else True
            ),
            operation=operation,
            from_status=resolution.from_status if resolution is not None else None,
            to_status=resolution.to_status if resolution is not None else None,
            reason=resolution.reason if resolution is not None else None,
            resolved_event_id=(
                resolution.resolved_event_id if resolution is not None else None
            ),
        )

    def decide_learning_change(
        self,
        principal: TrustedOperatorPrincipal,
        request: LearningChangeDecisionRequest,
    ) -> OperatorDecisionResult:
        """Run request creation, admission, decision, and Task finalization.

        A running Task is resumed rather than admitted a second time. A pending
        Task is admitted through TaskRuntime. Replays after recovery or after a
        lost response resolve through the same deterministic Task and decision
        records; this method never writes Task lifecycle state directly.
        """
        if self._snapshot_store is None:
            raise OperatorApplicationError(
                "snapshot_store_required_for_decision_execution"
            )

        request_result = self.request_learning_change_decision(principal, request)

        # Import at call time to keep the application boundary below the
        # learning-commit module without creating a module-import cycle.
        from core.learning_commit import (
            LearningCommitConflict,
            LearningCommitError,
            LearningCommitService,
        )
        from core.task_runtime import (
            TaskNotEligible,
            TaskRuntime,
            TerminalObservation,
        )

        task_runtime = TaskRuntime(self._session_factory, self._snapshot_store)
        with self._session_factory() as session:
            task = session.get(Task, request_result.task_id)
            if task is None:
                raise OperatorTaskRequestCorrupt("approval_task_disappeared")
            task_status = task.status
            attempt = task.attempt_count

        if task_status == "pending":
            try:
                admission = task_runtime.admit(request_result.task_id)
                attempt = admission.attempt_count
                task_status = "running"
            except TaskNotEligible as error:
                # A concurrent caller may have won admission. Continue only
                # when the authoritative row now proves an active/final Task.
                if str(error) != "task_not_pending":
                    raise
                with self._session_factory() as session:
                    task = session.get(Task, request_result.task_id)
                    if task is None or task.status not in {
                        "running", "done", "failed"
                    }:
                        raise OperatorApplicationError(
                            "approval_task_admission_race_lost"
                        ) from error
                    task_status = task.status
                    attempt = task.attempt_count
        if task_status == "failed":
            # A stale target or an already-decided LearningChange may have
            # terminalized this Task. Reconstruct and replay that same durable
            # failure rather than treating it as a non-executable Task.
            with self._session_factory.begin() as session:
                task = session.scalar(
                    select(Task)
                    .where(Task.id == request_result.task_id)
                    .with_for_update()
                )
                if task is None:
                    raise OperatorTaskRequestCorrupt("approval_task_disappeared")
                conflict_observation = (
                    task_runtime._committed_operator_decision_observation(
                        session, task
                    )
                )
            failure_reason = (
                conflict_observation.failure_reason
                if conflict_observation is not None
                else None
            )
            if (
                conflict_observation is None
                or conflict_observation.result_category != "terminal_failure"
                or not isinstance(failure_reason, str)
                or (
                    failure_reason != "learning_change_already_decided"
                    and failure_reason not in _STALE_OPERATOR_APPROVAL_REASONS
                )
            ):
                raise OperatorApplicationError("approval_task_not_executable")
            replayed_failure = task_runtime.finalize(conflict_observation)
            if replayed_failure.status != "failed":
                raise OperatorApplicationError(
                    "approval_task_conflict_failure_not_replayed"
                )
            raise OperatorTaskRequestConflict(failure_reason)
        elif task_status not in {"running", "done"}:
            raise OperatorApplicationError("approval_task_not_executable")

        try:
            commit = LearningCommitService(
                self._session_factory, self._snapshot_store
            ).decide(request_result.task_id, attempt, principal)
        except LearningCommitError as error:
            if str(error) in _STALE_OPERATOR_APPROVAL_REASONS:
                with self._session_factory() as session:
                    task = session.get(Task, request_result.task_id)
                    if (
                        task is None
                        or task.status != "running"
                        or task.attempt_count != attempt
                    ):
                        raise OperatorApplicationError(
                            "stale_approval_task_not_running"
                        ) from error
                    started_at = TaskRuntime._current_attempt_start(session, task)
                if started_at is None:
                    raise OperatorApplicationError(
                        "stale_approval_task_start_event_missing"
                    ) from error
                finalization = task_runtime.finalize(
                    TerminalObservation(
                        task_id=request_result.task_id,
                        attempt=attempt,
                        result_category="terminal_failure",
                        observed_at=started_at,
                        failure_reason=str(error),
                    )
                )
                if finalization.status != "failed":
                    raise OperatorApplicationError(
                        "stale_approval_task_failure_not_recorded"
                    ) from error
                raise
            if (
                not isinstance(error, LearningCommitConflict)
                or str(error) != "learning_change_already_decided"
            ):
                raise
            # The LearningChange row lock serializes distinct approval Tasks.
            # Once another Task wins, this Task must become terminal through
            # the existing runtime, not remain running after losing the race.
            with self._session_factory.begin() as session:
                task = session.scalar(
                    select(Task)
                    .where(Task.id == request_result.task_id)
                    .with_for_update()
                )
                if task is None:
                    raise OperatorTaskRequestCorrupt("approval_task_disappeared")
                conflict_observation = (
                    task_runtime._committed_operator_decision_observation(
                        session, task
                    )
                )
            if (
                conflict_observation is None
                or conflict_observation.result_category != "terminal_failure"
                or conflict_observation.failure_reason
                != "learning_change_already_decided"
            ):
                raise OperatorApplicationError(
                    "approval_task_conflict_could_not_be_reconciled"
                ) from error
            finalization = task_runtime.finalize(conflict_observation)
            if finalization.status != "failed":
                raise OperatorApplicationError(
                    "approval_task_conflict_failure_not_recorded"
                ) from error
            raise OperatorTaskRequestConflict(
                "learning_change_already_decided"
            ) from error
        result_category: Literal[
            "success_learning_change_accepted", "success_learning_change_rejected"
        ] = (
            "success_learning_change_accepted"
            if commit.decision == "accept"
            else "success_learning_change_rejected"
        )
        learning_change_status: Literal["accepted", "rejected"] = (
            "accepted" if commit.decision == "accept" else "rejected"
        )
        finalization = task_runtime.finalize(
            TerminalObservation(
                task_id=commit.task_id,
                attempt=commit.attempt_count,
                result_category=result_category,
                observed_at=commit.committed_at,
                learning_change_id=commit.learning_change_id,
            )
        )
        if finalization.status != "done":
            raise OperatorApplicationError(
                "approval_task_did_not_finalize_successfully"
            )

        return OperatorDecisionResult(
            task_id=commit.task_id,
            team_id=request_result.team_id,
            attempt_count=finalization.attempt_count,
            learning_change_id=commit.learning_change_id,
            decision=commit.decision,
            learning_change_status=learning_change_status,
            task_status="done",
            operator_id=commit.operator_id,
            knowledge_item_id=commit.knowledge_item_id,
            committed_at=commit.committed_at,
            outcome_id=finalization.outcome_id,
            replayed=(
                request_result.replayed
                or commit.replayed
                or finalization.replayed
            ),
        )


def _validate_request(
    request: LearningChangeDecisionRequest,
) -> str | None:
    if not isinstance(request, LearningChangeDecisionRequest):
        raise OperatorApplicationError("typed_decision_request_required")
    if not isinstance(request.learning_change_id, UUID):
        raise OperatorApplicationError("invalid_learning_change_id")
    if not isinstance(request.idempotency_key, UUID):
        raise OperatorApplicationError("invalid_idempotency_key")
    if request.decision not in ("accept", "reject"):
        raise OperatorApplicationError("invalid_decision")

    try:
        return validate_decision_reason(request.decision, request.rejection_reason)
    except OperatorApprovalValidationError as error:
        raise OperatorApplicationError(error.reason) from error


def _canonical_operator_identity(
    principal: TrustedOperatorPrincipal,
) -> str:
    if not isinstance(principal, TrustedOperatorPrincipal):
        raise InvalidOperatorPrincipal("trusted_operator_principal_required")
    if not isinstance(principal.grants, frozenset) or any(
        not isinstance(grant, OperatorGrant) for grant in principal.grants
    ):
        raise InvalidOperatorPrincipal("invalid_operator_grants")

    try:
        return canonical_operator_identity(principal.issuer, principal.subject)
    except OperatorApprovalValidationError as error:
        raise InvalidOperatorPrincipal(error.reason) from error


def _require_team_grant(
    principal: TrustedOperatorPrincipal,
    team_id: UUID,
    *,
    action: str = _APPROVAL_ACTION,
) -> None:
    if OperatorGrant(team_id=team_id, action=action) not in principal.grants:
        raise OperatorNotAuthorized("operator_not_authorized_for_team_action")


def _approval_task_id(team_id: UUID, idempotency_key: UUID) -> UUID:
    name = f"{team_id}:{_APPROVAL_TASK_TYPE}:{idempotency_key}"
    return uuid5(_TASK_ID_NAMESPACE, name)


def _sha256(value: str) -> str:
    return "sha256:" + hashlib.sha256(value.encode("utf-8")).hexdigest()


def _request_fingerprint(
    *,
    team_id: UUID,
    learning_change_id: UUID,
    decision: str,
    rejection_reason: str | None,
    operator_id: str,
    quality_assessment_id: UUID | None,
    quality_assessment_hash: str | None,
    approval_binding: dict[str, object] | None = None,
) -> str:
    return build_request_fingerprint(
        team_id=team_id,
        learning_change_id=learning_change_id,
        decision=decision,
        rejection_reason=rejection_reason,
        operator_id=operator_id,
        quality_assessment_id=quality_assessment_id,
        quality_assessment_hash=quality_assessment_hash,
        approval_binding=approval_binding,
    )


def _request_event_payload(
    *,
    learning_change_id: UUID,
    decision: str,
    rejection_reason: str | None,
    operator_id: str,
    idempotency_key_hash: str,
    request_fingerprint: str,
    policy_version: int,
    quality_assessment_id: UUID | None,
    quality_assessment_hash: str | None,
    approval_binding: dict[str, object] | None = None,
    schema_version: int = 3,
) -> dict[str, object]:
    payload: dict[str, object] = {
        "schema_version": schema_version,
        "operation": _APPROVAL_ACTION,
        "learning_change_id": str(learning_change_id),
        "decision": decision,
        "rejection_reason": rejection_reason,
        "operator_id": operator_id,
        "idempotency_key_hash": idempotency_key_hash,
        "request_fingerprint": request_fingerprint,
        "policy_version": policy_version,
        "knowledge_quality_assessment_id": (
            str(quality_assessment_id) if quality_assessment_id else None
        ),
        "knowledge_quality_assessment_hash": quality_assessment_hash,
    }
    if schema_version == 3:
        if approval_binding is None:
            raise OperatorTaskRequestCorrupt("approval_binding_missing")
        payload["approval_binding"] = approval_binding
    return payload


def _verify_existing_request(
    *,
    session: Session,
    task: Task,
    team_id: UUID,
    request: LearningChangeDecisionRequest,
    rejection_reason: str | None,
    operator_id: str,
    idempotency_key_hash: str,
    approval_binding: dict[str, object],
    quality_assessment_id: UUID | None,
    quality_assessment_hash: str | None,
) -> OperatorTaskRequestResult:
    if (
        task.id != _approval_task_id(team_id, request.idempotency_key)
        or task.team_id != team_id
        or task.task_type != _APPROVAL_TASK_TYPE
        or task.status not in {"pending", "running", "done", "failed"}
        or task.objective_id is not None
        or task.plan_id is not None
        or task.plan_action_id is not None
        or task.allowed_writes != _ALLOWED_WRITES
        or task.budget != _TASK_BUDGET
        or task.max_attempts != _TASK_MAX_ATTEMPTS
        or task.attempt_count < 0
        or task.attempt_count > task.max_attempts
    ):
        raise OperatorTaskRequestCorrupt("approval_task_shape_mismatch")

    events = list(
        session.scalars(
            select(Event).where(
                Event.task_id == task.id,
                Event.type == _REQUEST_EVENT_TYPE,
            )
        )
    )
    if len(events) != 1 or not isinstance(events[0].payload, dict):
        raise OperatorTaskRequestCorrupt("approval_request_event_count_invalid")

    payload = events[0].payload
    if payload.get("idempotency_key_hash") != idempotency_key_hash:
        raise OperatorTaskRequestCorrupt("approval_request_key_hash_mismatch")

    policy_version = payload.get("policy_version")
    if (
        isinstance(policy_version, bool)
        or not isinstance(policy_version, int)
        or task.policy_version != policy_version
    ):
        raise OperatorTaskRequestCorrupt("approval_request_policy_pin_mismatch")

    try:
        parsed = parse_request_event_payload(
            payload, team_id=team_id, policy_version=task.policy_version
        )
    except OperatorApprovalValidationError as error:
        raise OperatorTaskRequestCorrupt(error.reason) from error

    if parsed.schema_version == 1:
        if request.decision != "reject" or (
            quality_assessment_id is not None
            or quality_assessment_hash is not None
        ):
            raise OperatorTaskRequestCorrupt(
                "legacy_acceptance_request_missing_quality_assessment"
            )
        legacy_fingerprint_payload = json.dumps(
            {
                "operation": _APPROVAL_ACTION,
                "team_id": str(team_id),
                "learning_change_id": str(request.learning_change_id),
                "decision": request.decision,
                "rejection_reason": rejection_reason,
                "operator_id": operator_id,
            },
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        )
        legacy_fingerprint = _sha256(legacy_fingerprint_payload)
        expected_legacy_payload = {
            "schema_version": 1,
            "operation": _APPROVAL_ACTION,
            "learning_change_id": str(request.learning_change_id),
            "decision": request.decision,
            "rejection_reason": rejection_reason,
            "operator_id": operator_id,
            "idempotency_key_hash": idempotency_key_hash,
            "request_fingerprint": legacy_fingerprint,
            "policy_version": policy_version,
        }
        if payload != expected_legacy_payload:
            raise OperatorTaskRequestCorrupt(
                "legacy_approval_request_event_payload_mismatch"
            )
    else:
        stored_binding = (
            approval_binding if parsed.schema_version == 3 else None
        )
        expected_fingerprint = _request_fingerprint(
            team_id=team_id,
            learning_change_id=request.learning_change_id,
            decision=request.decision,
            rejection_reason=rejection_reason,
            operator_id=operator_id,
            quality_assessment_id=quality_assessment_id,
            quality_assessment_hash=quality_assessment_hash,
            approval_binding=stored_binding,
        )
        if parsed.request_fingerprint != expected_fingerprint:
            raise OperatorTaskRequestConflict(
                "idempotency_key_reused_with_different_request"
            )
        expected_payload = _request_event_payload(
            learning_change_id=request.learning_change_id,
            decision=request.decision,
            rejection_reason=rejection_reason,
            operator_id=operator_id,
            idempotency_key_hash=idempotency_key_hash,
            request_fingerprint=expected_fingerprint,
            policy_version=policy_version,
            quality_assessment_id=quality_assessment_id,
            quality_assessment_hash=quality_assessment_hash,
            approval_binding=stored_binding,
            schema_version=parsed.schema_version,
        )
        if payload != expected_payload:
            raise OperatorTaskRequestCorrupt(
                "approval_request_event_payload_mismatch"
            )

    return OperatorTaskRequestResult(
        task_id=task.id,
        team_id=team_id,
        status=task.status,
        replayed=True,
    )
